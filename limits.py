"""Per-model task budgets with backwards-compatible environment overrides."""

import os
from dataclasses import dataclass


class LimitReached(Exception):
    pass


def env_int(name, default, minimum=1):
    value = os.getenv(name)
    if not value:
        return default
    try:
        parsed = int(value)
    except ValueError:
        raise ValueError(f"{name} must be an integer.") from None
    if parsed < minimum:
        raise ValueError(f"{name} must be at least {minimum}.")
    return parsed


@dataclass(frozen=True)
class Limits:
    rounds: int
    seconds: int
    output: int
    tool_chars: int
    context: int
    total: int
    context_chars: int | None
    ollama_ctx: int
    thinking: int | str | None

    @classmethod
    def load(cls, provider, input_limit=None, output_limit=None):
        ollama = provider == "ollama"
        num_ctx = env_int("VOICES_OLLAMA_NUM_CTX", 16384)
        chars = env_int("VOICES_MAX_CONTEXT_CHARS", None)
        hard_context = num_ctx if ollama else input_limit or 200_000
        context = min(hard_context, env_int("VOICES_CONTEXT_TOKENS", min(hard_context, 200_000)))
        if chars is not None:
            context = min(context, max(1, chars // 4))
        output = env_int("VOICES_MAX_OUTPUT_TOKENS", 4096 if ollama else 32768)
        if output_limit:
            output = min(output, output_limit)
        thinking = os.getenv("VOICES_GEMINI_THINKING", "").strip().lower() if provider=="gemini" else ""
        if thinking and thinking not in ("low", "medium", "high"):
            thinking = env_int("VOICES_GEMINI_THINKING", None, -1)
        return cls(env_int("VOICES_MAX_ROUNDS", 100), env_int("VOICES_MAX_SECONDS", 1800),
                   output, env_int("VOICES_MAX_TOOL_CHARS", 30_000), context,
                   env_int("VOICES_MAX_TOTAL_TOKENS", 4_000_000, 0), chars, num_ctx, thinking if thinking != "" else None)
