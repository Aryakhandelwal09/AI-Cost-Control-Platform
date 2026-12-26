"""Data layer for the dashboard (no Streamlit imports, so it can be tested on its own).

Resilience: live data is read with a 5 s timeout and 2 tries. On failure the last good snapshot
(cache/last_snapshot.parquet + cache/last_teams.json) is served and the dashboard shows a
"stale data" badge instead of hanging.
"""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from .config import settings
from .db import dispose_engine, fetch_all_since, get_engine, load_teams_public, read_with_retry

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT = ROOT / settings.snapshot_path
TEAMS_SNAPSHOT = SNAPSHOT.with_name("last_teams.json")
CACHE_RESULTS = ROOT / "cache" / "cache_recommendations.json"
MODEL_RESULTS = ROOT / "cache" / "model_recommendations.json"
FETCH_DAYS = 30
EXCLUDED_FROM_HEADLINE = ("rogue-script", "demo-visitor")   # rogue loop is stopped by its cap; visitor traffic is not real workload
COLUMNS = ["id", "created_at", "team", "feature", "model", "prompt_tokens", "completion_tokens",
           "latency_ms", "cost_usd", "prompt_hash", "prompt_preview", "rejected", "degraded"]


def run_async(fn, *args):
    """Run an async function from Streamlit's synchronous script, with a fresh DB engine each time
    (async connections must not be reused across event loops)."""
    async def wrapper():
        try:
            return await fn(*args)
        finally:
            await dispose_engine()
            get_engine.cache_clear()
    return asyncio.run(wrapper())


def _to_frame(rows: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=COLUMNS)
    df["created_at"] = pd.to_datetime(df["created_at"], utc=True)
    df["cost_usd"] = df["cost_usd"].astype(float).fillna(0.0)
    for c in ("rejected", "degraded"):
        df[c] = df[c].fillna(False).astype(bool)
    for c in ("prompt_tokens", "completion_tokens", "latency_ms"):
        df[c] = pd.to_numeric(df[c]).fillna(0).astype(int)
    return df


async def _fetch(days: int):
    since = datetime.now(timezone.utc) - timedelta(days=days)
    return await read_with_retry(fetch_all_since, since), await read_with_retry(load_teams_public)


