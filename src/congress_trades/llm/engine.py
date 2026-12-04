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


class LlamaCppEngine:
    def __init__(
        self,
        model_path: str,
        n_ctx: int = 4096,
        n_gpu_layers: int = -1,
        temperature: float = 0.1,
        seed: int = 42,
    ):
        try:
            from llama_cpp import Llama
        except ImportError as e:
            raise RuntimeError('llama-cpp-python not installed: pip install -e ".[llm]"') from e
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
