-- STEP 1: run in the Supabase SQL editor BEFORE deploying the new code. The old code keeps working.
alter table public.teams add column if not exists key_hash text;
update public.teams set key_hash = encode(sha256(convert_to(api_key, 'UTF8')), 'hex') where key_hash is null;
select team, length(key_hash) as hash_length from public.teams;  -- every row should show 64
