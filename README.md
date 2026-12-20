# AI Cost Control Platform

A control center for a company's AI spending. Every AI request passes through one gateway that
**controls** it (API-key auth and per-team daily spending caps), **records** it (cost, tokens, latency),
**survives** provider and database failures, and **optimizes** it (two analysis agents that find
wasted spend and rank savings in dollars, with evidence). A dashboard shows all of it.

Everything runs on free tiers. Costs are computed at **list price** from a price table in the code,
so every dollar figure means "what this would cost on a paid account". Real spend is $0.

## Live deployment

| Part | Where | Notes |
|---|---|---|
| Gateway (API) | Render free web service (Docker) | `https://ai-cost-control-platform.onrender.com`, API docs at `/docs`, health at `/health` |
| Dashboard | Streamlit Community Cloud | `gateway/dashboard.py`, read-only database login |
| Database | Supabase Postgres | `requests` and `teams` tables |
| Traffic and warm-up | GitHub Actions | daily simulation, 10-minute keep-alive ping |

## How it works

```
Apps / simulator --POST /v1/chat/completions (API key)--> GATEWAY (FastAPI)
   1. AUTH     API key -> team (unknown key: 401, nothing logged)
   2. CAP      team spend today vs daily cap (over: 429, logged with cost 0)
   3. FORWARD  Groq -> Gemini -> mock fallback (15 s timeout, 2 tries per provider)
   4. LOG      row -> Supabase (spillover file if the database is down)
   5. RESPOND  OpenAI-compatible answer, gateway details in X-Gateway-* headers
                      |
                  Supabase Postgres
                      |
        Agent 1 (repeated requests)   Agent 2 (overkill models)   Dashboard
```

Apps only change their base URL and API key. Optional header `X-Feature` labels the feature a request belongs to.

## Teams and caps (simulated)

| Team | Behavior | Daily cap (list price, UTC day) |
|---|---|---|
| support-bot | High volume; about 40% near-duplicate FAQ questions | $0.02 |
| email-drafter | Short, simple drafts on the expensive model | $0.05 |
| rogue-script | A buggy loop repeating one request | $0.002 |

Caps are checked before the provider call, so a rejected request costs nothing. One request may cross
the cap; everything after it is rejected. Spend is tracked in memory and reconciled with the database every 60 s.

## Resilience

| Failure | What happens |
|---|---|
| Provider rate-limited, slow or down | Falls through Groq, then Gemini, then a mock reply flagged `degraded` |
| Database unreachable | 3 insert tries (3 s each), then the row goes to a local spillover file; the gateway retries spilled rows every 60 s |
| Dashboard cannot reach the database | Serves the last cached snapshot with a stale-data badge |
| Duplicate writes | Inserts use `ON CONFLICT (id) DO NOTHING`, so a retried row is never stored twice |

`MOCK_LLM=true` makes no provider calls at all, so the whole pipeline is testable offline with zero quota.

## Analysis agents

- **Agent 1, repeated requests:** groups completed requests by a normalized prompt hash (case, punctuation and spacing ignored). A prompt seen 3+ times is cacheable: the first request pays, the rest could be free. Savings are measured from the real costs of requests 2 to n.
- **Agent 2, overkill models:** finds short, simple jobs (90th-percentile prompt and completion under 500 tokens, at least 5 requests) running on a pricier model, and recomputes the same token counts at the cheapest verified model's price. It only suggests; nothing is switched. This is a cost claim, not a quality claim.
- Every recommendation lists the exact request IDs, times and costs behind it. The dashboard headline leaves out rogue-script (its loop is stopped by the cap) and counts a feature flagged by both agents once, at the larger saving.

## Tech stack

FastAPI, SQLAlchemy 2 (async), asyncpg and aiosqlite, Supabase Postgres, Groq (`openai/gpt-oss-20b`,
`openai/gpt-oss-120b`) with Gemini as backup, Streamlit and Plotly, httpx, Faker, tiktoken, Docker, GitHub Actions.

