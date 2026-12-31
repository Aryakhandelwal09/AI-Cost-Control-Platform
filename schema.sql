-- PostgreSQL schema for Supabase. Paste into the Supabase SQL editor and run ONCE.
-- (Local dev uses schema_sqlite.sql: same columns, SQLite-friendly types.)

CREATE TABLE IF NOT EXISTS requests (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at        timestamptz DEFAULT now(),
  team              text,            -- 'support-bot', 'email-drafter', 'rogue-script'
  feature           text,            -- 'faq-answer', 'draft-email', ...
  model             text,            -- 'openai/gpt-oss-20b', ...
  prompt_tokens     int,
  completion_tokens int,
  latency_ms        int,
  cost_usd          numeric(10,6),   -- cost at LIST price (free tier = real $0)
  prompt_hash       text,            -- sha256 of normalized prompt (Agent 1)
  prompt_preview    text,            -- first ~80 chars of the last user message (evidence)
  rejected          boolean DEFAULT false,
  degraded          boolean DEFAULT false
);

CREATE TABLE IF NOT EXISTS teams (
  key_hash        text PRIMARY KEY,  -- SHA-256 of the team key
  team           text,
  daily_cap_usd  numeric(8,4),
  default_model  text
);

-- Indexes for the two hot queries: today's spend per team (caps) and duplicate grouping (Agent 1)
CREATE INDEX IF NOT EXISTS idx_requests_team_created ON requests (team, created_at);
CREATE INDEX IF NOT EXISTS idx_requests_prompt_hash  ON requests (prompt_hash);
