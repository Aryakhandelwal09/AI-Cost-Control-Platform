"""Traffic simulator: plays 3 teams against the gateway so the agents and dashboard have data.

  python simulator/simulate.py --requests 100            # local gateway, MOCK_LLM=true (free)
  python simulator/simulate.py --requests 50 --real      # gateway in REAL mode: uses free-tier quota
  python simulator/simulate.py --base https://<space>.hf.space --requests 50 --real

--requests N is the volume for support-bot (60%) and email-drafter (40%).
rogue-script is extra: it loops the same request until its daily cap stops it, then keeps
hammering ~15 more times so you can see the rejections (they cost nothing).
Team keys come from .team_keys.env (made by scripts/make_seed.py) or KEY_* environment variables.
"""
import argparse
import asyncio
import os
import random
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import httpx
from faker import Faker

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from gateway.pricing import DEFAULT_MODEL_BY_TEAM  # noqa: E402

class AuthError(Exception):
    """A team's key was rejected (401): stop the whole run with one clear message."""


TEAM_KEY_VAR = {"support-bot": "KEY_SUPPORT_BOT", "email-drafter": "KEY_EMAIL_DRAFTER", "rogue-script": "KEY_ROGUE_SCRIPT"}

# 20 FAQ questions. ~40% of support-bot traffic is these, repeated with cosmetic changes only
# (case, punctuation, spacing), which is exactly what Agent 1's normalized hash catches.
FAQS = [
    "How do I reset my password?", "Where can I track my order?", "What is your refund policy?",
    "How do I change my email address?", "How do I cancel my subscription?", "How long does delivery take?",
    "Which payment methods do you accept?", "Where can I download my invoice?", "How do I turn on two-factor authentication?",
    "How do I delete my account?", "How do I update my billing details?", "How much does shipping cost?",
    "How do I print a return label?", "How do I use a promo code?", "The app keeps crashing, what should I do?",
    "How can I talk to a human agent?", "How do I change my plan?", "How do I export my data?",
    "How do you protect my privacy?", "What are your support hours?",
]
TOPICS = [
    "rescheduling tomorrow's meeting", "thanking them for the interview", "asking for an invoice copy",
    "confirming a delivery date", "following up on a proposal", "apologizing for a late reply",
    "requesting a quick call", "sharing meeting notes", "welcoming them to the team",
    "asking for feedback on a draft", "confirming a booking", "declining an invitation politely",
]
ROGUE_PROMPT = "Summarize the latest sales report again and list the top 5 products."


def load_keys() -> dict:
    keys, f = {}, ROOT / ".team_keys.env"
    file_vars = {}
    if f.exists():
        for line in f.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                file_vars[k.strip()] = v.strip()
    for team, var in TEAM_KEY_VAR.items():
        val = os.getenv(var) or file_vars.get(var)
        if not val:
            sys.exit(f"Missing key {var}. Run scripts/make_seed.py (creates .team_keys.env) or set it in the environment.")
        keys[team] = val
    return keys


def cosmetic_variant(text: str, rng: random.Random) -> str:
    """Change only case/punctuation/spacing, so the normalized prompt hash stays identical."""
    choice = rng.choice(["same", "lower", "upper", "no_q", "double_q", "spaced"])
    return {
        "same": text, "lower": text.lower(), "upper": text.upper(),
        "no_q": text.rstrip("?"), "double_q": text.rstrip("?") + "??",
        "spaced": text.replace(" ", "  ", 2),
    }[choice]


@dataclass
class Stats:
    ok: int = 0
    rejected: int = 0
    skipped: int = 0
    degraded: int = 0
    cost: float = 0.0


