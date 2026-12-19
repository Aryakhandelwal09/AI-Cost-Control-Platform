"""One-time upgrade: add the prompt_preview column to an EXISTING database.

Run once per database (it uses DATABASE_URL from .env.local):
  1. with SQLite:   DATABASE_URL=sqlite+aiosqlite:///./dev.db
  2. with Supabase: DATABASE_URL=postgresql://postgres.<ref>:<password>@...pooler.supabase.com:5432/postgres
Safe to run twice. (New databases created from the updated schema files already have the column.)
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sqlalchemy as sa  # noqa: E402

from gateway.db import dispose_engine, get_engine  # noqa: E402


async def main():
    eng = get_engine()
    stmt = ("ALTER TABLE requests ADD COLUMN IF NOT EXISTS prompt_preview text"
            if eng.dialect.name == "postgresql" else "ALTER TABLE requests ADD COLUMN prompt_preview TEXT")
    try:
        async with eng.begin() as conn:
            await conn.execute(sa.text(stmt))
        print(f"Added prompt_preview to the {eng.dialect.name} database.")
    except Exception as e:
        if "duplicate column" in str(e).lower() or "already exists" in str(e).lower():
            print("Column prompt_preview already exists. Nothing to do.")
        else:
            print("MIGRATION FAILED:", repr(e))
    finally:
        await dispose_engine()


asyncio.run(main())
