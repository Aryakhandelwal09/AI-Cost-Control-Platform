"""Async database access. One code path for SQLite (dev) and Supabase Postgres (prod).

Inserts use ON CONFLICT (id) DO NOTHING, so a row that is retried, or spilled to disk
after a timed-out-but-committed insert, can never be stored twice.
"""
import asyncio
import warnings
from datetime import datetime
from functools import lru_cache

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from .config import settings

# SQLite stores Decimal as float and warns about it; harmless at 6 decimal places.
warnings.filterwarnings("ignore", message=r".*does \*not\* support Decimal objects natively.*")

metadata = sa.MetaData()

requests_table = sa.Table(
    "requests", metadata,
    sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
    sa.Column("created_at", sa.DateTime(timezone=True)),
    sa.Column("team", sa.Text),
    sa.Column("feature", sa.Text),
    sa.Column("model", sa.Text),
    sa.Column("prompt_tokens", sa.Integer),
    sa.Column("completion_tokens", sa.Integer),
    sa.Column("latency_ms", sa.Integer),
    sa.Column("cost_usd", sa.Numeric(10, 6)),
    sa.Column("prompt_hash", sa.Text),
    sa.Column("prompt_preview", sa.Text),   # first ~80 chars of the last user message (evidence for agents)
    sa.Column("rejected", sa.Boolean, default=False),
    sa.Column("degraded", sa.Boolean, default=False),
)


def normalize_url(url: str) -> str:
    """Accept the plain URLs Supabase shows and make them async-driver URLs."""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+asyncpg://" + url[len(prefix):]
    return url


@lru_cache
def get_engine() -> AsyncEngine:
    url = normalize_url(settings.database_url)
    if url.startswith("postgresql"):
        return create_async_engine(
            url,
            pool_size=3, max_overflow=2, pool_pre_ping=True,
            # Supabase's pooler (pgbouncer) does not support prepared statements
            connect_args={"statement_cache_size": 0, "prepared_statement_cache_size": 0},
        )
    return create_async_engine(url)


async def dispose_engine() -> None:
    if get_engine.cache_info().currsize:
        await get_engine().dispose()


def _insert_ignore(engine: AsyncEngine):
    if engine.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert(requests_table).on_conflict_do_nothing(index_elements=["id"])


async def insert_rows(rows: list[dict]) -> None:
    """Insert rows in one transaction; duplicates by id are skipped silently."""
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.execute(_insert_ignore(engine), rows)


async def count_requests() -> int:
    async with get_engine().connect() as conn:
        return (await conn.execute(sa.select(sa.func.count()).select_from(requests_table))).scalar_one()


def parse_dt(value) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(value)


async def load_teams() -> list[dict]:
    async with get_engine().connect() as conn:
        rows = (await conn.execute(sa.text("SELECT key_hash, team, daily_cap_usd, default_model FROM teams"))).all()
    return [{"key_hash": r[0], "team": r[1], "daily_cap_usd": float(r[2] or 0), "default_model": r[3]} for r in rows]


async def spend_since(team: str, start: datetime) -> float:
    """Total cost logged for a team since `start` (rejected rows cost 0, so they add nothing)."""
    q = sa.select(sa.func.coalesce(sa.func.sum(requests_table.c.cost_usd), 0)).where(
        requests_table.c.team == team, requests_table.c.created_at >= start)
    async with get_engine().connect() as conn:
        return float((await conn.execute(q)).scalar_one() or 0)


async def read_with_retry(fn, *args, tries: int = 2):
    """DB read with timeout; retry once, then raise the last error (callers fall back to cache)."""
    last = None
    for _ in range(tries):
        try:
            return await asyncio.wait_for(fn(*args), timeout=settings.db_read_timeout_s)
        except Exception as e:
            last = e
            await asyncio.sleep(0.3)
    raise last


async def fetch_requests_since(since: datetime) -> list[dict]:
    """Completed, non-degraded requests since `since`, oldest first (what the agents analyze)."""
    t = requests_table
    q = (sa.select(t.c.id, t.c.created_at, t.c.team, t.c.feature, t.c.model, t.c.prompt_tokens,
                   t.c.completion_tokens, t.c.cost_usd, t.c.prompt_hash, t.c.prompt_preview)
         .where(t.c.created_at >= since,
                sa.func.coalesce(t.c.rejected, sa.false()) == sa.false(),
                sa.func.coalesce(t.c.degraded, sa.false()) == sa.false())
         .order_by(t.c.created_at))
    async with get_engine().connect() as conn:
        rows = (await conn.execute(q)).mappings().all()
    return [{**r, "id": str(r["id"]), "cost_usd": float(r["cost_usd"] or 0)} for r in rows]


async def fetch_all_since(since: datetime) -> list[dict]:
    """Every logged row since `since`, including rejected and degraded ones (the dashboard shows them)."""
    t = requests_table
    q = sa.select(*t.c).where(t.c.created_at >= since).order_by(t.c.created_at)
    async with get_engine().connect() as conn:
        rows = (await conn.execute(q)).mappings().all()
    return [{**r, "id": str(r["id"]), "cost_usd": float(r["cost_usd"] or 0)} for r in rows]


async def load_teams_public() -> list[dict]:
    """Teams WITHOUT their API keys: all the dashboard needs, and all its read-only DB login may read."""
    async with get_engine().connect() as conn:
        rows = (await conn.execute(sa.text("SELECT team, daily_cap_usd, default_model FROM teams"))).all()
    return [{"team": r[0], "daily_cap_usd": float(r[1] or 0), "default_model": r[2]} for r in rows]
