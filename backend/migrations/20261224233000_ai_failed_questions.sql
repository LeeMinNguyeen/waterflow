-- A question the provider fails before answering is given back, up to 10 times a day (UTC).
alter table ai_usage add column if not exists failed_on date;
alter table ai_usage add column if not exists failed int not null default 0;

create or replace function ai_refund_question() returns void
language sql security definer set search_path = pg_catalog, public, pg_temp as $$
  update ai_usage set questions = questions - 1,
         failed = case when failed_on = (now() at time zone 'UTC')::date then failed + 1 else 1 end,
         failed_on = (now() at time zone 'UTC')::date
   where user_id = current_app_user() and month = date_trunc('month', now() at time zone 'UTC')::date
     and questions > 0 and (failed_on is distinct from (now() at time zone 'UTC')::date or failed < 10)
$$;
revoke execute on function ai_refund_question() from public;
grant execute on function ai_refund_question() to app_user;
