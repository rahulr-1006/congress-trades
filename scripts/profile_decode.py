"""Where does a llama.cpp call spend its time? Prefill vs. decode vs. sampling/grammar/Python.

For each model and each decoding mode, run the same chat-format examples and split wall time
using llama.cpp's own perf counters:

    prefill   = t_p_eval_ms   (prompt tokens through the model)
    decode    = t_eval_ms     (generated tokens through the model)
    overhead  = wall - prefill - decode   (sampling, grammar, detokenize, Python)

Also measures a raw-decode ceiling (no grammar, no chat template, fixed 128 tokens), which
is the number llama-bench's tg128 would report, and the cost of compiling the JSON schema
into a GBNF grammar.

    python scripts/profile_decode.py --model runs/smoke-1b/smoke-1b-Q4_K_M.gguf \
        --data data/distill-smoke/valid.jsonl
"""

from __future__ import annotations

import argparse
import json
import statistics as stats
import time
from pathlib import Path

import llama_cpp
from llama_cpp import Llama, LlamaGrammar

from congress_trades.llm.tasks import TASKS

SCHEMA = TASKS["combined"].json_schema


def perf(llm: Llama) -> llama_cpp.llama_perf_context_data:
    return llama_cpp.llama_perf_context(llm._ctx.ctx)


def reset(llm: Llama) -> None:
    llama_cpp.llama_perf_context_reset(llm._ctx.ctx)


def raw_decode_ceiling(llm: Llama, n: int = 128) -> float:
    """tok/s for pure decode: short prompt, no grammar, no chat template, ignore EOS."""
    llm.reset()
    reset(llm)
    llm.create_completion("The", max_tokens=n, temperature=0.0, logit_bias={llm.token_eos(): -1e9})
    p = perf(llm)
    return p.n_eval / (p.t_eval_ms / 1000)


def run_mode(llm: Llama, examples: list[list[dict]], mode: str, max_tokens: int,
             fresh_cache: bool) -> list[dict]:
    fmt = {"none": None,
           "json_object": {"type": "json_object"},
           "schema": {"type": "json_object", "schema": SCHEMA}}[mode]
    rows = []
    for msgs in examples:
        if fresh_cache:
            llm.reset()  # forget the previous prompt so its prefix can't be reused
        reset(llm)
        t0 = time.perf_counter()
        resp = llm.create_chat_completion(messages=msgs, temperature=0.1, max_tokens=max_tokens,
                                          response_format=fmt)
        wall = (time.perf_counter() - t0) * 1000
        p = perf(llm)
        out = resp["choices"][0]["message"]["content"]
        try:
            json.loads(out)
            valid = True
        except json.JSONDecodeError:
            valid = False
        rows.append({
            "wall_ms": wall, "prefill_ms": p.t_p_eval_ms, "decode_ms": p.t_eval_ms,
            "overhead_ms": wall - p.t_p_eval_ms - p.t_eval_ms,
            "prompt_tok": resp["usage"]["prompt_tokens"], "prefill_tok": p.n_p_eval,
            "gen_tok": p.n_eval, "valid": valid,
        })
    return rows


