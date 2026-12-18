# AI Cost Control Platform

**A control center for company AI spending: one gateway that controls, records, survives failures, and optimizes every AI request — built entirely on free tier.**

![Status](https://img.shields.io/badge/status-in%20progress-amber)
![Budget](https://img.shields.io/badge/budget-%240-2b6cb0)
![Stack](https://img.shields.io/badge/stack-FastAPI%20%C2%B7%20Supabase%20%C2%B7%20HF%20Spaces-1a2e4a)

## What it is

Every AI request in a company passes through this platform on its way to an LLM provider. The gateway decides whether the request is allowed (API key + per-team spending cap), forwards it to the right provider, falls back gracefully when providers fail, and records what happened — team, feature, model, tokens, latency, cost.

Two analysis agents then read those records and produce savings recommendations ranked in dollars, each with evidence:

- **Agent 1 (cache detector)** — finds repeated, cacheable questions (same prompt asked N times) and projects monthly savings.
- **Agent 2 (model detector)** — finds simple jobs running on expensive models and projects what a cheaper model would save.

A Streamlit dashboard visualizes spending by team/model, cap status, and the recommendations.

## Why it exists

| Problem | Without the platform | With the platform |
|---|---|---|
| Invisible spending | Cost shows up on the monthly invoice | Every request logged with team, feature, cost — visible live |
| Runaway usage | A buggy loop burns budget overnight | Per-team daily caps enforced at the gateway |
| Provider outages / quota limits | App crashes | Provider chain (Groq → Gemini → Mock) always answers |
| Wasted money | Expensive models do simple jobs; identical questions repeat | Both agents find the waste and rank it in $/month |
| Unproven savings | "Switch models, save money" is a guess | Every recommendation ships with the actual requests as evidence |

## Architecture

```
Simulator (local) ──▶ Gateway (FastAPI, HF Spaces) ──▶ Supabase (Postgres)
                          │  auth → cap → provider chain → log
                          ▼
                   Streamlit dashboard + 2 analysis agents
```

## Tech stack

| Layer | Choice |
|---|---|
| Gateway + dashboard | FastAPI (Python 3.11+), Streamlit mounted at `/dashboard` |
| Database | SQLite (local dev) ⇄ Supabase Postgres (prod), switched by `DATABASE_URL` |
| ORM | SQLAlchemy 2.0 async |
| LLM providers | Groq → Gemini → Mock fallback chain (env-driven) |
| Token counting | tiktoken (local, works offline) |
| Hosting | Hugging Face Spaces (Docker, free CPU) |
| Simulator | httpx async + Faker (local only) |

## Key design decisions

- **Offline-first development.** `MOCK_LLM=true` locally means zero LLM credits are burned during the build. Dev and prod differ only in env vars — same code.
- **Graceful degradation everywhere.** Provider calls retry then fall back (Groq → Gemini → canned mock); DB writes spill to a local file and backfill on recovery; the dashboard serves a cached snapshot with a stale-data badge if the DB is unreachable.
- **Honest agents.** Agent 2's cheaper-model suggestion is a *cost* claim, not a quality claim — the dashboard says so explicitly. Quality-verified switching is deliberate future work.
- **Boring technology, on purpose.** No queues, no CI, no auth framework, no migrations tooling. Every dependency is free-tier-native and justifiable in one sentence.

## Current status

**In progress — Day 2 of ~14.** Database layer complete; gateway under construction.

- [x] Project skeleton, pricing table, config
- [x] Database schema (local SQLite + Supabase) and 3 simulated teams seeded
- [ ] Gateway core endpoint (`POST /v1/chat/completions`)
- [ ] Request logging + spillover/backfill
- [ ] Auth (API key → team) + per-team spending caps
- [ ] Provider fallback chain + mock mode
- [ ] Traffic simulator (3 teams)
- [ ] Agent 1 — cache/duplicate detector
- [ ] Agent 2 — overkill-model detector
- [ ] Dashboard — spend, caps, recommendations
- [ ] Deploy to Hugging Face Spaces + end-to-end verification

## Simulated teams

Real traffic isn't available, so a local simulator generates it:

| Team | Behavior | Cap/day |
|---|---|---|
| `support-bot` | High volume; ~40% near-duplicate FAQ questions | $0.50 |
| `email-drafter` | Moderate volume; expensive model for simple drafts | $0.30 |
| `rogue-script` | A deliberate buggy loop — stopped by the cap, not the invoice | $0.05 |

## Getting started (so far)

```bash
# local database
python -c "import sqlite3; sqlite3.connect('dev.db').executescript(open('schema_sqlite.sql').read())"
```

Gateway setup instructions land here as the build progresses.

## Future work (deliberately out of scope)

- Multi-provider *failover routing* with output-compatibility checks (the chain here is degradation, not optimization)
- Shadow testing / quality-verified model switching
- Budget approval workflows
- Semantic (embedding-based) duplicate detection
- Scheduled agent runs and dashboard authentication

## License

MIT (educational/demo project)
