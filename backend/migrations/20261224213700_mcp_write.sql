-- AI apps preparing changes. An app only drafts: its user saves each one in Waterflow. Off until an owner allows it for a
-- book and the user allows it for that app and book.
alter table books add column if not exists mcp_write_allowed_at timestamptz;
alter table books add column if not exists mcp_write_allowed_by uuid references users(id);
alter table mcp_connection_books add column if not exists can_write boolean not null default false;

-- One change waiting for its user. It goes with the app's grant of the book, however that ends.
create table if not exists mcp_drafts (
  id             uuid primary key default gen_random_uuid(),
  user_id        uuid not null,
  connection_id  uuid not null,
  book_id        uuid not null,
  steps          jsonb not null check (jsonb_typeof(steps) = 'array' and jsonb_array_length(steps) <= 5
                   and length(steps::text) <= 20000),
  created_at     timestamptz not null default now(),
  saved_at       timestamptz,
  foreign key (connection_id, book_id) references mcp_connection_books (connection_id, book_id) on delete cascade
);
create index if not exists mcp_drafts_grant_idx on mcp_drafts (connection_id, book_id);
create index if not exists mcp_drafts_user_idx on mcp_drafts (user_id);

alter table mcp_drafts enable row level security;
drop policy if exists own_read on mcp_drafts;
create policy own_read on mcp_drafts for select using (user_id = current_app_user());
drop policy if exists own_delete on mcp_drafts;
create policy own_delete on mcp_drafts for delete using (user_id = current_app_user());
drop policy if exists own_saved on mcp_drafts;
create policy own_saved on mcp_drafts for update using (user_id = current_app_user() and saved_at is null)
  with check (user_id = current_app_user() and saved_at is not null);
drop policy if exists allowed_insert on mcp_drafts;
create policy allowed_insert on mcp_drafts for insert with check (
  user_id = current_app_user() and mcp_on() and can_write_book(book_id)
  and exists (select 1 from mcp_connection_books g join books b on b.id = g.book_id
               where g.connection_id = mcp_drafts.connection_id and g.book_id = mcp_drafts.book_id
                 and g.user_id = current_app_user() and g.can_write and b.mcp_write_allowed_at is not null));
grant select, delete on mcp_drafts to app_user;
grant insert (connection_id, user_id, book_id, steps) on mcp_drafts to app_user;
grant update (saved_at) on mcp_drafts to app_user;

-- Taking the permission back drops what's still waiting.
create or replace function drop_mcp_drafts() returns trigger
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  delete from mcp_drafts where connection_id = new.connection_id and book_id = new.book_id and saved_at is null;
  return null;
end $$;
drop trigger if exists mcp_connection_books_drop_drafts on mcp_connection_books;
create trigger mcp_connection_books_drop_drafts after update of can_write on mcp_connection_books for each row
  when (old.can_write and not new.can_write) execute function drop_mcp_drafts();

-- Holds the grant, so that a permission being taken back waits and then removes this draft.
create or replace function hold_mcp_grant() returns trigger
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform 1 from mcp_connection_books
   where connection_id = new.connection_id and book_id = new.book_id and user_id = current_app_user() and can_write
     for share;
  if not found then
    raise exception 'this app may not prepare changes in this book' using errcode = 'insufficient_privilege';
  end if;
  return new;
end $$;
drop trigger if exists mcp_drafts_hold_grant on mcp_drafts;
create trigger mcp_drafts_hold_grant before insert on mcp_drafts for each row execute function hold_mcp_grant();

-- A viewer's app changes nothing, and becoming an editor again doesn't give the permission back.
create or replace function stop_viewer_mcp_writes() returns trigger
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  update mcp_connection_books set can_write = false
   where book_id = new.book_id and user_id = new.user_id and can_write;
  return null;
end $$;
drop trigger if exists book_members_stop_mcp_writes on book_members;
create trigger book_members_stop_mcp_writes after update of role on book_members for each row
  when (new.role = 'viewer') execute function stop_viewer_mcp_writes();

