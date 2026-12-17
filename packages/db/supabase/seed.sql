-- Local development seed (runs after migrations on `supabase db reset`).
-- Users are created through the app's /signup page so the signup trigger runs.
-- To make yourself an admin after signing up:
--   update public.profiles set platform_role = 'admin' where email = 'you@example.com';
select 1;
