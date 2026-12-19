"""Smoke test for a RUNNING gateway.   Start it:  uvicorn gateway.main:app --reload
Then:  python scripts/smoke_test.py   (set GATEWAY_BASE to test the deployed Space)
Team keys are read from .team_keys.env (made by make_seed.py) or the GATEWAY_KEY variable.
"""
import os
import sys
from pathlib import Path

import httpx

BASE = os.getenv("GATEWAY_BASE", "http://localhost:8000").rstrip("/")
ROOT = Path(__file__).resolve().parent.parent
ok = True


def load_key() -> str | None:
    if os.getenv("GATEWAY_KEY"):
        return os.environ["GATEWAY_KEY"]
    f = ROOT / ".team_keys.env"
    if f.exists():
        for line in f.read_text().splitlines():
            if line.startswith("KEY_SUPPORT_BOT="):
                return line.split("=", 1)[1].strip()
    return None


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


body = {"messages": [{"role": "user", "content": "How do I reset my password?"}]}
url = f"{BASE}/v1/chat/completions"
key = load_key()

with httpx.Client(timeout=30) as c:
    r = c.get(f"{BASE}/health")
    check("health responds 200", r.status_code == 200, r.text)
    print("     ", r.json())

    r = c.post(url, json=body)
    check("no API key returns 401", r.status_code == 401, r.text)
    r = c.post(url, json=body, headers={"Authorization": "Bearer wrong-key"})
    check("wrong API key returns 401", r.status_code == 401, r.text)

    if not key:
        print("SKIP authenticated checks: no key found (run scripts/make_seed.py or set GATEWAY_KEY)")
    else:
        h = {"Authorization": f"Bearer {key}"}
        r = c.post(url, json=body, headers=h)
        check("valid key returns 200", r.status_code == 200, r.text)
        if r.status_code == 200:
            b = r.json()
            check("OpenAI-shaped body", b["choices"][0]["message"]["content"] and b["usage"]["total_tokens"] > 0)
            print("      team:", r.headers.get("x-gateway-team"), "| provider:", r.headers.get("x-gateway-provider"),
                  "| model:", r.headers.get("x-gateway-model"), "| cost $", r.headers.get("x-gateway-cost-usd"),
                  "| degraded:", r.headers.get("x-gateway-degraded"))
        r = c.post(url, json={**body, "model": "nope"}, headers=h)
        check("unknown model returns 400", r.status_code == 400, r.text)
        r = c.post(url, json={**body, "stream": True}, headers=h)
        check("stream=true returns 400", r.status_code == 400, r.text)
        r = c.post(url, json={"messages": []}, headers=h)
        check("empty messages returns 422", r.status_code == 422, r.text)

print("\nALL PASSED" if ok else "\nSOME CHECKS FAILED")
sys.exit(0 if ok else 1)
