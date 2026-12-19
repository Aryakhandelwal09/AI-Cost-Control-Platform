"""Per-team daily spending caps (UTC day).

The check runs BEFORE the provider call, so a rejected request costs nothing.
Spend is tracked in memory (updated the instant a request completes, so a fast loop is
caught even though DB logging is asynchronous) and reconciled with the database every
60 s using max(memory, database). One request may cross the cap; everything after is rejected.
"""
import logging
import time
from datetime import datetime, timedelta, timezone

from .auth import Team
from .db import read_with_retry, spend_since

log = logging.getLogger("gateway.caps")
REFRESH_S = 60


def day_start() -> datetime:
    return datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def seconds_until_reset() -> int:
    return int((day_start() + timedelta(days=1) - datetime.now(timezone.utc)).total_seconds()) + 1


class SpendTracker:
    def __init__(self):
        self._state: dict[str, dict] = {}

    def _get(self, team: str) -> dict:
        start = day_start()
        st = self._state.get(team)
        if st is None or st["day"] != start:   # first use, or a new UTC day: spend resets to 0
            st = {"day": start, "amount": 0.0, "checked": float("-inf")}
            self._state[team] = st
        return st

    async def spend_today(self, team: str) -> float:
        st = self._get(team)
        if time.monotonic() - st["checked"] > REFRESH_S:
            st["checked"] = time.monotonic()   # set first so a failing DB is not hammered
            try:
                st["amount"] = max(st["amount"], await read_with_retry(spend_since, team, st["day"]))
            except Exception as e:
                log.warning("Spend lookup failed for %s (%r); using in-memory total $%.6f", team, e, st["amount"])
        return st["amount"]

    def add(self, team: str, cost: float) -> None:
        self._get(team)["amount"] += cost


tracker = SpendTracker()


async def check_cap(team: Team) -> tuple[bool, float]:
    """Returns (allowed, spend_today_usd)."""
    spend = await tracker.spend_today(team.name)
    return spend < team.daily_cap_usd, spend
