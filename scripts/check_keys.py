"""Compare the keys in .team_keys.env with the teams table of the database in DATABASE_URL.
Never prints a full key (only the last 4 characters).

  python scripts/check_keys.py
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gateway.auth import hash_key  # noqa: E402
from gateway.config import settings  # noqa: E402
from gateway.db import dispose_engine, get_engine, load_teams, read_with_retry  # noqa: E402

VARS = {"support-bot": "KEY_SUPPORT_BOT", "email-drafter": "KEY_EMAIL_DRAFTER", "rogue-script": "KEY_ROGUE_SCRIPT"}


async def main():
    f = ROOT / ".team_keys.env"
    if not f.exists():
        sys.exit(".team_keys.env not found. Run: python scripts/make_seed.py")
    file_keys = dict(l.split("=", 1) for l in f.read_text().splitlines() if "=" in l and not l.startswith("#"))
    eng = get_engine()
    host = settings.database_url.split("@")[-1] if "@" in settings.database_url else settings.database_url
    print(f"Gateway database (from .env.local): {eng.dialect.name}  [{host[:55]}]\n")
    try:
        db_teams = await read_with_retry(load_teams)
    except Exception as e:
        sys.exit(f"Cannot read the teams table: {e!r}")
    finally:
        await dispose_engine()
    by_name = {t["team"]: t["key_hash"] for t in db_teams}
    all_ok = True
    for team, var in VARS.items():
        mine, theirs = file_keys.get(var), by_name.get(team)
        if theirs is None:
            status = "MISSING in database"
        elif mine and hash_key(mine) == theirs:
            status = "OK"
        else:
            status = f"MISMATCH (file key ...{(mine or '????')[-4:]})"
        all_ok &= status == "OK"
        print(f"  {team:<14} {status}")
    print("\nAll keys match." if all_ok else "\nFix needed. See the steps in the chat.")


asyncio.run(main())
