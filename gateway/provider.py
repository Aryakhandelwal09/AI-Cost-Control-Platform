"""Provider layer: Groq -> Gemini -> Mock chain, plus MOCK_LLM offline mode.

Rules (from the resilience design):
  * MOCK_LLM=true  -> no network call at all, zero quota used.
  * Each real provider gets `provider_tries` attempts, each capped at `provider_timeout_s`.
  * A rate limit (429) skips straight to the next provider (retrying is pointless).
  * If every real provider fails, answer with a mock reply flagged degraded=True.
    complete() never raises: a gateway that always answers demos better than a stack trace.
"""
import asyncio
import logging
import time
from dataclasses import dataclass

import httpx

from .config import settings
from .pricing import PRICES
from .tokens import count_messages_tokens, count_tokens

log = logging.getLogger("gateway.provider")

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"
GEMINI_MODEL = "gemini-3.1-flash-lite"


class ProviderError(Exception):
    """Any provider failure that should trigger a retry or fallback."""


class RateLimitError(ProviderError):
    """HTTP 429: skip to the next provider without retrying."""


@dataclass
class Completion:
    text: str
    model: str            # model that actually answered (may differ from the requested one)
    provider: str         # groq | gemini | mock
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int = 0
    degraded: bool = False  # True only when real providers failed and the mock answered


def _model_for(provider: str, requested: str) -> str:
    if provider == "groq":
        p = PRICES.get(requested)
        return requested if p and p.provider == "groq" else DEFAULT_GROQ_MODEL
    if provider == "gemini":
        return GEMINI_MODEL
    return "mock"


_FILLER = ("thanks for reaching out here is a clear step by step answer to your question "
           "please let us know if anything else is unclear and we will gladly help").split()


def mock_completion(messages: list[dict], model: str = "mock", max_tokens=None, degraded: bool = False) -> Completion:
    """Offline reply. In MOCK_LLM mode it is attributed to the REQUESTED model with a realistic
    length, so cost, caps and both agents behave exactly as they would on real traffic.
    A degraded fallback (real providers failed) stays model="mock" and costs nothing."""
    last_user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    target_tokens = min(int((max_tokens or 150) * 0.7), 400)
    n_words = max(8, round(target_tokens / 1.3))
    body = " ".join(_FILLER[i % len(_FILLER)] for i in range(n_words))
    text = f"[mock reply to: {last_user[:40]}] {body}"
    return Completion(
        text=text, model=model, provider="mock",
        prompt_tokens=count_messages_tokens(messages),
        completion_tokens=count_tokens(text),
        degraded=degraded,
    )


async def _call_openai_compatible(url, api_key, model, messages, max_tokens, temperature, provider):
    if not api_key:
        raise ProviderError(f"{provider}: API key not set")
    payload = {"model": model, "messages": messages}
    payload["max_tokens"] = max_tokens or settings.default_max_tokens
    if temperature is not None:
        payload["temperature"] = temperature
    try:
        async with httpx.AsyncClient(timeout=settings.provider_timeout_s) as client:
            r = await client.post(url, json=payload, headers={"Authorization": f"Bearer {api_key}"})
    except httpx.HTTPError as e:
        raise ProviderError(f"{provider}: network error {e!r}") from e
    if r.status_code == 429:
        raise RateLimitError(f"{provider}: rate limited")
    if r.status_code >= 400:
        raise ProviderError(f"{provider}: HTTP {r.status_code} {r.text[:200]}")
    try:
        data = r.json()
        text = data["choices"][0]["message"].get("content") or ""
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise ProviderError(f"{provider}: unexpected response shape") from e
    usage = data.get("usage") or {}
    return Completion(
        text=text, model=model, provider=provider,
        prompt_tokens=usage.get("prompt_tokens") or count_messages_tokens(messages),
        completion_tokens=usage.get("completion_tokens") or count_tokens(text),
    )


async def _call_provider(provider, model, messages, max_tokens, temperature) -> Completion:
    if provider == "groq":
        return await _call_openai_compatible(GROQ_URL, settings.groq_api_key, model, messages, max_tokens, temperature, "groq")
    if provider == "gemini":
        return await _call_openai_compatible(GEMINI_URL, settings.gemini_api_key, model, messages, max_tokens, temperature, "gemini")
    raise ProviderError(f"unknown provider {provider}")


async def complete(messages: list[dict], requested_model: str, max_tokens=None, temperature=None) -> Completion:
    start = time.perf_counter()

    def done(c: Completion) -> Completion:
        c.latency_ms = int((time.perf_counter() - start) * 1000)
        return c

    if settings.mock_llm:
        return done(mock_completion(messages, requested_model, max_tokens))

    any_failed = False
    for provider in settings.chain:
        if provider == "mock":
            break
        model = _model_for(provider, requested_model)
        for attempt in range(1, settings.provider_tries + 1):
            try:
                result = await asyncio.wait_for(
                    _call_provider(provider, model, messages, max_tokens, temperature),
                    timeout=settings.provider_timeout_s,
                )
                return done(result)
            except RateLimitError as e:
                log.warning("%s rate limited, falling back (%s)", provider, e)
                any_failed = True
                break
            except (ProviderError, asyncio.TimeoutError) as e:
                log.warning("%s attempt %d/%d failed: %r", provider, attempt, settings.provider_tries, e)
                any_failed = True
                if attempt < settings.provider_tries:
                    await asyncio.sleep(0.5)
    return done(mock_completion(messages, "mock", max_tokens, degraded=any_failed))
