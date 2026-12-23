-- AI apps reading books over MCP, after the user signs in to Waterflow (OAuth 2.1). Off until the admin turns it on
-- for the server and an owner for a book. The database keeps only the SHA-256 of codes and tokens, and the API's login
-- can't read even those: each is checked by a function that has to be given it.
alter table instance_settings add column if not exists mcp_on boolean not null default false;
alter table books add column if not exists mcp_allowed_at timestamptz;
alter table books add column if not exists mcp_allowed_by uuid references users(id);

-- An app that registered itself. Anyone can register one, so it grants nothing until a signed-in user approves it.
create table if not exists mcp_clients (
  id             uuid primary key default gen_random_uuid(),
  name           text not null check (length(name) between 1 and 100),
  redirect_uris  text[] not null check (cardinality(redirect_uris) between 1 and 5
                   and array_position(redirect_uris, null) is null and length(array_to_string(redirect_uris, '')) <= 2500),
  created_at     timestamptz not null default now()
);

create table if not exists mcp_connections (
  id                       uuid primary key default gen_random_uuid(),
  user_id                  uuid not null references users(id) on delete cascade,
  client_id                uuid not null references mcp_clients(id) on delete cascade,
  client_name              text not null,
  redirect_uri             text not null,
  resource                 text not null,       -- the server address the tokens are for
  created_at               timestamptz not null default now(),
  activated_at             timestamptz,         -- the code was exchanged for tokens
  last_used_at             timestamptz not null default now(),
  code_sha256              bytea not null unique check (length(code_sha256) = 32),
  code_challenge           text not null,
  code_expires_at          timestamptz not null,
  access_sha256            bytea unique check (length(access_sha256) = 32),
  access_expires_at        timestamptz,
  refresh_sha256           bytea unique check (length(refresh_sha256) = 32),
  unique (id, user_id)
);
create index if not exists mcp_connections_user_idx on mcp_connections (user_id);
create index if not exists mcp_connections_client_idx on mcp_connections (client_id);

-- Every refresh token already used, to know one that comes back.
create table if not exists mcp_used_refresh (
  refresh_sha256  bytea primary key,
  connection_id   uuid not null references mcp_connections(id) on delete cascade,
  used_at         timestamptz not null default now()
);
create index if not exists mcp_used_refresh_connection_idx on mcp_used_refresh (connection_id);

-- Losing the membership ends the grant.
create table if not exists mcp_connection_books (
  connection_id  uuid not null,
  user_id        uuid not null,
  book_id        uuid not null,
  primary key (connection_id, book_id),
  foreign key (connection_id, user_id) references mcp_connections (id, user_id) on delete cascade,
  foreign key (book_id, user_id) references book_members (book_id, user_id) on delete cascade
);
create index if not exists mcp_connection_books_member_idx on mcp_connection_books (book_id, user_id);

alter table mcp_clients enable row level security;            -- no policies: functions only
alter table mcp_connections enable row level security;
alter table mcp_connection_books enable row level security;
alter table mcp_used_refresh enable row level security;        -- no policies: functions only
drop policy if exists own on mcp_connections;
create policy own on mcp_connections for all
  using (user_id = current_app_user()) with check (user_id = current_app_user());
drop policy if exists own on mcp_connection_books;
create policy own on mcp_connection_books for all
  using (user_id = current_app_user()) with check (user_id = current_app_user());
grant select (id, user_id, client_name, redirect_uri, created_at, activated_at, last_used_at), delete
  on mcp_connections to app_user;
grant select, delete on mcp_connection_books to app_user;

create or replace function mcp_on() returns boolean
language sql stable security definer set search_path = pg_catalog, public, pg_temp as $$
  select mcp_on from instance_settings
$$;

create or replace function admin_set_mcp(p_on boolean) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  update instance_settings set mcp_on = p_on;
end $$;

create or replace function set_book_mcp(p_book uuid, p_on boolean, p_confirmed boolean) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  if not is_book_owner(p_book) then
    raise exception 'owner_required: only an owner lets AI apps read the book';
  end if;
  if p_on is not true then
    update books set mcp_allowed_at = null, mcp_allowed_by = null where id = p_book and mcp_allowed_at is not null;
    delete from mcp_connection_books where book_id = p_book;
    return;
  end if;
  if p_confirmed is not true then
    raise exception 'mcp_confirm_required: confirm the warning first';
  end if;
  update books set mcp_allowed_at = now(), mcp_allowed_by = current_app_user()
   where id = p_book and mcp_allowed_at is null;
