-- Anyone can register, so a full queue of unused apps drops the oldest and never refuses: refusing would let whoever
-- fills the queue keep every other app out.
create or replace function mcp_register_client(p_name text, p_redirect_uris text[]) returns uuid
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare made uuid;
begin
  if not mcp_on() then
    raise exception 'mcp_off: AI apps are turned off on this server';
  end if;
  if (select count(*) from mcp_clients c
       where not exists (select 1 from mcp_connections n where n.client_id = c.id)) >= 5000 then
    delete from mcp_clients where id in (
      select c.id from mcp_clients c
       where not exists (select 1 from mcp_connections n where n.client_id = c.id)
       order by c.created_at limit 50);
  end if;
  insert into mcp_clients (name, redirect_uris) values (p_name, p_redirect_uris) returning id into made;
  return made;
end $$;
