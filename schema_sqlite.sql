-- SQLite schema for LOCAL DEV. Same columns as schema.sql (Postgres/Supabase).
-- The gateway sets id and created_at in Python so both databases behave the same.

CREATE TABLE IF NOT EXISTS requests (
  id                TEXT PRIMARY KEY,
  created_at        TEXT DEFAULT (strftime('%Y-%m-%d %H:%M:%f','now')),
  team              TEXT,
  feature           TEXT,
  model             TEXT,
  prompt_tokens     INTEGER,
  completion_tokens INTEGER,
  latency_ms        INTEGER,
  cost_usd          NUMERIC,
  prompt_hash       TEXT,
  prompt_preview    TEXT,
  rejected          INTEGER DEFAULT 0,
  degraded          INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS teams (
  key_hash        TEXT PRIMARY KEY,  -- SHA-256 of the team key
  team           TEXT,
  daily_cap_usd  NUMERIC,
  default_model  TEXT
);

CREATE INDEX IF NOT EXISTS idx_requests_team_created ON requests (team, created_at);
CREATE INDEX IF NOT EXISTS idx_requests_prompt_hash  ON requests (prompt_hash);