end $$;

create or replace function mcp_register_client(p_name text, p_redirect_uris text[]) returns uuid
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare made uuid;
begin
  if not mcp_on() then
    raise exception 'mcp_off: AI apps are turned off on this server';
  end if;
  -- Registering needs no account: the unused ones are bounded.
  if (select count(*) from mcp_clients c
       where not exists (select 1 from mcp_connections n where n.client_id = c.id)) >= 500 then
    delete from mcp_clients where id in (
      select c.id from mcp_clients c
       where c.created_at < now() - interval '1 hour'
         and not exists (select 1 from mcp_connections n where n.client_id = c.id)
       order by c.created_at limit 50);
    if not found then
      raise exception 'rate_limited: too many apps are waiting to connect';
    end if;
  end if;
  insert into mcp_clients (name, redirect_uris) values (p_name, p_redirect_uris) returning id into made;
  return made;
end $$;

create or replace function mcp_client(p_id uuid) returns table (name text, redirect_uris text[])
language sql stable security definer set search_path = pg_catalog, public, pg_temp as $$
  select c.name, c.redirect_uris from mcp_clients c where c.id = p_id
$$;

create or replace function mcp_user_active(p_user uuid) returns boolean
language sql stable security definer set search_path = pg_catalog, public, pg_temp as $$
  select exists (select 1 from users where id = p_user and disabled_at is null
                    and deletion_requested_at is null and deleted_at is null)
$$;

-- The signed-in user approves an app for some books: a connection that its code turns into tokens.
create or replace function mcp_approve(p_client uuid, p_redirect_uri text, p_resource text, p_code_sha256 bytea,
                                       p_code_challenge text, p_books uuid[], p_session_sha256 bytea) returns uuid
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
  for b in select distinct unnest(p_books) loop
    perform 1 from books k join book_members m on m.book_id = k.id
      where k.id = b and m.user_id = u and m.accepted_at is not null and k.mcp_allowed_at is not null
        for share of k;
    if not found then
      raise exception 'mcp_books_invalid: a chosen book can''t be read by AI apps';
    end if;
    insert into mcp_connection_books (connection_id, user_id, book_id) values (made, u, b);
  end loop;
  return made;
end $$;

-- False, never an error, for anything wrong: an error would roll back the removal of a connection whose code is used
-- again.
create or replace function mcp_exchange_code(p_code_sha256 bytea, p_client uuid, p_redirect_uri text,
                                             p_code_challenge text, p_resource text, p_access_sha256 bytea,
                                             p_refresh_sha256 bytea) returns boolean
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare n mcp_connections;
begin
  select * into n from mcp_connections where code_sha256 = p_code_sha256 for update;
  if not found or n.client_id is distinct from p_client then
    return false;
  end if;
  if n.activated_at is not null then
    delete from mcp_connections where id = n.id;
    return false;
  end if;
  if not mcp_on() or not mcp_user_active(n.user_id) or n.code_expires_at <= now()
     or n.redirect_uri is distinct from p_redirect_uri or n.code_challenge is distinct from p_code_challenge
     or (p_resource is not null and n.resource <> p_resource) then
    return false;
  end if;
  update mcp_connections set activated_at = now(), last_used_at = now(), access_sha256 = p_access_sha256,
         access_expires_at = now() + interval '1 hour', refresh_sha256 = p_refresh_sha256
   where id = n.id;
  -- Connecting the same app again replaces its earlier connection.
  delete from mcp_connections where user_id = n.user_id and client_id = n.client_id and id <> n.id
     and activated_at is not null;
  return true;
end $$;