-- A book AI apps may not read, they may not change, whatever turned reading off.
create or replace function stop_mcp_writes() returns trigger
language plpgsql set search_path = pg_catalog, public, pg_temp as $$
begin
  new.mcp_write_allowed_at := null;
  new.mcp_write_allowed_by := null;
  return new;
end $$;
drop trigger if exists books_stop_mcp_writes on books;
create trigger books_stop_mcp_writes before update of mcp_allowed_at on books for each row
  when (new.mcp_allowed_at is null) execute function stop_mcp_writes();

create or replace function set_book_mcp_write(p_book uuid, p_on boolean, p_confirmed boolean) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  if not is_book_owner(p_book) then
    raise exception 'owner_required: only an owner lets AI apps change the book';
  end if;
  if p_on is not true then
    update books set mcp_write_allowed_at = null, mcp_write_allowed_by = null
     where id = p_book and mcp_write_allowed_at is not null;
    update mcp_connection_books set can_write = false where book_id = p_book and can_write;
    return;
  end if;
  if p_confirmed is not true then
    raise exception 'mcp_confirm_required: confirm the warning first';
  end if;
  perform 1 from books where id = p_book and mcp_allowed_at is not null for update;
  if not found then
    raise exception 'mcp_books_invalid: let AI apps read the book first';
  end if;
  update books set mcp_write_allowed_at = now(), mcp_write_allowed_by = current_app_user()
   where id = p_book and mcp_write_allowed_at is null;
end $$;

-- Whether the signed-in user may let an app prepare changes in this book. The caller holds the book's row.
create or replace function mcp_may_write(p_book uuid) returns boolean
language sql stable security definer set search_path = pg_catalog, public, pg_temp as $$
  select can_write_book(p_book)
     and exists (select 1 from books where id = p_book and mcp_write_allowed_at is not null)
$$;

drop function if exists mcp_approve(uuid, text, text, bytea, text, uuid[], bytea);
create or replace function mcp_approve(p_client uuid, p_redirect_uri text, p_resource text, p_code_sha256 bytea,
                                       p_code_challenge text, p_books uuid[], p_session_sha256 bytea,
                                       p_write uuid[] default '{}') returns uuid
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare
  u uuid := current_app_user();
  c mcp_clients;
  made uuid;
  b uuid;
begin
  if not mcp_on() then
    raise exception 'mcp_off: AI apps are turned off on this server';
  end if;
  -- Held to the end, so that whatever revokes waits and then sees this connection.
  perform 1 from users where id = u for share;
  -- A password change or reset that ran first has ended the session.
  if u is null or not mcp_user_active(u)
     or not exists (select 1 from sessions where token_sha256 = p_session_sha256 and user_id = u) then
    raise exception 'mcp_request_invalid: sign in first';
  end if;
  select * into c from mcp_clients where id = p_client;
  if not found or (p_redirect_uri = any (c.redirect_uris)) is not true then
    raise exception 'mcp_request_invalid: unknown app or return address';
  end if;
  if coalesce(cardinality(p_books), 0) = 0 then
    raise exception 'mcp_books_invalid: choose at least one book';
  end if;
  insert into mcp_connections (user_id, client_id, client_name, redirect_uri, resource, code_sha256, code_challenge,
                               code_expires_at)
  values (u, c.id, c.name, p_redirect_uri, p_resource, p_code_sha256, p_code_challenge, now() + interval '5 minutes')
  returning id into made;
  if (p_write <@ p_books) is not true then
    raise exception 'mcp_books_invalid: changes only in a chosen book';
  end if;
  -- Books, then memberships: the order a book's deletion takes them. The key lock still lets a removal move a book's
  -- creator. Held so that a member made a viewer meanwhile waits, and then loses what this gives.
  perform 1 from books where id = any (p_books) order by id for key share;
  perform 1 from book_members where user_id = u and book_id = any (p_books) order by book_id for share;
  for b in select distinct unnest(p_books) loop
    perform 1 from books k join book_members m on m.book_id = k.id
      where k.id = b and m.user_id = u and m.accepted_at is not null and k.mcp_allowed_at is not null
        for share of k;
    if not found then
      raise exception 'mcp_books_invalid: a chosen book can''t be read by AI apps';
    end if;
    if b = any (p_write) and not mcp_may_write(b) then
      raise exception 'mcp_books_invalid: a chosen book can''t be changed by AI apps';
    end if;
    insert into mcp_connection_books (connection_id, user_id, book_id, can_write)
      values (made, u, b, b = any (p_write));
  end loop;
  return made;
