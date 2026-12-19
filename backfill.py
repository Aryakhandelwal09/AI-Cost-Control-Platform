"""Move spilled rows from spillover/offline_log.jsonl into the database.

Run when the database is back:   python backfill.py
Safe to run repeatedly: rows are inserted with ON CONFLICT DO NOTHING, rows that
still fail stay in the spillover file, and the dashboard button can call run_backfill().
"""
import asyncio
import os
from pathlib import Path

from gateway.config import settings
from gateway.db import count_requests, dispose_engine, insert_rows
from gateway.logger import append_jsonl, row_from_json

BATCH = 100
BATCH_TIMEOUT_S = 15


def _read_lines(p: Path) -> list[str]:
    return [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


async def run_backfill() -> dict:
    spill = Path(settings.spillover_path)
    proc = Path(str(spill) + ".processing")   # holds rows being moved; survives a crash
    bad_path = str(spill) + ".bad"

    lines: list[str] = _read_lines(proc) if proc.exists() else []
    if spill.exists():
        tmp = Path(str(spill) + ".tmp")
        os.replace(spill, tmp)                # new spills go to a fresh file meanwhile
        lines += _read_lines(tmp)
        proc.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        tmp.unlink()
    if not lines:
        proc.unlink(missing_ok=True)
        return {"sent": 0, "new_rows": 0, "duplicates_skipped": 0, "remaining": 0, "bad_lines": 0}

    rows, bad = [], 0
    for ln in lines:
        try:
            rows.append((ln, row_from_json(ln)))
        except Exception:
            bad += 1
            Path(bad_path).open("a", encoding="utf-8").write(ln + "\n")

    sent, leftover = 0, []
    try:
        before = await count_requests()
    except Exception as e:
        before = None
        leftover = [ln for ln, _ in rows]     # DB unreachable: keep everything
        print(f"Database unreachable: {e!r}")
    else:
        for i in range(0, len(rows), BATCH):
            chunk = rows[i:i + BATCH]
            try:
                await asyncio.wait_for(insert_rows([r for _, r in chunk]), timeout=BATCH_TIMEOUT_S)
                sent += len(chunk)
            except Exception as e:
                print(f"Batch failed ({e!r}); keeping the remaining rows for the next run")
                leftover = [ln for ln, _ in rows[i:]]
                break

    new_rows = 0
    if before is not None:
        try:
            new_rows = await count_requests() - before
        except Exception:
            new_rows = sent

    if leftover:
        proc.write_text("\n".join(leftover) + "\n", encoding="utf-8")
    else:
        proc.unlink(missing_ok=True)
    return {"sent": sent, "new_rows": new_rows, "duplicates_skipped": sent - new_rows,
            "remaining": len(leftover), "bad_lines": bad}


if __name__ == "__main__":
    async def _main():
        try:
            print(await run_backfill())
        finally:
            await dispose_engine()
    asyncio.run(_main())