def run_server(url: str, examples: list[list[dict]], mode: str, max_tokens: int,
               fresh_cache: bool) -> list[dict]:
    """Same requests against llama-server (C++ sampler). Its predicted_ms includes sampling,
    so overhead here is only HTTP + JSON; compare wall time and end-to-end tok/s."""
    import urllib.request

    fmt = {"none": None,
           "json_object": {"type": "json_object"},
           "schema": {"type": "json_object", "schema": SCHEMA}}[mode]
    rows = []
    for msgs in examples:
        body = {"messages": msgs, "temperature": 0.1, "max_tokens": max_tokens,
                "cache_prompt": not fresh_cache, "seed": 42}
        if fmt:
            body["response_format"] = fmt
        req = urllib.request.Request(f"{url}/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        t0 = time.perf_counter()
        with urllib.request.urlopen(req) as r:
            resp = json.load(r)
        wall = (time.perf_counter() - t0) * 1000
        t = resp["timings"]
        out = resp["choices"][0]["message"]["content"]
        try:
            json.loads(out)
            valid = True
        except json.JSONDecodeError:
            valid = False
        rows.append({
            "wall_ms": wall, "prefill_ms": t["prompt_ms"], "decode_ms": t["predicted_ms"],
            "overhead_ms": wall - t["prompt_ms"] - t["predicted_ms"],
            "prompt_tok": resp["usage"]["prompt_tokens"], "prefill_tok": t["prompt_n"],
            "gen_tok": t["predicted_n"], "valid": valid,
        })
    return rows


def summarize(rows: list[dict]) -> dict:
    def med(k):
        return stats.median(r[k] for r in rows)
    gen = sum(r["gen_tok"] for r in rows)
    wall = sum(r["wall_ms"] for r in rows) / 1000
    dec = sum(r["decode_ms"] for r in rows) / 1000
    pre_tok = sum(r["prefill_tok"] for r in rows)
    pre = sum(r["prefill_ms"] for r in rows) / 1000
    return {
        "n": len(rows),
        "p50_wall_ms": med("wall_ms"),
        "p50_prefill_ms": med("prefill_ms"),
        "p50_decode_ms": med("decode_ms"),
        "p50_overhead_ms": med("overhead_ms"),
        "share_prefill": pre / wall,
        "share_decode": dec / wall,
        "share_overhead": 1 - (pre + dec) / wall,
        "prefill_tok_s": pre_tok / pre if pre else 0.0,
        "decode_tok_s": gen / dec if dec else 0.0,
        "end_to_end_tok_s": gen / wall,
        "mean_prompt_tok": stats.mean(r["prompt_tok"] for r in rows),
        "mean_prefilled_tok": stats.mean(r["prefill_tok"] for r in rows),
        "mean_gen_tok": gen / len(rows),
        "valid_json": sum(r["valid"] for r in rows) / len(rows),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", nargs="+", default=[])
    ap.add_argument("--server", help="also profile a running llama-server, e.g. "
                                     "http://127.0.0.1:8080")
    ap.add_argument("--data", required=True, help="chat-format jsonl (distill build output)")
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--modes", nargs="+", default=["none", "json_object", "schema"])
    ap.add_argument("--max-tokens", type=int, default=512)
    ap.add_argument("--n-ctx", type=int, default=4096)
    ap.add_argument("--out", help="write all rows + summaries as JSON here")
    args = ap.parse_args()

    lines = Path(args.data).read_text().splitlines()[: args.n]
    # Drop the assistant turn: we want the model to generate it.
    examples = [[m for m in json.loads(ln)["messages"] if m["role"] != "assistant"]
                for ln in lines]

    t0 = time.perf_counter()
    for _ in range(20):
        LlamaGrammar.from_json_schema(json.dumps(SCHEMA), verbose=False)
    grammar_ms = (time.perf_counter() - t0) * 1000 / 20
    print(f"schema -> GBNF compile: {grammar_ms:.1f} ms/call (paid on every schema call)\n")

    report: dict = {"grammar_compile_ms": grammar_ms, "models": {}}
    for path in args.model:
        print(f"== {Path(path).name}")
        t0 = time.perf_counter()
        llm = Llama(model_path=path, n_ctx=args.n_ctx, n_gpu_layers=-1, seed=42, verbose=False)
        print(f"   load {time.perf_counter() - t0:.1f}s")
        run_mode(llm, examples[:1], "none", 16, fresh_cache=True)  # warm Metal kernels
        ceiling = raw_decode_ceiling(llm)
        print(f"   raw decode ceiling (tg128-style): {ceiling:.0f} tok/s")
        entry: dict = {"raw_decode_tok_s": ceiling, "modes": {}}
        for mode in args.modes:
            for fresh in (True, False):
                key = f"{mode}{'' if fresh else '+prefix_reuse'}"
                rows = run_mode(llm, examples, mode, args.max_tokens, fresh_cache=fresh)
                s = summarize(rows)
                entry["modes"][key] = {"summary": s, "rows": rows}
                print(f"   {key:26s} p50 {s['p50_wall_ms']:6.0f} ms | prefill "
                      f"{s['share_prefill']:4.0%} decode {s['share_decode']:4.0%} overhead "
                      f"{s['share_overhead']:4.0%} | decode {s['decode_tok_s']:4.0f} tok/s, "
                      f"e2e {s['end_to_end_tok_s']:4.0f} tok/s | prefilled "
                      f"{s['mean_prefilled_tok']:.0f}/{s['mean_prompt_tok']:.0f} tok | gen "
                      f"{s['mean_gen_tok']:.0f} | valid {s['valid_json']:.0%}")
        report["models"][Path(path).name] = entry
        del llm
        print()
    if args.server:
        print(f"== llama-server {args.server}  (decode column includes sampling + grammar)")
        run_server(args.server, examples[:1], "none", 16, fresh_cache=True)  # warm up
        entry = {"modes": {}}
        for mode in args.modes:
            for fresh in (True, False):
                key = f"{mode}{'' if fresh else '+prefix_reuse'}"
                rows = run_server(args.server, examples, mode, args.max_tokens, fresh)
                s = summarize(rows)
                entry["modes"][key] = {"summary": s, "rows": rows}
                print(f"   {key:26s} p50 {s['p50_wall_ms']:6.0f} ms | prefill "
                      f"{s['share_prefill']:4.0%} gen {s['share_decode']:4.0%} http "
                      f"{s['share_overhead']:4.0%} | gen {s['decode_tok_s']:4.0f} tok/s, "
                      f"e2e {s['end_to_end_tok_s']:4.0f} tok/s | prefilled "
                      f"{s['mean_prefilled_tok']:.0f}/{s['mean_prompt_tok']:.0f} tok | gen "
                      f"{s['mean_gen_tok']:.0f} | valid {s['valid_json']:.0%}")
        report["server"] = entry
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2))
        print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