## Project structure

```
gateway/      main.py (API), auth.py, caps.py, provider.py, logger.py, db.py, pricing.py,
              config.py, tokens.py, errors.py, dashboard.py, dashboard_data.py
agents/       cache_agent.py, model_agent.py
simulator/    simulate.py
scripts/      make_seed.py, init_local_db.py, check_db.py, check_keys.py, migrate_preview.py,
              smoke_test.py, cap_demo.py, supabase_lockdown.sql
backfill.py   moves spilled rows into the database
schema.sql (Supabase)   schema_sqlite.sql (local)   Dockerfile   requirements*.txt
.github/workflows/      simulate.yml, keepalive.yml
```

## Run it locally (zero credits)

```bash
python -m venv .venv && .venv\Scripts\activate      # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env.local                          # MOCK_LLM=true and SQLite by default
python scripts/make_seed.py                         # 3 teams with random API keys (gitignored)
python scripts/init_local_db.py
uvicorn gateway.main:app --reload                   # terminal 1
streamlit run gateway/dashboard.py                  # terminal 2
python simulator/simulate.py --requests 100         # terminal 3
python scripts/smoke_test.py                        # quick health and auth check
```

## Configuration

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | `sqlite+aiosqlite:///./dev.db` locally, the Supabase pooler URL in production |
| `MOCK_LLM` | `true` = no provider calls |
| `PROVIDER_CHAIN` | default `groq,gemini,mock` |
| `GROQ_API_KEY`, `GEMINI_API_KEY` | provider keys |
| `AUTO_BACKFILL_SECONDS` | spillover retry interval, default 60 (0 = off) |

## Deploying

1. **Supabase:** run `schema.sql`, seed the teams (`scripts/make_seed.py`), then `scripts/supabase_lockdown.sql` (turns on row-level security and creates the read-only `dashboard_ro` login).
2. **Render:** new Docker web service from this repo, free instance, health check `/health`, environment variables `DATABASE_URL`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `MOCK_LLM=false`, `PROVIDER_CHAIN=groq,gemini,mock`.
3. **Streamlit Cloud:** main file `gateway/dashboard.py`, Python 3.12, secret `DATABASE_URL` using the `dashboard_ro` login.
4. **GitHub Actions:** add repository secrets `KEY_SUPPORT_BOT`, `KEY_EMAIL_DRAFTER`, `KEY_ROGUE_SCRIPT`. The workflows then run themselves.

## Automation

Nothing needs to be run by hand: the gateway retries spilled rows every 60 s, the dashboard refreshes
every 5 s and re-runs both agents every 10 minutes, a daily workflow generates traffic (about 80 real
requests, paced under the free-tier limits), and a 10-minute workflow keeps the Render service awake.

## Security

Secrets live only in `.env.local`, `.team_keys.env`, Render and Streamlit settings, and GitHub Actions secrets,
all gitignored. Supabase row-level security blocks the public API key; the dashboard connects with a read-only
role that cannot read the teams' API keys. Never commit `.team_keys.env`, `seed.sql` or any `.env` file.

## Known gaps

- Answer quality on a cheaper model is not verified; savings are cost estimates.
- Auth is a plain API-key lookup: no hashing, rotation or per-user identity. The dashboard has no login.
- The spillover file is ephemeral on free hosting; rows are lost if the service restarts while the database is still down.
- Deduplication is exact after normalization; semantically similar prompts are not detected.
- Groq's free tier allows about 100 requests per day per model, which limits real run sizes.
- Free-tier services sleep when idle; the first request after a long gap can take about a minute.
- The Gemini price is a placeholder and Groq prices are as of 2026-12-18. Re-check `gateway/pricing.py` before quoting savings.
- Spend tracking is in memory per gateway instance, so it assumes a single instance.
- Production concurrency beyond the simulator is untested.

## Future work

Multi-provider failover with health checks and cost-aware routing; shadow testing for quality-verified
model switching; budget approval workflows; embedding-based duplicate detection; scheduled agent reports.
