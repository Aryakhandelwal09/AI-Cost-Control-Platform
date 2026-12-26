# CostGate

*AI cost control platform (MVP)*

A gateway that every AI request passes through: it authenticates, enforces per-team daily spending
caps, forwards to Groq, then Gemini, then a mock fallback, and logs cost. Two agents and a dashboard
find wasted spend and recommend savings in dollars, with evidence.

Costs are computed at **list price** (`gateway/pricing.py`). The project runs on free tiers, so real
spend is $0 and every dollar figure means "cost at list price".

- API: `POST /v1/chat/completions` (OpenAI-compatible), docs at `/docs`
- Dashboard: Streamlit app (`gateway/dashboard.py`), deployed separately and read-only

## Local setup (zero credits)
```bash
python -m venv .venv && .venv\Scripts\activate        # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env.local                            # MOCK_LLM=true + SQLite by default
python scripts/make_seed.py                           # 3 teams + random API keys (gitignored)
python scripts/init_local_db.py
uvicorn gateway.main:app --reload
streamlit run gateway/dashboard.py                    # in a second terminal
python simulator/simulate.py --requests 100           # generate traffic
```

## Secrets
Keys live only in `.env.local`, `.team_keys.env` and Space secrets. Never commit them.

## Deployment (all free tier)
Gateway: Render free web service (Docker). Dashboard: Streamlit Community Cloud (main file
`gateway/dashboard.py`, read-only database login). Database: Supabase.

## Known gaps
- Spillover file is ephemeral on free hosting; the gateway retries spilled rows every 60 s, but rows are lost
  if the service restarts while the database is still down. Acceptable at demo scale.
- Auth is an API-key lookup only. The dashboard has no login. No output-quality verification of cheaper-model suggestions.
- Exact/normalized-hash dedup only. Agents run on demand, not on a schedule.

## Automation (nothing to run by hand)
- Spilled log rows: the gateway retries them every 60 s.
- Dashboard: live view refreshes every 5 s; both agents re-run themselves every 10 minutes.
- Traffic: `.github/workflows/simulate.yml` runs the simulator daily (add the three team keys as GitHub secrets).
- Warm-up: `.github/workflows/keepalive.yml` pings `/health` every 10 minutes.

## Try it live (for reviewers)
Open the dashboard and use **Try it yourself**: it sends your prompt through the real gateway as the shared
`demo-visitor` team (small daily budget, 5 requests per visit). Watch the charts and the caps panel update; once
the shared budget is used the gateway rejects requests, which is the spending cap in action. Visitor prompts
are excluded from the recommendation lists and the headline.
