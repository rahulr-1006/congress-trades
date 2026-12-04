"""llama.cpp inference engine (via ``llama-cpp-python``). Fully offline once a GGUF is on disk."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class CallTiming:
    """Where one call's wall time went.

    ``prefill_ms`` / ``decode_ms`` come from llama.cpp's own counters for the forward passes
    (prompt batches vs. one-token generation steps). ``other_ms`` is the remainder: token
    sampling, including grammar constraints, plus detokenization and Python overhead.
    """

    total_ms: float
    prefill_ms: float
    decode_ms: float
    # Prompt tokens actually evaluated. Lower than usage["prompt_tokens"] when llama.cpp
    # reuses a cached prefix (e.g. the same system prompt as the previous call).
    prefill_tokens: int
    decode_tokens: int

    @property
    def other_ms(self) -> float:
        return max(0.0, self.total_ms - self.prefill_ms - self.decode_ms)


class ChatModel(Protocol):
    """Anything that turns (system, user) prompts into a completion string."""

    def chat(
        self, system: str, user: str, *, max_tokens: int = 1024, schema: dict | None = None
    ) -> str: ...


# Drop tokens below this fraction of the top token's probability before the grammar runs.
# See _prefiltered_llama(). 1e-9 = a logit gap of ~20.7 nats: on 30 real statements, 1e-3 aborted,
# 1e-4..1e-9 all matched the stock sampler exactly; 1e-9 keeps a 10^6x margin for ~4x less overhead.
GRAMMAR_PREFILTER_P = 1e-9


def _prefiltered_llama(prefilter_p: float):
    """``Llama`` subclass that prunes unlikely tokens *before* the grammar sampler.

    llama-cpp-python's chain is penalties -> grammar -> top_k -> ..., so the grammar parses
    every vocabulary entry (128k for Llama 3) on every step: ~12 ms/token, ~13% of wall time.
    A min_p(prefilter_p) step in front means it only checks the plausible candidates.

    Why min_p and not top_k: top_k marks the candidate array as sorted, the grammar then
    masks entries to -inf without clearing that flag, and the downstream samplers trust the
    stale order and can emit a masked token (llama.cpp aborts the process). min_p's unsorted
    path filters without sorting, so the stock top_k after the grammar still sorts properly.

    Output is unchanged unless the best grammar-valid token is far less likely than the best
    token overall. If *no* candidate survives both filters, llama.cpp aborts the process, so
    pass ``grammar_prefilter_p=0`` to LlamaCppEngine to use the stock chain.
    """
    from llama_cpp import Llama
    from llama_cpp._internals import LlamaSampler

    class PrefilteredLlama(Llama):
        def _init_sampler(self, **kw):
            standard = (kw.get("grammar") is not None and not kw.get("logits_processor")
                        and not kw.get("mirostat_mode") and kw.get("temp", 0.8) > 0)
            if not standard:
                return super()._init_sampler(**kw)
            # Identical to the stock chain except for the min_p(prefilter_p) step.
            s = LlamaSampler()
            s.add_penalties(n_vocab=self._n_vocab, penalty_last_n=self.last_n_tokens_size,
                            penalty_repeat=kw.get("repeat_penalty", 1.0),
                            penalty_freq=kw.get("frequency_penalty", 0.0),
                            penalty_present=kw.get("presence_penalty", 0.0))
            s.add_min_p(prefilter_p, 1)
            s.add_grammar(self._model, kw["grammar"])
            s.add_top_k(kw.get("top_k", 40))
            s.add_typical(kw.get("typical_p", 1.0), 1)
            s.add_top_p(kw.get("top_p", 0.95), 1)
            s.add_min_p(kw.get("min_p", 0.05), 1)
            s.add_temp(kw["temp"])
            s.add_dist(self._seed)
            return s

    return PrefilteredLlama


class LlamaCppEngine:
    def __init__(
        self,
        model_path: str,
        n_ctx: int = 4096,
        n_gpu_layers: int = -1,
        temperature: float = 0.1,
        seed: int = 42,
        grammar_prefilter_p: float = GRAMMAR_PREFILTER_P,
    ):
        try:
            from llama_cpp import Llama
        except ImportError as e:
            raise RuntimeError('llama-cpp-python not installed: pip install -e ".[llm]"') from e
        if grammar_prefilter_p > 0:
            Llama = _prefiltered_llama(grammar_prefilter_p)  # noqa: N806
        # n_gpu_layers=-1 offloads every layer (Metal on Apple Silicon, CUDA on NVIDIA).
        self._llm = Llama(
            model_path=model_path,
            n_ctx=n_ctx,
            n_gpu_layers=n_gpu_layers,
            seed=seed,
            verbose=False,
        )
        self.temperature = temperature
        self.model_path = model_path
        self.last_usage: dict[str, int] = {}
        self.last_timing: CallTiming | None = None

    def chat(
        self, system: str, user: str, *, max_tokens: int = 1024, schema: dict | None = None
    ) -> str:
        # json_object alone guarantees syntactically valid JSON; adding a schema also
        # guarantees the keys and types (llama.cpp converts it to a GBNF grammar).
        fmt: dict = {"type": "json_object"}
        if schema:
            fmt["schema"] = schema
        self._perf_reset()
        t0 = time.perf_counter()
        resp = self._llm.create_chat_completion(
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=self.temperature,
            max_tokens=max_tokens,
            response_format=fmt,
        )
        self.last_timing = self._perf_read((time.perf_counter() - t0) * 1000)
        self.last_usage = resp.get("usage", {})
        return resp["choices"][0]["message"]["content"]

    # llama.cpp's perf counters are cumulative per context, so reset before each call.
    def _perf_reset(self) -> None:
        import llama_cpp

        llama_cpp.llama_perf_context_reset(self._llm._ctx.ctx)

    def _perf_read(self, total_ms: float) -> CallTiming | None:
        import llama_cpp

        d = llama_cpp.llama_perf_context(self._llm._ctx.ctx)
        if d.t_p_eval_ms == 0 and d.t_eval_ms == 0:
            return None  # counters disabled in this build; don't report fake zeros
        return CallTiming(total_ms, d.t_p_eval_ms, d.t_eval_ms, d.n_p_eval, d.n_eval)
