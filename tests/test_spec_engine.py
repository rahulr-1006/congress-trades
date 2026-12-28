"""The llama.cpp and MLX wrappers, against a stub ``llama_cpp`` that records what it is told."""

import json
import sys
from types import ModuleType, SimpleNamespace

import pytest

from congress_trades.llm.engine import CallTiming, LlamaCppEngine
from congress_trades.training import pipeline


@pytest.fixture
def stub(monkeypatch):
    log = SimpleNamespace(init={}, chat={}, chain=[], resets=0, stock=0, rc=0,
                          perf=SimpleNamespace(t_p_eval_ms=20.0, t_eval_ms=30.0, n_p_eval=9,
                                               n_eval=4))

    class Llama:
        _n_vocab, last_n_tokens_size, _model, _seed = 100, 64, "model", 42
        _ctx = SimpleNamespace(ctx="ctx")

        def __init__(self, **kw):
            log.init = kw

        def create_chat_completion(self, **kw):
            log.chat = kw
            return {"usage": {"prompt_tokens": 3}, "choices": [{"message": {"content": "{}"}}]}

        def _init_sampler(self, **kw):
            log.stock += 1

    class LlamaSampler:
        def __getattr__(self, name):
            return lambda *a, **kw: log.chain.append((name.removeprefix("add_"), a))

    mod, internals = ModuleType("llama_cpp"), ModuleType("llama_cpp._internals")
    mod.Llama, internals.LlamaSampler = Llama, LlamaSampler
    mod.llama_perf_context_reset = lambda ctx: setattr(log, "resets", log.resets + 1)
    mod.llama_perf_context = lambda ctx: log.perf
    mod.llama_model_quantize_default_params = lambda: SimpleNamespace(ftype=None)
    mod.LLAMA_FTYPE_MOSTLY_Q4_K_M = 15
    mod.llama_model_quantize = lambda s, d, p: log.__setattr__("quant", (s, d, p.ftype)) or log.rc
    monkeypatch.setitem(sys.modules, "llama_cpp", mod)
    monkeypatch.setitem(sys.modules, "llama_cpp._internals", internals)
    return log


def test_chat_forces_json_and_adds_the_schema(stub):
    e = LlamaCppEngine("m.gguf")
    assert e.chat("sys", "usr", max_tokens=7, schema={"type": "object"}) == "{}"
    assert stub.chat["response_format"] == {"type": "json_object", "schema": {"type": "object"}}
    assert [m["content"] for m in stub.chat["messages"]] == ["sys", "usr"]
    assert (stub.chat["max_tokens"], stub.chat["temperature"]) == (7, 0.1)
    assert (stub.init["model_path"], stub.init["n_ctx"], stub.init["n_gpu_layers"],
            stub.init["seed"]) == ("m.gguf", 4096, -1, 42)
    assert e.last_usage == {"prompt_tokens": 3}
    assert (e.last_timing.prefill_ms, e.last_timing.decode_tokens, stub.resets) == (20.0, 4, 1)
    e.chat("sys", "usr")
    assert stub.chat["response_format"] == {"type": "json_object"}
    stub.perf.t_p_eval_ms = stub.perf.t_eval_ms = 0
    e.chat("sys", "usr")
    assert e.last_timing is None  # counters off: no fake zeros


def test_prefilter_runs_before_the_grammar_only_when_it_is_safe(stub):
    e = LlamaCppEngine("m.gguf")
    e._llm._init_sampler(grammar="g", temp=0.1)
    names = [n for n, _ in stub.chain]
    assert names == ["penalties", "min_p", "grammar", "top_k", "typical", "top_p", "min_p",
                     "temp", "dist"]
    assert stub.chain[1][1] == (1e-9, 1)
    for kw in ({"grammar": None}, {"grammar": "g", "temp": 0}, {"grammar": "g",
               "mirostat_mode": 2}, {"grammar": "g", "logits_processor": object()}):
        e._llm._init_sampler(**kw)
    assert stub.stock == 4 and len(stub.chain) == 9
    LlamaCppEngine("m.gguf", grammar_prefilter_p=0)._llm._init_sampler(grammar="g", temp=0.1)
    assert stub.stock == 5


def test_missing_llama_cpp_explains_the_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, "llama_cpp", None)
    with pytest.raises(RuntimeError, match="pip install"):
        LlamaCppEngine("m.gguf")


def test_other_time_is_the_remainder_and_never_negative():
    assert CallTiming(100, 20, 30, 1, 1).other_ms == 50
    assert CallTiming(40, 20, 30, 1, 1).other_ms == 0


def test_quantize_reports_failure(stub, tmp_path):
    out = pipeline.quantize(tmp_path / "a", tmp_path / "b", "Q4_K_M")
    assert out == tmp_path / "b" and stub.quant[2] == 15
    stub.rc = 1
    with pytest.raises(RuntimeError, match="Q4_K_M"):
        pipeline.quantize(tmp_path / "a", tmp_path / "b", "Q4_K_M")


def test_training_masks_the_prompt(monkeypatch, tmp_path):
    runs = []
    monkeypatch.setattr(pipeline.subprocess, "run", lambda a, check: runs.append((a, check)))
    pipeline.train("base", tmp_path, tmp_path / "ad", iters=5)
    args, check = runs[0]
    assert check and "--mask-prompt" in args  # FINETUNING.md: loss only on the assistant JSON
    assert args[args.index("--iters") + 1] == "5" and "--grad-checkpoint" in args
    pipeline.train("base", tmp_path, tmp_path / "ad", grad_checkpoint=False)
    assert "--grad-checkpoint" not in runs[1][0]


def test_fuse_fixes_the_tokenizer_before_converting(monkeypatch, tmp_path):
    cfg = tmp_path / "fused" / "tokenizer_config.json"
    seen = []

    def run(args, check):
        if "fuse" in args:
            cfg.parent.mkdir()
            cfg.write_text(json.dumps({"tokenizer_class": "TokenizersBackend", "x": 1}))
        else:
            seen.append((args, json.loads(cfg.read_text())))

    monkeypatch.setattr(pipeline.subprocess, "run", run)
    monkeypatch.setattr(pipeline, "CONVERT_PYTHON", tmp_path / "missing")
    with pytest.raises(SystemExit, match="setup_convert"):
        pipeline.fuse_to_gguf("base", tmp_path / "ad", tmp_path)
    cfg.unlink()
    cfg.parent.rmdir()
    monkeypatch.setattr(pipeline, "CONVERT_PYTHON", tmp_path)
    assert pipeline.fuse_to_gguf("base", tmp_path / "ad", tmp_path) == tmp_path / "model-f16.gguf"
    args, config = seen[0]
    assert config == {"tokenizer_class": "PreTrainedTokenizerFast", "x": 1}
    assert args[args.index("--outtype") + 1] == "f16"
