import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import gateway.caps as caps
import gateway.main as main
import gateway.provider as provider
from agents.cache_agent import run_cache_agent
from agents.model_agent import run_model_agent
from gateway.auth import Team, require_team
from gateway.config import settings
from gateway.db import count_requests, dispose_engine, insert_rows
from gateway.logger import build_row, prompt_hash
from gateway.pricing import compute_cost, estimate_cost

MSG = [{"role": "user", "content": "hi"}]


def run(coro):
    async def wrapped():
        try:
            return await coro
        finally:
            await dispose_engine()
    return asyncio.run(wrapped())


def test_concurrent_requests_cannot_bypass_cap(monkeypatch):
    cap = 0.002
    main.app.dependency_overrides[require_team] = lambda: Team("burst", "k", cap, "openai/gpt-oss-20b")
    real = main.complete

    async def slow(*args):
        await asyncio.sleep(0.5)
        return await real(*args)
    monkeypatch.setattr(main, "complete", slow)

    async def go():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            return await asyncio.gather(*[client.post("/v1/chat/completions", json={"messages": MSG})
                                          for _ in range(200)])
    try:
        responses = run(go())
    finally:
        main.app.dependency_overrides.clear()
    accepted = [r for r in responses if r.status_code == 200]
    spent = sum(float(r.headers["x-gateway-cost-usd"]) for r in accepted)
    assert accepted and len(accepted) < 200
    assert spent <= cap
    assert all(r.status_code == 429 for r in responses if r not in accepted)


def test_settle_releases_reservation():
    async def go():
        t = caps.SpendTracker()
        first, _ = await t.reserve("a", 1.0, 1.0)
        blocked, _ = await t.reserve("a", 1.0, 1.0)
        t.settle(first, 0.1)
        second, spend = await t.reserve("a", 1.0, 1.0)
        return first, blocked, second, spend
    first, blocked, second, spend = run(go())
    assert first and blocked is None and second and spend == pytest.approx(0.1)


def test_spend_resets_at_utc_midnight(monkeypatch):
    today = datetime(2030, 1, 1, tzinfo=timezone.utc)

    async def go():
        t = caps.SpendTracker()
        monkeypatch.setattr(caps, "day_start", lambda: today)
        held, _ = await t.reserve("night", 0.001, 0.001)
        monkeypatch.setattr(caps, "day_start", lambda: today + timedelta(days=1))
        fresh, spend = await t.reserve("night", 0.001, 0.0005)
        t.settle(held, 0.001)   # yesterday's request finishing late
        return fresh, spend, t._get("night")
    fresh, spend, state = run(go())
    assert fresh and spend == 0
    assert state["amount"] == 0 and state["reserved"] == pytest.approx(0.0005)


def test_pricing():
    assert compute_cost("openai/gpt-oss-20b", 1_000_000, 1_000_000) == pytest.approx(0.53)
    assert estimate_cost(["openai/gpt-oss-20b", "gemini-3.1-flash-lite"], 0, 1_000_000) == pytest.approx(1.50)
    with pytest.raises(ValueError):
        compute_cost("nope", 1, 1)


@pytest.mark.parametrize("failing,expected", [((), "groq"), (("groq",), "gemini"), (("groq", "gemini"), "mock")])
def test_fallback_chain(monkeypatch, failing, expected):
    async def fake(name, model, messages, max_tokens, temperature):
        if name in failing:
            raise provider.RateLimitError(name)
        return provider.Completion("ok", model, name, 1, 1)
    monkeypatch.setattr(settings, "mock_llm", False)
    monkeypatch.setattr(provider, "_call_provider", fake)
    result = run(provider.complete(MSG, "openai/gpt-oss-20b"))
    assert result.provider == expected
    assert result.degraded == (expected == "mock")


def _row(team, model, text="same question"):
    return build_row(team=team, feature="f", model=model, prompt_tokens=100, completion_tokens=100,
                     latency_ms=1, cost_usd=compute_cost(model, 100, 100),
                     prompt_hash_value=prompt_hash([{"role": "user", "content": text}]))


def test_insert_is_idempotent_and_agents_compute_savings():
    async def go():
        before = await count_requests()
        rows = [_row("agents", "openai/gpt-oss-120b") for _ in range(5)]
        await insert_rows(rows)
        await insert_rows(rows)
        added = await count_requests() - before
        return added, await run_cache_agent(write=False), await run_model_agent(write=False)
    added, cache, model = run(go())
    assert added == 5
    rec = next(r for r in cache["recommendations"] if r["team"] == "agents")
    assert rec["savings_usd"] == pytest.approx(4 * compute_cost("openai/gpt-oss-120b", 100, 100))
    rec = next(r for r in model["recommendations"] if r["team"] == "agents")
    expected = 5 * (compute_cost("openai/gpt-oss-120b", 100, 100) - compute_cost("openai/gpt-oss-20b", 100, 100))
    assert rec["savings_usd"] == pytest.approx(expected)
