"""Agent 2: finds jobs running on a pricier model than they need, using the price table.

How it works
  * Groups completed requests by (team, feature, model). For each group it asks pricing.py for
    the cheapest VERIFIED model priced below the one in use.
  * A group counts as a "simple job" when it is short-in, short-out: its 90th-percentile prompt
    and completion tokens are both under a threshold (default 500). Complex jobs are left alone.
  * Savings = what those exact requests cost minus what the SAME token counts would have cost
    on the cheaper model (price-table difference, not a guess).
  * It only SUGGESTS. It never switches anything, and it says plainly that quality is unverified.

Run:  python agents/model_agent.py [--days 30] [--min 5] [--max-prompt 500] [--max-completion 500]
The dashboard button calls run_model_agent() and reads cache/model_recommendations.json.
"""
import argparse
import asyncio
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gateway.db import dispose_engine, fetch_requests_since, parse_dt, read_with_retry  # noqa: E402
from gateway.pricing import PRICES, cheaper_alternative, compute_cost  # noqa: E402

OUTPUT = ROOT / "cache" / "model_recommendations.json"
CAVEAT = ("This is a COST claim, not a quality claim: answer quality on the cheaper model has not been "
          "verified. Test ~20 real prompts side by side before switching. Nothing is switched automatically.")


def _utc(dt) -> datetime:
    dt = parse_dt(dt)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _p90(values: list[int]) -> int:
    s = sorted(values)
    return s[min(len(s) - 1, int(0.9 * len(s)))]


def _price(model: str) -> dict:
    p = PRICES[model]
    return {"input_per_m": p.input_per_m, "output_per_m": p.output_per_m, "verified": p.verified}


