-- Run ONCE in the Supabase SQL editor (replace the password first, and do not commit the real one).
--
-- 1) Lock both tables against Supabase's public REST API. The "anon" key is public by design; with
--    RLS on and no policy for anon, it can read and write nothing. The gateway connects as the
--    table owner (postgres), which bypasses RLS, so it keeps working.
alter table public.requests enable row level security;
alter table public.teams    enable row level security;

-- 2) A READ-ONLY login for the dashboard. It can read requests, and only the non-secret columns of
--    teams (never key_hash).
create role dashboard_ro with login password 'CHOOSE_A_LONG_RANDOM_PASSWORD';
grant usage on schema public to dashboard_ro;
grant select on public.requests to dashboard_ro;
grant select (team, daily_cap_usd, default_model) on public.teams to dashboard_ro;
create policy dashboard_read on public.requests for select to dashboard_ro using (true);
create policy dashboard_read on public.teams    for select to dashboard_ro using (true);

-- Dashboard connection string (Session pooler host, username = dashboard_ro.<your-project-ref>):
--   postgresql://dashboard_ro.<project-ref>:<password>@aws-0-eu-central-1.pooler.supabase.com:5432/postgres
