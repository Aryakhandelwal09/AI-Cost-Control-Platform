-- STEP 2: run ONLY after the new code is live and a request with a team key has succeeded.
-- This permanently removes the plain-text keys from the database.
begin;
alter table public.teams drop column api_key;
alter table public.teams add primary key (key_hash);
commit;
