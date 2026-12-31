"""API key -> team lookup.

Teams are cached in memory (refreshed every 60 s) so auth does not hit the database on
every request. If the database is down, the last good cache keeps serving; with no cache
at all the gateway answers 503 (it cannot verify a key) instead of letting anyone in.
"""
import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass

from fastapi import Request

from .db import load_teams, read_with_retry
from .errors import GatewayError

log = logging.getLogger("gateway.auth")

TTL_S = 60                 # normal refresh interval
MIN_RETRY_S = 10           # never hit a failing/slow DB more often than this
UNKNOWN_KEY_REFRESH_S = 10 # an unknown key may be a newly added team: refresh at most this often


def hash_key(key: str) -> str:
    """SHA-256 of a team key. Only the hash is stored; keys are long random strings, so no salt is needed."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Team:
    name: str
    key_hash: str
    daily_cap_usd: float
    default_model: str | None


class TeamDirectory:
    def __init__(self):
        self._teams: dict[str, Team] = {}
        self._loaded_at = float("-inf")
        self._last_attempt = float("-inf")
        self._lock = asyncio.Lock()

    async def _refresh(self) -> None:
        self._last_attempt = time.monotonic()
        try:
            rows = await read_with_retry(load_teams)
        except Exception as e:
            log.warning("Could not refresh teams (%r); using cached copy (%d teams)", e, len(self._teams))
            return
        self._teams = {r["key_hash"]: Team(r["team"], r["key_hash"], r["daily_cap_usd"], r["default_model"]) for r in rows}
        self._loaded_at = time.monotonic()

    async def _maybe_refresh(self, max_age: float) -> None:
        async with self._lock:
            now = time.monotonic()
            retry_gap = 2 if not self._teams else MIN_RETRY_S
            if now - self._loaded_at > max_age and now - self._last_attempt >= retry_gap:
                await self._refresh()

    async def lookup(self, key: str) -> Team | None:
        await self._maybe_refresh(TTL_S)
        if not self._teams:
            raise GatewayError(503, "auth_unavailable", "Cannot verify API keys right now (database unreachable). Retry shortly.")
        digest = hash_key(key)
        team = self._teams.get(digest)
        if team is None:
            await self._maybe_refresh(UNKNOWN_KEY_REFRESH_S)
            team = self._teams.get(digest)
        return team


directory = TeamDirectory()


def extract_key(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    return request.headers.get("x-api-key") or None


async def require_team(request: Request) -> Team:
    """FastAPI dependency: 401 for a missing/unknown key (nothing logged, no provider call)."""
    key = extract_key(request)
    team = await directory.lookup(key) if key else None
    if team is None:
        raise GatewayError(401, "invalid_api_key", "Missing or unknown API key. Send 'Authorization: Bearer <key>'.",
                           headers={"WWW-Authenticate": "Bearer"})
    return team