def load_data(days: int = FETCH_DAYS) -> tuple[pd.DataFrame, pd.DataFrame, str | None]:
    """Returns (requests, teams, stale_note). stale_note is None when the data is live."""
    try:
        rows, teams = run_async(_fetch, days)
        df, teams_df = _to_frame(rows), pd.DataFrame(teams, columns=["team", "daily_cap_usd", "default_model"])
        SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(SNAPSHOT)
        TEAMS_SNAPSHOT.write_text(teams_df.to_json(orient="records"))
        return df, teams_df, None
    except Exception as e:
        if SNAPSHOT.exists() and TEAMS_SNAPSHOT.exists():
            saved = datetime.fromtimestamp(SNAPSHOT.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            teams_df = pd.DataFrame(json.loads(TEAMS_SNAPSHOT.read_text()))
            return pd.read_parquet(SNAPSHOT), teams_df, f"Live database unreachable. Showing the cached snapshot from {saved}. ({type(e).__name__})"
        raise


def filter_window(df: pd.DataFrame, hours: float | None) -> pd.DataFrame:
    if hours is None or df.empty:
        return df
    return df[df["created_at"] >= datetime.now(timezone.utc) - timedelta(hours=hours)]


def kpis(df: pd.DataFrame) -> dict:
    return {"cost": float(df["cost_usd"].sum()), "requests": int((~df["rejected"]).sum()),
            "rejected": int(df["rejected"].sum()), "degraded": int(df["degraded"].sum())}


def spend_by(df: pd.DataFrame, col: str) -> pd.DataFrame:
    ok = df[~df["rejected"]]
    return ok.groupby(col, dropna=False)["cost_usd"].sum().reset_index().sort_values("cost_usd", ascending=False)


def time_series(df: pd.DataFrame) -> pd.DataFrame:
    """Cost per team per time bucket; bucket size adapts to how much time the data spans."""
    ok = df[~df["rejected"]]
    if ok.empty:
        return pd.DataFrame(columns=["bucket", "team", "cost_usd"])
    span = ok["created_at"].max() - ok["created_at"].min()
    freq = "1min" if span <= timedelta(hours=3) else "1h" if span <= timedelta(days=2) else "1D"
    g = ok.assign(bucket=ok["created_at"].dt.floor(freq)).groupby(["bucket", "team"])["cost_usd"].sum().reset_index()
    return g


def caps_table(df: pd.DataFrame, teams: pd.DataFrame) -> pd.DataFrame:
    """Per team: today's (UTC) spend against its daily cap."""
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    today = df[df["created_at"] >= start]
    spent = today[~today["rejected"]].groupby("team")["cost_usd"].sum()
    rejected = today[today["rejected"]].groupby("team").size()
    out = []
    for _, t in teams.iterrows():
        cap, s = float(t["daily_cap_usd"]), float(spent.get(t["team"], 0.0))
        pct = s / cap if cap else 0.0
        status = "CAP REACHED" if pct >= 1 else "Near cap" if pct >= 0.8 else "OK"
        out.append({"team": t["team"], "cap_usd": cap, "spent_today_usd": s, "pct_of_cap": pct,
                    "status": status, "rejected_today": int(rejected.get(t["team"], 0))})
    return pd.DataFrame(out)


def load_results(path: Path) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def headline(df: pd.DataFrame, cache_res: dict | None, model_res: dict | None) -> dict | None:
    """The demo headline: ~$X/month off a $Y workload, Z% reduction.

    * teams in EXCLUDED_FROM_HEADLINE (rogue-script) are left out of both savings and workload;
    * if both agents flag the same (team, feature), only the larger saving counts (they overlap).
    """
    if cache_res is None and model_res is None:
        return None
    keep = lambda r: r["team"] not in EXCLUDED_FROM_HEADLINE  # noqa: E731
    cache = [r for r in (cache_res or {}).get("recommendations", []) if keep(r)]
    model = [r for r in (model_res or {}).get("recommendations", []) if keep(r)]
    by_key: dict[tuple, dict] = {}
    for r in cache:
        k = by_key.setdefault((r["team"], r["feature"]), {"cache": 0.0, "model": 0.0, "cache_m": 0.0, "model_m": 0.0})
        k["cache"] += r["savings_usd"]; k["cache_m"] += r["savings_monthly_usd"]
    for r in model:
        k = by_key.setdefault((r["team"], r["feature"]), {"cache": 0.0, "model": 0.0, "cache_m": 0.0, "model_m": 0.0})
        k["model"] += r["savings_usd"]; k["model_m"] += r["savings_monthly_usd"]
    saved = sum(max(k["cache"], k["model"]) for k in by_key.values())
    monthly = sum(max(k["cache_m"], k["model_m"]) for k in by_key.values())
    workload = float(df[(~df["rejected"]) & (~df["team"].isin(EXCLUDED_FROM_HEADLINE))]["cost_usd"].sum())
    return {"savings_usd": saved, "monthly_usd": monthly, "workload_usd": workload,
            "pct": 100 * saved / workload if workload else 0.0,
            "overlaps": sum(1 for k in by_key.values() if k["cache"] and k["model"]),
            "excluded": list(EXCLUDED_FROM_HEADLINE)}


def spillover_pending() -> int:
    n = 0
    base = ROOT / settings.spillover_path
    for p in (base, Path(str(base) + ".processing")):
        if p.exists():
            n += sum(1 for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip())
    return n


def reset_countdown(seconds: int | None = None) -> str:
    """Time until the daily caps reset (00:00 UTC), e.g. '5h 12m'."""
    if seconds is None:
        now = datetime.now(timezone.utc)
        seconds = int((now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1) - now).total_seconds())
    h, m = divmod(max(0, seconds) // 60, 60)
    return f"{h}h {m}m"


def recent_requests(df: pd.DataFrame, n: int = 10) -> pd.DataFrame:
    """The last n requests, newest first. Never includes prompt text."""
    cols = ["time (UTC)", "team", "feature", "model", "tokens", "cost (list price)", "status"]
    if df.empty:
        return pd.DataFrame(columns=cols)
    r = df.sort_values("created_at", ascending=False).head(n)
    status = ["rejected by cap" if rej else "fallback reply" if deg else "ok" for rej, deg in zip(r["rejected"], r["degraded"])]
    return pd.DataFrame({
        "time (UTC)": r["created_at"].dt.strftime("%Y-%m-%d %H:%M:%S"), "team": r["team"].values,
        "feature": r["feature"].fillna("").values, "model": r["model"].values,
        "tokens": (r["prompt_tokens"] + r["completion_tokens"]).values,
        "cost (list price)": [f"${v:.6f}" for v in r["cost_usd"]], "status": status})
