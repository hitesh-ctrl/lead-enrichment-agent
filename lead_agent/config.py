"""Runtime settings, read from the environment / .env."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv


def _split(value: str | None) -> tuple[str, ...]:
    return tuple(part.strip() for part in (value or "").split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    groq_api_key: str = ""
    gemini_api_key: str = ""
    # Tried in order, skipping providers without a key. Gemini goes first to save Groq's quota for web search.
    models: tuple[str, ...] = ("gemini-3.5-flash-lite", "openai/gpt-oss-120b", "openai/gpt-oss-20b")
    search_models: tuple[str, ...] = ("openai/gpt-oss-20b", "openai/gpt-oss-120b")
    max_pages: int = 7
    context_tokens: int = 4000
    page_timeout_ms: int = 30_000
    browser_channel: str | None = None
    use_search: bool = True
    # USD per 1M tokens (input, output), from console.groq.com/docs/models and ai.google.dev/gemini-api/docs/pricing
    prices: dict[str, tuple[float, float]] = field(
        default_factory=lambda: {
            "openai/gpt-oss-120b": (0.33, 0.71),
            "openai/gpt-oss-20b": (0.17, 0.36),
            "gemini-3.5-flash-lite": (0.30, 2.50),
        }
    )

    @classmethod
    def from_env(cls, **overrides: object) -> "Settings":
        load_dotenv()
        env = os.environ.get
        values: dict[str, object] = {
            "groq_api_key": env("GROQ_API_KEY", ""),
            "gemini_api_key": env("GEMINI_API_KEY", ""),
            "models": _split(env("LLM_MODELS")) or cls.models,
            "search_models": _split(env("SEARCH_MODELS")) or cls.search_models,
            "max_pages": int(env("MAX_PAGES", str(cls.max_pages))),
            "context_tokens": int(env("CONTEXT_TOKENS", str(cls.context_tokens))),
            "page_timeout_ms": int(env("PAGE_TIMEOUT_MS", str(cls.page_timeout_ms))),
            "browser_channel": env("BROWSER_CHANNEL") or None,
        }
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**values)  # type: ignore[arg-type]
