-- A member's calendar link to a book. The link's token is a key that works without a session, so only its SHA-256 is
-- kept, the API's login can't read even that, and a feed is found only through calendar_feed_reader().
create table if not exists calendar_feeds (
  id            uuid primary key default gen_random_uuid(),
  book_id       uuid not null,
  user_id       uuid not null,
  token_sha256  bytea not null unique check (length(token_sha256) = 32),
  show_amounts  boolean not null default false,
  created_at    timestamptz not null default now(),
  last_read_at  timestamptz,
  unique (book_id, user_id),
  foreign key (book_id, user_id) references book_members (book_id, user_id) on delete cascade
);

alter table calendar_feeds enable row level security;
drop policy if exists own_feed on calendar_feeds;
create policy own_feed on calendar_feeds for all
  using (user_id = current_app_user() and can_read_book(book_id))
  with check (user_id = current_app_user() and can_read_book(book_id));
grant select (id, book_id, user_id, show_amounts, created_at, last_read_at) on calendar_feeds to app_user;
grant insert (book_id, user_id, token_sha256, show_amounts) on calendar_feeds to app_user;
grant update (show_amounts) on calendar_feeds to app_user;
grant delete on calendar_feeds to app_user;

create or replace function calendar_feed_reader(p_token_sha256 bytea)
returns table (book_id uuid, user_id uuid, show_amounts boolean)
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare f calendar_feeds;
begin
  select c.* into f from calendar_feeds c where c.token_sha256 = p_token_sha256;
  if not found then
    return;
  end if;
  -- A link made while its account was being disabled or closed escaped the trigger below: it ends here.
  if not exists (select 1 from book_members m join users u on u.id = m.user_id
                  where m.book_id = f.book_id and m.user_id = f.user_id and m.accepted_at is not null
                    and u.disabled_at is null and u.deletion_requested_at is null and u.deleted_at is null) then
    delete from calendar_feeds where id = f.id;
    return;
  end if;
  if f.last_read_at is null or f.last_read_at < now() - interval '1 hour' then
    update calendar_feeds set last_read_at = now() where id = f.id;
  end if;
  return query select f.book_id, f.user_id, f.show_amounts;
end $$;
revoke execute on function calendar_feed_reader(bytea) from public;
grant execute on function calendar_feed_reader(bytea) to app_user;

-- Like sessions, a link ends with a disabled or closed account, and doesn't come back when it's enabled or reopened.
create or replace function drop_calendar_feeds() returns trigger
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  delete from calendar_feeds where user_id = new.id;
  return null;
end $$;
revoke execute on function drop_calendar_feeds() from public;
drop trigger if exists users_drop_calendar_feeds on users;
create trigger users_drop_calendar_feeds after update of disabled_at, deletion_requested_at on users for each row
  when ((old.disabled_at is null and new.disabled_at is not null)
        or (old.deletion_requested_at is null and new.deletion_requested_at is not null))
  execute function drop_calendar_feeds();

insert into usage_features (name, from_client) values ('calendar_feed', false) on conflict (name) do nothing;
