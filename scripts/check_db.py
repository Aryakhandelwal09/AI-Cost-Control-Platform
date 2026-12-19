"""Show what the gateway has logged. Works on SQLite and Supabase (uses DATABASE_URL).

  python scripts/check_db.py               # counts, last 5 requests, spillover status
  python scripts/check_db.py --write-test  # also insert + delete one row (proves writes work)
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sqlalchemy as sa  # noqa: E402

from gateway.config import settings  # noqa: E402
from gateway.db import dispose_engine, get_engine, insert_rows, requests_table  # noqa: E402
from gateway.logger import build_row  # noqa: E402


async def main():
    eng = get_engine()
    print(f"Database: {eng.dialect.name}  ({settings.database_url.split('@')[-1][:60]})")
    try:
        async with eng.connect() as c:
            n = (await c.execute(sa.text("SELECT count(*) FROM requests"))).scalar_one()
            t = (await c.execute(sa.text("SELECT count(*) FROM teams"))).scalar_one()
            print(f"requests: {n} rows | teams: {t} rows")
            rows = (await c.execute(sa.text(
                "SELECT team, feature, model, cost_usd, degraded, substr(prompt_hash,1,8) FROM requests "
                "ORDER BY created_at DESC LIMIT 5"))).all()
            for r in rows:
                print("  ", tuple(r))
        if "--write-test" in sys.argv:
            row = build_row(team="_write_test", feature="check_db", model="mock", prompt_tokens=1,
                            completion_tokens=1, latency_ms=1, cost_usd=0, prompt_hash_value="x")
            await insert_rows([row])
            async with eng.begin() as c:
                await c.execute(sa.delete(requests_table).where(requests_table.c.team == "_write_test"))
            print("Write test OK (test row inserted and removed)")
    except Exception as e:
        print("DATABASE ERROR:", repr(e))
    finally:
        await dispose_engine()

    sp = Path(ROOT / settings.spillover_path)
    pending = len([ln for ln in sp.read_text().splitlines() if ln.strip()]) if sp.exists() else 0
    print(f"Spillover file: {pending} pending row(s)" + ("  -> run: python backfill.py" if pending else ""))


asyncio.run(main())
