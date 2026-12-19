"""Agent 1: finds repeated (cacheable) requests and ranks the savings in dollars.

How it works
  * Groups completed requests by (team, normalized prompt hash). Prompts that differ only in
    case, punctuation or spacing share a hash. No fuzzy or semantic matching.
  * A group with >= 3 requests is cacheable: the first request pays, the rest could be served
    from a cache for free. Savings = cost of requests 2..n (measured, not guessed).
  * Evidence: the exact request ids, times and costs behind every number.

Run:  python agents/cache_agent.py [--days 30] [--min 3]
The dashboard button calls run_cache_agent() and reads cache/cache_recommendations.json.
"""
import argparse
import asyncio
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gateway.db import dispose_engine, fetch_requests_since, parse_dt, read_with_retry  # noqa: E402

OUTPUT = ROOT / "cache" / "cache_recommendations.json"
CAVEAT = ("Assumes identical prompts can safely reuse the first answer (no time-sensitive or "
          "personalized content). This is a cost claim, not a quality claim.")


def _utc(dt) -> datetime:
    dt = parse_dt(dt)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _ev(r: dict) -> dict:
    return {"id": r["id"], "at": _utc(r["created_at"]).isoformat(timespec="seconds"),
            "cost_usd": round(r["cost_usd"], 6), "tokens": (r["prompt_tokens"] or 0) + (r["completion_tokens"] or 0)}


async def run_cache_agent(days: int = 30, min_occurrences: int = 3, write: bool = True) -> dict:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = await read_with_retry(fetch_requests_since, since)
    for r in rows:
        r["created_at"] = _utc(r["created_at"])

    workload = sum(r["cost_usd"] for r in rows)
    team_cost = defaultdict(float)
    groups = defaultdict(list)
    for r in rows:
        team_cost[r["team"]] += r["cost_usd"]
        if r["prompt_hash"]:
            groups[(r["team"], r["prompt_hash"])].append(r)

    span_days = 1.0
    if len(rows) > 1:
        span_days = max(1.0, (rows[-1]["created_at"] - rows[0]["created_at"]).total_seconds() / 86400)

    recs = []
    for (team, h), g in groups.items():
        n = len(g)
        if n < min_occurrences:
            continue
        g.sort(key=lambda r: r["created_at"])
        total = sum(r["cost_usd"] for r in g)
        saved = sum(r["cost_usd"] for r in g[1:])
        previews = Counter(r["prompt_preview"] for r in g if r["prompt_preview"])
        label = previews.most_common(1)[0][0] if previews else "(no preview: logged before the preview column existed)"
        feature = Counter(r["feature"] for r in g if r["feature"]).most_common(1)
        recs.append({
            "agent": "cache", "team": team, "feature": feature[0][0] if feature else None,
            "model": Counter(r["model"] for r in g).most_common(1)[0][0],
            "prompt_preview": label, "prompt_hash": h[:12], "occurrences": n,
            "total_cost_usd": round(total, 6), "savings_usd": round(saved, 6),
            "savings_monthly_usd": round(saved / span_days * 30, 4),
            "share_of_team_spend_pct": round(100 * total / team_cost[team], 1) if team_cost[team] else 0.0,
            "action": f"Cache this answer (e.g. 24h TTL). The first request pays; the other {n - 1} would be free.",
            "evidence": {"paid_request": _ev(g[0]), "served_from_cache_instead": [_ev(r) for r in g[1:6]],
                         "all_request_ids": [r["id"] for r in g[:25]], "total_requests_in_group": n},
            "caveat": CAVEAT,
        })
    recs.sort(key=lambda x: x["savings_usd"], reverse=True)
    for i, r in enumerate(recs, 1):
        r["rank"] = i

    total_saved = sum(r["savings_usd"] for r in recs)
    result = {
        "agent": "cache", "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "window_days": days, "min_occurrences": min_occurrences,
        "summary": {
            "analyzed_requests": len(rows), "workload_cost_usd": round(workload, 6),
            "observed_span_days": round(span_days, 2), "duplicate_groups": len(recs),
            "duplicate_requests": sum(r["occurrences"] for r in recs),
            "savings_usd": round(total_saved, 6),
            "savings_pct_of_workload": round(100 * total_saved / workload, 1) if workload else 0.0,
            "projected_monthly_savings_usd": round(total_saved / span_days * 30, 4),
            "projection_note": "Assumes the observed traffic pattern repeats every day. Costs are at list price.",
        },
        "recommendations": recs,
    }
    if write:
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def print_report(res: dict, top: int = 8) -> None:
    s = res["summary"]
    print(f"Analyzed {s['analyzed_requests']} requests (${s['workload_cost_usd']:.6f} at list price) "
          f"over {s['observed_span_days']} day(s).")
    if not res["recommendations"]:
        print("No request repeated 3+ times. Nothing to cache yet. Run the simulator for more data.")
        return
    print(f"Found {s['duplicate_groups']} cacheable prompts ({s['duplicate_requests']} requests).")
    print(f"Caching them saves ${s['savings_usd']:.6f} = {s['savings_pct_of_workload']}% of the workload "
          f"(~${s['projected_monthly_savings_usd']:.4f}/month if this pattern repeats daily).\n")
    print(f"{'#':<3}{'team':<14}{'x':>4}{'saves':>12}{'/month':>11}  prompt")
    for r in res["recommendations"][:top]:
        print(f"{r['rank']:<3}{r['team']:<14}{r['occurrences']:>4}{'$' + format(r['savings_usd'], '.6f'):>12}"
              f"{'$' + format(r['savings_monthly_usd'], '.4f'):>11}  {r['prompt_preview'][:50]}")
    print(f"\nSaved to {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--min", type=int, default=3, dest="min_occurrences")
    a = ap.parse_args()

    async def _main():
        try:
            print_report(await run_cache_agent(a.days, a.min_occurrences))
        except Exception as e:
            sys.exit(f"Could not read the database: {e!r}")
        finally:
            await dispose_engine()
    asyncio.run(_main())
