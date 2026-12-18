-- schema.sql  (PostgreSQL / Supabase)
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS requests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at timestamptz DEFAULT now(),
  team text NOT NULL,
  feature text,
  model text,
  prompt_tokens int,
  completion_tokens int,
  latency_ms int,
  cost_usd numeric(10,6),
  prompt_hash text,
  rejected boolean DEFAULT false,
  degraded boolean DEFAULT false
);

CREATE TABLE IF NOT EXISTS teams (
  api_key text PRIMARY KEY,
  team text NOT NULL,
  daily_cap_usd numeric(8,4) NOT NULL,
  default_model text
);

CREATE INDEX IF NOT EXISTS idx_requests_team_time ON requests (team, created_at);
CREATE INDEX IF NOT EXISTS idx_requests_hash ON requests (prompt_hash);