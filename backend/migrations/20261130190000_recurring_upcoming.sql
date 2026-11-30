-- Upcoming lists an item's days after the last one added, so a day the job added and that was deleted since isn't
-- due again: members read that day, as they read the item.
drop policy if exists members_read on recurring_added;
create policy members_read on recurring_added for select
  using (exists (select 1 from recurring r where r.id = recurring_added.recurring_id));
grant select on recurring_added to app_user;

-- A reminder resumed starts from today too: the days it was paused aren't listed as overdue.
create or replace function recurring_from_today() returns trigger
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare
  yesterday date := (select (now() at time zone timezone)::date - 1 from books where id = new.book_id);
begin
  if (old.paused_at is not null and new.paused_at is null)
     or (old.mode = 'remind' and new.mode = 'auto' and new.paused_at is null) then
    insert into recurring_added (recurring_id, through) values (new.id, yesterday)
    on conflict (recurring_id) do update set through = greatest(recurring_added.through, excluded.through);
  end if;
  return null;
end $$;