class Sim:
    def __init__(self, base: str, keys: dict, real: bool, rpm: float, delay: float):
        self.url = f"{base}/v1/chat/completions"
        self.keys, self.real, self.gap, self.delay = keys, real, 60.0 / rpm, delay
        self.client = httpx.AsyncClient(timeout=10)       # 10 s per attempt, then retry or skip
        self.stats = defaultdict(Stats)
        self._next_slot: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def pace(self, model: str) -> None:
        """Real mode only: stay under the provider's per-model requests/minute limit."""
        if not self.real:
            return
        async with self._locks[model]:
            wait = self._next_slot.get(model, 0) - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._next_slot[model] = time.monotonic() + self.gap

    async def think(self, rng: random.Random, scale: float = 1.0) -> None:
        if self.delay > 0:
            await asyncio.sleep(self.delay * scale * rng.uniform(0.5, 1.5))

    async def send(self, team: str, feature: str, messages: list, max_tokens: int) -> str:
        """Returns ok | rejected | skipped. Backoff 1s, 2s, 4s, 4s (max 5 tries), then skip and carry on."""
        await self.pace(DEFAULT_MODEL_BY_TEAM[team])
        st = self.stats[team]
        headers = {"Authorization": f"Bearer {self.keys[team]}", "X-Feature": feature}
        body = {"messages": messages, "max_tokens": max_tokens}
        backoff = 1.0
        for attempt in range(1, 6):
            try:
                r = await self.client.post(self.url, json=body, headers=headers)
            except httpx.HTTPError:
                r = None
            if r is not None:
                if r.status_code == 200:
                    st.ok += 1
                    st.cost += float(r.headers.get("x-gateway-cost-usd", 0))
                    st.degraded += r.headers.get("x-gateway-degraded") == "true"
                    return "ok"
                if r.status_code == 429:
                    st.rejected += 1
                    return "rejected"
                if r.status_code == 401:
                    raise AuthError(f"401 for {team}: its key in .team_keys.env is not in the teams table the gateway is using.\n"
                                    f"Run: python scripts/check_keys.py")
                if r.status_code < 500:                       # other 4xx will not fix themselves
                    st.skipped += 1
                    print(f"  [{team}] skipped: HTTP {r.status_code} {r.text[:100]}")
                    return "skipped"
            if attempt < 5:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 4.0)
        st.skipped += 1
        print(f"  [{team}] skipped a request after 5 failed tries")
        return "skipped"

    def progress(self, team: str, every: int = 10) -> None:
        st = self.stats[team]
        if st.ok and st.ok % every == 0:
            print(f"  [{team}] {st.ok} ok | ${st.cost:.6f} at list price")

    # ---- the three teams ----
    async def support_bot(self, n: int, seed: int) -> None:
        rng, fk = random.Random(f"{seed}-support"), Faker()
        fk.seed_instance(seed + 1)
        weights = [1 / (i + 1) ** 1.5 for i in range(len(FAQS))]   # a few questions dominate
        for _ in range(n):
            if rng.random() < 0.40:
                q = cosmetic_variant(rng.choices(FAQS, weights)[0], rng)
                msgs = [{"role": "system", "content": "You are a helpful customer support assistant."},
                        {"role": "user", "content": q}]
                out = await self.send("support-bot", "faq-answer", msgs, 250)
            else:
                msgs = [{"role": "system", "content": "You summarize support tickets."},
                        {"role": "user", "content": f"Summarize this ticket in two sentences. Customer {fk.name()} "
                                                    f"(order #{fk.random_int(10000, 99999)}) writes: {fk.paragraph(nb_sentences=3)}"}]
                out = await self.send("support-bot", "ticket-summary", msgs, 250)
            if out == "rejected":
                print("  [support-bot] hit its daily cap, stopping")
                return
            self.progress("support-bot")
            await self.think(rng)

    async def email_drafter(self, n: int, seed: int) -> None:
        rng, fk = random.Random(f"{seed}-email"), Faker()
        fk.seed_instance(seed + 2)
        for _ in range(n):
            msgs = [{"role": "user", "content": f"Write a short, {rng.choice(['friendly', 'formal', 'upbeat'])} email to "
                                                f"{fk.first_name()} about {rng.choice(TOPICS)}. Under 80 words."}]
            out = await self.send("email-drafter", "draft-email", msgs, 200)
            if out == "rejected":
                print("  [email-drafter] hit its daily cap, stopping")
                return
            self.progress("email-drafter")
            await self.think(rng)

    async def rogue_script(self, max_requests: int, seed: int) -> None:
        """A buggy loop: the same request, over and over, until the gateway stops it."""
        rng = random.Random(f"{seed}-rogue")
        msgs = [{"role": "user", "content": ROGUE_PROMPT}]
        for _ in range(max_requests):
            out = await self.send("rogue-script", "report-summary", msgs, 300)
            if out == "rejected":
                st = self.stats["rogue-script"]
                print(f"  [rogue-script] CAP HIT after {st.ok} requests (${st.cost:.6f}). Still hammering...")
                for _ in range(15):
                    await self.send("rogue-script", "report-summary", msgs, 300)
                    await self.think(rng, 0.2)
                return
            self.progress("rogue-script")
            await self.think(rng, 0.2)          # a tight loop, much faster than the other teams
        print(f"  [rogue-script] cap NOT reached in {max_requests} requests (check its cap in the teams table)")


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--requests", type=int, default=50, help="support-bot + email-drafter volume (default 50)")
    ap.add_argument("--base", default=os.getenv("GATEWAY_BASE", "http://localhost:8000"))
    ap.add_argument("--real", action="store_true", help="allow a gateway in real mode (uses free-tier quota)")
    ap.add_argument("--force", action="store_true", help="allow more than 50 requests in real mode")
    ap.add_argument("--no-rogue", action="store_true", help="skip the rogue-script loop")
    ap.add_argument("--rpm", type=float, default=6, help="real mode: max requests/min per model (default 6)")
    ap.add_argument("--fast", action="store_true", help="no delay between requests")
    ap.add_argument("--seed", type=int, default=None,
                    help="default: a new seed every run, so each daily run sends different prompts")
    args = ap.parse_args()
    if args.seed is None:
        args.seed = int(time.time())          # a fixed seed would replay identical prompts every day
    base = args.base.rstrip("/")

    print(f"Contacting {base} (a sleeping free-tier service can take about a minute to wake)...")
    try:
        async with httpx.AsyncClient(timeout=150) as c:     # a sleeping free-tier service needs time to wake
            health = (await c.get(f"{base}/health")).json()
    except Exception as e:
        sys.exit(f"Cannot reach the gateway at {base} ({e!r}). Start it: uvicorn gateway.main:app")
    real = not health["mock_llm"]
    if real and not args.real:
        sys.exit("Gateway is in REAL mode; this would use free-tier quota. Re-run with --real (or set MOCK_LLM=true).")
    if real and args.requests > 50 and not args.force:
        sys.exit("Real mode: Groq allows ~100 requests/day per model. Use --requests 50 or lower, or add --force.")

    sim = Sim(base, load_keys(), real, args.rpm, 0.0 if args.fast else (0.1 if not real else 0.0))
    n_support = round(args.requests * 0.6)
    n_email = args.requests - n_support
    rogue_max = 45 if real else 120
    print(f"Gateway {base} | mode: {'REAL' if real else 'mock'} | support-bot {n_support}, "
          f"email-drafter {n_email}, rogue-script {'off' if args.no_rogue else 'until cap'}")
    t0 = time.monotonic()
    jobs = [sim.support_bot(n_support, args.seed), sim.email_drafter(n_email, args.seed)]
    if not args.no_rogue:
        jobs.append(sim.rogue_script(rogue_max, args.seed))
    auth_error = None
    try:
        async with asyncio.TaskGroup() as tg:      # one failure cancels the other teams cleanly
            for job in jobs:
                tg.create_task(job)
    except* AuthError as eg:
        auth_error = str(eg.exceptions[0])
    finally:
        await sim.client.aclose()
    if auth_error:
        sys.exit(auth_error)

    print(f"\nDone in {time.monotonic() - t0:.0f}s. Costs are at list price (real spend is $0).")
    print(f"{'team':<15}{'ok':>6}{'rejected':>10}{'skipped':>9}{'degraded':>10}{'cost':>12}")
    total = 0.0
    for team in TEAM_KEY_VAR:
        s = sim.stats[team]
        total += s.cost
        print(f"{team:<15}{s.ok:>6}{s.rejected:>10}{s.skipped:>9}{s.degraded:>10}{'$' + format(s.cost, '.6f'):>12}")
    print(f"{'TOTAL':<15}{'':>35}{'$' + format(total, '.6f'):>12}")


if __name__ == "__main__":
    asyncio.run(main())