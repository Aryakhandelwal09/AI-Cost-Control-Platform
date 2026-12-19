"""Request logging that never loses a row and never crashes the request path.

Flow: try the DB insert 3 times (3 s each) -> if all fail, append the row to
spillover/offline_log.jsonl. backfill.py later moves spilled rows into the database.
"""
import asyncio
import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from .config import settings
from .db import insert_rows

log = logging.getLogger("gateway.logger")

_PUNCT = re.compile(r"[^\w\s]")
_SPACES = re.compile(r"\s+")


def prompt_hash(messages: list[dict]) -> str:
    """sha256 of the normalized prompt (lowercase, punctuation and extra spaces removed).

    "How do I reset my password?" and "how do i reset my  password" hash the same,
    which is what Agent 1 groups on.
    """
    text = " ".join(f"{m['role']}:{m['content']}" for m in messages)
    norm = _SPACES.sub(" ", _PUNCT.sub(" ", text.lower())).strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def preview(messages: list[dict], limit: int = 80) -> str:
    """First ~80 chars of the last user message: a human-readable label for duplicate groups."""
    last = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    return _SPACES.sub(" ", last).strip()[:limit]


def build_row(*, team, feature, model, prompt_tokens, completion_tokens, latency_ms,
              cost_usd, prompt_hash_value, rejected=False, degraded=False, prompt_preview=None) -> dict:
    return {
        "id": str(uuid.uuid4()),
        "created_at": datetime.now(timezone.utc),
        "team": team,
        "feature": feature,
        "model": model,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "latency_ms": latency_ms,
        "cost_usd": Decimal(str(round(cost_usd, 6))),
        "prompt_hash": prompt_hash_value,
        "prompt_preview": prompt_preview,
        "rejected": rejected,
        "degraded": degraded,
    }


def _json_default(o):
    if isinstance(o, datetime):
        return o.isoformat()
    if isinstance(o, Decimal):
        return str(o)
    raise TypeError(type(o))


def append_jsonl(path: str, row: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=_json_default) + "\n")


def row_from_json(line: str) -> dict:
    """Inverse of append_jsonl: restores types so the row can be inserted."""
    row = json.loads(line)
    row["created_at"] = datetime.fromisoformat(row["created_at"])
    row["cost_usd"] = Decimal(str(row["cost_usd"]))
    row.setdefault("prompt_preview", None)   # lines spilled before this column existed
    return row


async def log_request(row: dict) -> bool:
    """Returns True if stored in the DB, False if it was spilled to disk. Never raises."""
    for attempt in range(3):
        try:
            await asyncio.wait_for(insert_rows([row]), timeout=settings.db_write_timeout_s)
            return True
        except Exception as e:  # DB down, slow, paused, or schema missing
            log.warning("DB insert attempt %d/3 failed: %r", attempt + 1, e)
            await asyncio.sleep(0.5 * (attempt + 1))
    try:
        append_jsonl(settings.spillover_path, row)
        log.error("DB unreachable: row %s saved to %s (run backfill.py later)", row["id"], settings.spillover_path)
    except Exception:
        log.exception("Could not write spillover file; row lost: %s", row)
    return False