async def run_model_agent(days: int = 30, min_requests: int = 5, max_prompt_tokens: int = 500,
                          max_completion_tokens: int = 500, write: bool = True) -> dict:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = await read_with_retry(fetch_requests_since, since)
    for r in rows:
        r["created_at"] = _utc(r["created_at"])
        r["prompt_tokens"] = r["prompt_tokens"] or 0
        r["completion_tokens"] = r["completion_tokens"] or 0

    workload = sum(r["cost_usd"] for r in rows)
    span_days = 1.0
    if len(rows) > 1:
        span_days = max(1.0, (rows[-1]["created_at"] - rows[0]["created_at"]).total_seconds() / 86400)

    groups = defaultdict(list)
    for r in rows:
        groups[(r["team"], r["feature"] or "(no feature)", r["model"])].append(r)

    recs, not_flagged = [], []
    already_cheapest = too_few = 0
    for (team, feature, model), g in groups.items():
        if model not in PRICES:
            continue
        alt = cheaper_alternative(model)
        if alt is None:
            already_cheapest += 1
            continue
        if len(g) < min_requests:
            too_few += 1
            continue
        p90_in, p90_out = _p90([r["prompt_tokens"] for r in g]), _p90([r["completion_tokens"] for r in g])
        if p90_in > max_prompt_tokens or p90_out > max_completion_tokens:
            not_flagged.append({"team": team, "feature": feature, "model": model, "requests": len(g),
                                "reason": f"not a simple job (p90 tokens in/out: {p90_in}/{p90_out}, "
                                          f"limits {max_prompt_tokens}/{max_completion_tokens})"})
            continue

        g.sort(key=lambda r: r["created_at"])
        # same price table on both sides, so a price change does not distort savings
        now_cost = sum(compute_cost(model, r["prompt_tokens"], r["completion_tokens"]) for r in g)
        alt_costs = [compute_cost(alt, r["prompt_tokens"], r["completion_tokens"]) for r in g]
        alt_cost = sum(alt_costs)
        saved = now_cost - alt_cost
        if saved <= 0:
            continue
        sample = [{"id": r["id"], "at": r["created_at"].isoformat(timespec="seconds"),
                   "tokens_in": r["prompt_tokens"], "tokens_out": r["completion_tokens"],
                   "cost_now_usd": round(r["cost_usd"], 6), "cost_on_suggested_usd": round(c, 6)}
                  for r, c in list(zip(g, alt_costs))[:5]]
        verified = PRICES[model].verified and PRICES[alt].verified
        recs.append({
            "agent": "model", "team": team, "feature": feature, "current_model": model, "suggested_model": alt,
            "requests": len(g), "median_tokens_in": int(median(r["prompt_tokens"] for r in g)),
            "median_tokens_out": int(median(r["completion_tokens"] for r in g)),
            "cost_now_usd": round(now_cost, 6), "cost_on_suggested_usd": round(alt_cost, 6),
            "savings_usd": round(saved, 6), "savings_pct_of_group": round(100 * saved / now_cost, 1),
            "savings_monthly_usd": round(saved / span_days * 30, 4),
            "price_ratio": round(now_cost / alt_cost, 2) if alt_cost else None,
            "prices_per_1m_tokens": {"current": _price(model), "suggested": _price(alt)},
            "prices_verified": verified,
            "action": (f"Route '{feature}' ({team}) from {model} to {alt}. These are short, simple requests "
                       f"(median {int(median(r['prompt_tokens'] for r in g))} tokens in, "
                       f"{int(median(r['completion_tokens'] for r in g))} out)."),
            "evidence": {"sample_requests": sample, "all_request_ids": [r["id"] for r in g[:25]],
                         "total_requests_in_group": len(g)},
            "caveat": CAVEAT + ("" if verified else " One of the two prices is a placeholder."),
        })
    recs.sort(key=lambda x: x["savings_usd"], reverse=True)
    for i, r in enumerate(recs, 1):
        r["rank"] = i

    total_saved = sum(r["savings_usd"] for r in recs)
    result = {
        "agent": "model", "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "window_days": days,
        "thresholds": {"min_requests": min_requests, "max_prompt_tokens": max_prompt_tokens,
                       "max_completion_tokens": max_completion_tokens},
        "summary": {
            "analyzed_requests": len(rows), "workload_cost_usd": round(workload, 6),
            "observed_span_days": round(span_days, 2), "groups_flagged": len(recs),
            "groups_already_cheapest": already_cheapest, "groups_too_few_requests": too_few,
            "groups_not_simple": len(not_flagged), "savings_usd": round(total_saved, 6),
            "savings_pct_of_workload": round(100 * total_saved / workload, 1) if workload else 0.0,
            "projected_monthly_savings_usd": round(total_saved / span_days * 30, 4),
            "projection_note": "Assumes the observed traffic pattern repeats every day. Costs are at list price.",
        },
        "recommendations": recs, "not_flagged": not_flagged,
    }
    if write:
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def print_report(res: dict) -> None:
    s = res["summary"]
    print(f"Analyzed {s['analyzed_requests']} requests (${s['workload_cost_usd']:.6f} at list price) "
          f"over {s['observed_span_days']} day(s).")
    print(f"Groups: {s['groups_flagged']} flagged | {s['groups_already_cheapest']} already on the cheapest model | "
          f"{s['groups_not_simple']} too complex to downgrade | {s['groups_too_few_requests']} too few requests")
    if not res["recommendations"]:
        print("No overkill-model usage found.")
    else:
        print(f"Switching them saves ${s['savings_usd']:.6f} = {s['savings_pct_of_workload']}% of the workload "
              f"(~${s['projected_monthly_savings_usd']:.4f}/month if this pattern repeats daily).\n")
        for r in res["recommendations"]:
            print(f"#{r['rank']} {r['team']} / {r['feature']}: {r['current_model']} -> {r['suggested_model']}")
            print(f"   {r['requests']} requests, ${r['cost_now_usd']:.6f} now vs ${r['cost_on_suggested_usd']:.6f} "
                  f"after = saves ${r['savings_usd']:.6f} ({r['savings_pct_of_group']}%), {r['price_ratio']}x cheaper")
    for n in res["not_flagged"]:
        print(f"   not flagged: {n['team']} / {n['feature']} on {n['model']}: {n['reason']}")
    print(f"\nSaved to {OUTPUT.relative_to(ROOT)}")
    print("Note: a cost claim only. Quality on the cheaper model is unverified.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--min", type=int, default=5, dest="min_requests")
    ap.add_argument("--max-prompt", type=int, default=500)
    ap.add_argument("--max-completion", type=int, default=500)
    a = ap.parse_args()

    async def _main():
        try:
            print_report(await run_model_agent(a.days, a.min_requests, a.max_prompt, a.max_completion))
        except Exception as e:
            sys.exit(f"Could not read the database: {e!r}")
        finally:
            await dispose_engine()
    asyncio.run(_main())