-- A refresh token works once. One that comes back was taken by someone, so the connection ends; within a minute of
-- its use it's more likely the app asking twice, and is only refused.
create or replace function mcp_refresh(p_client uuid, p_refresh_sha256 bytea, p_resource text, p_access_sha256 bytea,
                                       p_new_refresh_sha256 bytea) returns boolean
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare n mcp_connections;
begin
  select * into n from mcp_connections where refresh_sha256 = p_refresh_sha256 and client_id = p_client for update;
  if not found then
    delete from mcp_connections c using mcp_used_refresh r
     where r.refresh_sha256 = p_refresh_sha256 and r.connection_id = c.id and c.client_id = p_client
       and r.used_at < now() - interval '1 minute';
    return false;
  end if;
  if n.last_used_at < now() - interval '90 days' or not mcp_user_active(n.user_id) then
    delete from mcp_connections where id = n.id;
    return false;
  end if;
  if not mcp_on() or (p_resource is not null and n.resource <> p_resource) then
    return false;
  end if;
  insert into mcp_used_refresh (refresh_sha256, connection_id) values (n.refresh_sha256, n.id);
  update mcp_connections set access_sha256 = p_access_sha256, access_expires_at = now() + interval '1 hour',
         refresh_sha256 = p_new_refresh_sha256, last_used_at = now()
   where id = n.id;
  return true;
end $$;

-- Every MCP request: whose access token this is.
create or replace function mcp_session(p_access_sha256 bytea, p_resource text)
returns table (user_id uuid, connection_id uuid)
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare n mcp_connections;
begin
  select * into n from mcp_connections c where c.access_sha256 = p_access_sha256;
  if not found or not mcp_on() or n.resource is distinct from p_resource or n.access_expires_at <= now()
     or not mcp_user_active(n.user_id) then
    return;
  end if;
  if n.last_used_at < now() - interval '1 minute' then
    update mcp_connections c set last_used_at = now() where c.id = n.id;
  end if;
  return query select n.user_id, n.id;
end $$;

-- Like sessions, connections end with a disabled or closed account or a new password, and don't come back.
create or replace function drop_mcp_connections() returns trigger
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare u uuid := (to_jsonb(new) ->> case tg_table_name when 'users' then 'id' else 'user_id' end)::uuid;
begin
  perform 1 from users where id = u for no key update;       -- waits for an approval under way
  delete from mcp_connections where user_id = u;
  return null;
end $$;
drop trigger if exists users_drop_mcp_connections on users;
create trigger users_drop_mcp_connections after update of disabled_at, deletion_requested_at on users for each row
  when ((old.disabled_at is null and new.disabled_at is not null)
        or (old.deletion_requested_at is null and new.deletion_requested_at is not null))
  execute function drop_mcp_connections();
drop trigger if exists password_resets_drop_mcp_connections on password_resets;
create trigger password_resets_drop_mcp_connections after update of used_at on password_resets for each row
  when (old.used_at is null and new.used_at is not null)
  execute function drop_mcp_connections();
drop trigger if exists local_credentials_drop_mcp_connections on local_credentials;
create trigger local_credentials_drop_mcp_connections after update of password_hash on local_credentials for each row
  when (old.password_hash is distinct from new.password_hash)
  execute function drop_mcp_connections();

-- Daily, from the purge job: approvals never finished, connections unused for 90 days, apps nothing uses.
create or replace function purge_mcp() returns int
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare n int;
begin
  delete from mcp_connections where (activated_at is null and code_expires_at < now())
                                 or last_used_at < now() - interval '90 days';
  get diagnostics n = row_count;
  delete from mcp_clients c where c.created_at < now() - interval '7 days'
     and not exists (select 1 from mcp_connections x where x.client_id = c.id);
  return n;
end $$;

revoke execute on function mcp_on(), admin_set_mcp(boolean), set_book_mcp(uuid, boolean, boolean),
  mcp_register_client(text, text[]), mcp_client(uuid), mcp_user_active(uuid),
  mcp_approve(uuid, text, text, bytea, text, uuid[], bytea),
  mcp_exchange_code(bytea, uuid, text, text, text, bytea, bytea), mcp_refresh(uuid, bytea, text, bytea, bytea),
  mcp_session(bytea, text), drop_mcp_connections(), purge_mcp() from public;
grant execute on function mcp_on(), admin_set_mcp(boolean), set_book_mcp(uuid, boolean, boolean),
  mcp_register_client(text, text[]), mcp_client(uuid), mcp_approve(uuid, text, text, bytea, text, uuid[], bytea),
  mcp_exchange_code(bytea, uuid, text, text, text, bytea, bytea), mcp_refresh(uuid, bytea, text, bytea, bytea),
  mcp_session(bytea, text) to app_user;
grant execute on function purge_mcp() to account_purger;
