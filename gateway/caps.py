"""Per-team daily spending caps (UTC day).

The check runs BEFORE the provider call, so a rejected request costs nothing.
Each allowed request RESERVES its estimated cost before the provider call and the reservation
is replaced by the real cost afterwards, so concurrent requests cannot all slip under the cap.
Spend is reconciled with the database every 60 s using max(memory, database). The cap can be
overshot by about one request. Single gateway instance only: the counters live in memory.
"""
import asyncio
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
            st = {"day": start, "amount": 0.0, "reserved": 0.0, "checked": float("-inf"), "lock": asyncio.Lock()}
            self._state[team] = st
        return st

    async def _reconcile(self, team: str, st: dict) -> None:
        async with st["lock"]:   # others wait for the first read instead of seeing $0
            if time.monotonic() - st["checked"] <= REFRESH_S:
                return
            try:
                st["amount"] = max(st["amount"], await read_with_retry(spend_since, team, st["day"]))
            except Exception as e:
                log.warning("Spend lookup failed for %s (%r); using in-memory total $%.6f", team, e, st["amount"])
            st["checked"] = time.monotonic()   # also after a failure, so a down DB is not hammered

    async def reserve(self, team: str, cap: float, estimate: float) -> tuple[dict | None, float]:
        """Returns (reservation, committed_spend). reservation is None if the cap is reached."""
        st = self._get(team)
        await self._reconcile(team, st)
        # No await between this check and the increment, so it is atomic in asyncio.
        committed = st["amount"] + st["reserved"]
        if committed >= cap:
            return None, committed
        st["reserved"] += estimate
        return {"state": st, "estimate": estimate}, committed

    def settle(self, reservation: dict, cost: float) -> None:
        st = reservation["state"]
        st["reserved"] = max(0.0, st["reserved"] - reservation["estimate"])
        st["amount"] += cost


tracker = SpendTracker()
