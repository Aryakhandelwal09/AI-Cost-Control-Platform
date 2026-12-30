"""Hardcoded price table: USD per 1M tokens (input, output).

Why it exists: on the free tier you pay $0, but the platform still needs a dollar
cost per request to enforce caps, rank waste and show savings. These are LIST prices,
so every dollar figure in the dashboard means "cost at list price".

Only the RATIO between models matters for Agent 2's recommendations.
Verify the real numbers once before demo day (groq.com/pricing).
"""
from dataclasses import dataclass

PRICES_AS_OF = "2026-12-30"


@dataclass(frozen=True)
class ModelPrice:
    input_per_m: float
    output_per_m: float
    tier: str          # "cheap" | "expensive" | "free"
    verified: bool     # False = placeholder, shown as such on the dashboard
    provider: str


PRICES: dict[str, ModelPrice] = {
    # Groq (list prices from console.groq.com/docs/models, checked 30 Dec 2026)
    "openai/gpt-oss-20b":  ModelPrice(0.17,  0.36, "cheap",     True,  "groq"),
    "openai/gpt-oss-120b": ModelPrice(0.33,  0.71, "expensive", True,  "groq"),
    # Gemini backup: third-party figures, NOT yet confirmed on Google's pricing page
    "gemini-3.1-flash-lite": ModelPrice(0.25, 1.50, "cheap",   False, "gemini"),
    # Retired 1 Jun 2026; kept only so old logged rows can still be read
    "gemini-2.0-flash":    ModelPrice(0.10,  0.40, "cheap",     False, "gemini"),
    # Terminal fallback: costs nothing
    "mock":                ModelPrice(0.0,   0.0,  "free",      True,  "mock"),
}

# Which model each team's feature uses by default (the simulator and teams.default_model read this)
DEFAULT_MODEL_BY_TEAM = {
    "support-bot": "openai/gpt-oss-20b",
    "email-drafter": "openai/gpt-oss-120b",   # deliberately overkill for short drafts
    "rogue-script": "openai/gpt-oss-20b",
}


def get_price(model: str) -> ModelPrice:
    try:
        return PRICES[model]
    except KeyError:
        raise ValueError(f"No price for model {model!r}. Add it to PRICES in pricing.py") from None


def compute_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Cost in USD at list price, rounded to 6 decimals (matches numeric(10,6))."""
    p = get_price(model)
    cost = prompt_tokens * p.input_per_m / 1_000_000 + completion_tokens * p.output_per_m / 1_000_000
    return round(cost, 6)


def estimate_cost(models: list[str], prompt_tokens: int, max_tokens: int) -> float:
    """Upper estimate for one request: the priciest of the models that might answer it."""
    return max(compute_cost(m, prompt_tokens, max_tokens) for m in models)


def cheaper_alternative(model: str) -> str | None:
    """Cheapest verified real model priced below `model` (used by Agent 2). None if already cheapest."""
    cur = get_price(model)
    cur_total = cur.input_per_m + cur.output_per_m
    candidates = [
        (m, p) for m, p in PRICES.items()
        if p.tier != "free" and p.verified and (p.input_per_m + p.output_per_m) < cur_total
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda mp: mp[1].input_per_m + mp[1].output_per_m)[0]
