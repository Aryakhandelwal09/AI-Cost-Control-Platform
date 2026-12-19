"""Create dev.db (SQLite) from schema_sqlite.sql and load seed.sql. Safe to re-run.

Run:  python scripts/init_local_db.py   (after scripts/make_seed.py)
"""
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
db, seed = ROOT / "dev.db", ROOT / "seed.sql"
if not seed.exists():
    sys.exit("seed.sql not found. Run: python scripts/make_seed.py")

con = sqlite3.connect(db)
con.executescript((ROOT / "schema_sqlite.sql").read_text())
con.executescript(seed.read_text())
con.commit()
tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
print("Tables:", tables)
for team, cap, model in con.execute("SELECT team, daily_cap_usd, default_model FROM teams ORDER BY team"):
    print(f"  {team:14s} cap ${cap}  {model}")
con.close()
