-- The daily job that adds recurring items' due transactions (app/jobs/recurring.py, as recurring_login). It runs after
-- the purge and before the backup, so the day's backup has them.
alter table jobs drop constraint if exists jobs_name_check;
alter table jobs add constraint jobs_name_check check (name in ('purge', 'recurring', 'backup', 'rates'));
insert into jobs (name) values ('recurring') on conflict do nothing;

create or replace function job_schedule()
returns table (name text, at_minute int, timezone text, enabled boolean, changed_at timestamptz,
               last_started_at timestamptz, last_result text)
language sql stable security definer set search_path = pg_catalog, public, pg_temp as $$
  select j.name, j.at_minute, j.timezone, j.enabled, j.changed_at, j.last_started_at,
         case when j.last_started_at > coalesce(j.last_finished_at, '-infinity') then 'failed' else j.last_result end
    from jobs j order by array_position(array['purge', 'recurring', 'backup', 'rates'], j.name)
$$;

create or replace function admin_jobs()
returns table (name text, at_minute int, timezone text, enabled boolean, changed_at timestamptz,
               last_started_at timestamptz, last_finished_at timestamptz, last_result text, last_detail text,
               run_requested_at timestamptz)
language plpgsql stable security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  return query
    select j.name, j.at_minute, j.timezone, j.enabled, j.changed_at, j.last_started_at, j.last_finished_at,
           j.last_result, j.last_detail, j.run_requested_at
      from jobs j order by array_position(array['purge', 'recurring', 'backup', 'rates'], j.name);
end $$;
