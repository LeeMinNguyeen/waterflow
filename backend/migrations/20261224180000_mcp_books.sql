-- A user changes which books a connected AI app reads. False when the connection isn't theirs.
create or replace function mcp_set_books(p_connection uuid, p_books uuid[]) returns boolean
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
  -- A kept book's row isn't touched and removals come last: deleting first would deadlock with a revocation.
  for b in select distinct unnest(p_books) loop
    perform 1 from books k join book_members m on m.book_id = k.id
      where k.id = b and m.user_id = u and m.accepted_at is not null and k.mcp_allowed_at is not null
        for share of k;
    if not found then
      raise exception 'mcp_books_invalid: a chosen book can''t be read by AI apps';
    end if;
    insert into mcp_connection_books (connection_id, user_id, book_id) values (p_connection, u, b)
      on conflict do nothing;
  end loop;
  delete from mcp_connection_books where connection_id = p_connection and book_id <> all (p_books);
  return true;
end $$;
revoke execute on function mcp_set_books(uuid, uuid[]) from public;
grant execute on function mcp_set_books(uuid, uuid[]) to app_user;

-- Anyone can register, so a full queue of unused apps drops the oldest after minutes, not an hour.
create or replace function mcp_register_client(p_name text, p_redirect_uris text[]) returns uuid
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare made uuid;
begin
  if not mcp_on() then
    raise exception 'mcp_off: AI apps are turned off on this server';
  end if;
  if (select count(*) from mcp_clients c
       where not exists (select 1 from mcp_connections n where n.client_id = c.id)) >= 500 then
    delete from mcp_clients where id in (
      select c.id from mcp_clients c
       where c.created_at < now() - interval '10 minutes'
         and not exists (select 1 from mcp_connections n where n.client_id = c.id)
       order by c.created_at limit 50);
    if not found then
      raise exception 'rate_limited: too many apps are waiting to connect';
    end if;
  end if;
  insert into mcp_clients (name, redirect_uris) values (p_name, p_redirect_uris) returning id into made;
  return made;
end $$;
