import os, sqlite3, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp())
# Set before the app is imported: throwaway database, no network, no real keys
os.environ.update(DATABASE_URL=f"sqlite+aiosqlite:///{TMP/'test.db'}", MOCK_LLM="true",
                  SPILLOVER_PATH=str(TMP / "spill.jsonl"), PROVIDER_CHAIN="groq,gemini,mock",
                  ENV_FILE=str(TMP / "none"))
con = sqlite3.connect(TMP / "test.db")
con.executescript((ROOT / "schema_sqlite.sql").read_text())
con.commit()
con.close()