end $$;

drop function if exists mcp_set_books(uuid, uuid[]);
create or replace function mcp_set_books(p_connection uuid, p_books uuid[], p_write uuid[] default '{}')
returns boolean
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare
  u uuid := current_app_user();
  b uuid;
begin
  if not mcp_on() then
    raise exception 'mcp_off: AI apps are turned off on this server';
  end if;
  -- Locked, so a disconnect or a password change under way waits and then removes what this adds.
  perform 1 from mcp_connections where id = p_connection and user_id = u and activated_at is not null for update;
  if not found then
    return false;
  end if;
  if coalesce(cardinality(p_books), 0) = 0 then
    raise exception 'mcp_books_invalid: choose at least one book';
  end if;
  if (p_write <@ p_books) is not true then
    raise exception 'mcp_books_invalid: changes only in a chosen book';
  end if;
  -- A kept book's row is touched only when its permission changes, after every lock, and removals come last: deleting first would deadlock with a revocation.
  -- Books, then memberships: the order a book's deletion takes them. The key lock still lets a removal move a book's
  -- creator. A removal or a demotion then waits instead of deadlocking.
  perform 1 from books where id = any (p_books) or id in (
    select g.book_id from mcp_connection_books g where g.connection_id = p_connection) order by id for key share;
  perform 1 from book_members m where m.user_id = u and (m.book_id = any (p_books) or m.book_id in (
    select g.book_id from mcp_connection_books g where g.connection_id = p_connection and g.can_write))
   order by m.book_id for share;
  for b in select distinct unnest(p_books) loop
    perform 1 from books k join book_members m on m.book_id = k.id
      where k.id = b and m.user_id = u and m.accepted_at is not null and k.mcp_allowed_at is not null
        for share of k;
    if not found then
      raise exception 'mcp_books_invalid: a chosen book can''t be read by AI apps';
    end if;
    if b = any (p_write) and not mcp_may_write(b) then
      raise exception 'mcp_books_invalid: a chosen book can''t be changed by AI apps';
    end if;
    insert into mcp_connection_books (connection_id, user_id, book_id, can_write)
      values (p_connection, u, b, b = any (p_write))
      on conflict do nothing;
  end loop;
  update mcp_connection_books set can_write = book_id = any (p_write)
   where connection_id = p_connection and book_id = any (p_books) and can_write is distinct from (book_id = any (p_write));
  delete from mcp_connection_books where connection_id = p_connection and book_id <> all (p_books);
  return true;
end $$;

create or replace function purge_mcp() returns int
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare n int;
begin
  delete from mcp_drafts where created_at < now() - interval '7 days';
  delete from mcp_connections where (activated_at is null and code_expires_at < now())
                                 or last_used_at < now() - interval '90 days';
  get diagnostics n = row_count;
  delete from mcp_clients c where c.created_at < now() - interval '7 days'
     and not exists (select 1 from mcp_connections x where x.client_id = c.id);
  return n;
end $$;

revoke execute on function drop_mcp_drafts(), hold_mcp_grant(), stop_viewer_mcp_writes(), stop_mcp_writes(), set_book_mcp_write(uuid, boolean, boolean),
  mcp_may_write(uuid), mcp_approve(uuid, text, text, bytea, text, uuid[], bytea, uuid[]),
  mcp_set_books(uuid, uuid[], uuid[]) from public;
grant execute on function stop_mcp_writes(), set_book_mcp_write(uuid, boolean, boolean),
  mcp_approve(uuid, text, text, bytea, text, uuid[], bytea, uuid[]), mcp_set_books(uuid, uuid[], uuid[]) to app_user;
