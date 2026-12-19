"""Watch the rogue-script team hit its daily cap (the demo moment).

  python scripts/cap_demo.py           # needs the gateway running with MOCK_LLM=true (spends no quota)
  python scripts/cap_demo.py --real    # allow real provider calls (uses your free quota!)
"""
import os
import sys
from pathlib import Path

import httpx

BASE = os.getenv("GATEWAY_BASE", "http://localhost:8000").rstrip("/")
ROOT = Path(__file__).resolve().parent.parent
key = os.getenv("GATEWAY_KEY")
f = ROOT / ".team_keys.env"
if not key and f.exists():
    for line in f.read_text().splitlines():
        if line.startswith("KEY_ROGUE_SCRIPT="):
            key = line.split("=", 1)[1].strip()
if not key:
    sys.exit("No rogue-script key found. Run scripts/make_seed.py first (or set GATEWAY_KEY).")

with httpx.Client(timeout=60) as c:
    health = c.get(f"{BASE}/health").json()
    if not health["mock_llm"] and "--real" not in sys.argv:
        sys.exit("Gateway is in REAL mode and this would burn free-tier quota. Set MOCK_LLM=true or pass --real.")
    body = {"messages": [{"role": "user", "content": "Summarize the latest report again."}], "max_tokens": 300}
    h = {"Authorization": f"Bearer {key}"}
    total, sent = 0.0, 0
    for i in range(1, 401):
        r = c.post(f"{BASE}/v1/chat/completions", json=body, headers=h)
        if r.status_code == 200:
            total += float(r.headers["x-gateway-cost-usd"])
            sent += 1
            if sent % 10 == 0:
                print(f"request {i:3d}: ok     spent so far ${total:.6f}")
        elif r.status_code == 429:
            print(f"request {i:3d}: 429 REJECTED after {sent} completed requests (${total:.6f} spent)")
            print("   ", r.json()["error"]["message"])
            for j in range(3):
                r = c.post(f"{BASE}/v1/chat/completions", json=body, headers=h)
                print(f"    next attempt: {r.status_code} (rejected, costs nothing)")
            break
        else:
            sys.exit(f"Unexpected {r.status_code}: {r.text}")
    else:
        print("Cap never reached in 400 requests. Check the rogue-script cap in the teams table.")
