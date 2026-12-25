-- Keys are stored encrypted by the API with a secret the database never sees (app/core/ai_keys.py).
create table if not exists ai_providers (
  id          uuid primary key default gen_random_uuid(),
  name        text not null unique check (length(name) between 1 and 60),
  base_url    text not null check (length(base_url) between 1 and 200),
  model       text not null check (length(model) between 1 and 200),
  created_at  timestamptz not null default now()
);

create table if not exists ai_server (
  id              boolean primary key default true check (id),
  provider_id     uuid references ai_providers (id),
  key_ciphertext  bytea,
  confirmed_at    timestamptz,
  confirmed_by    uuid references users (id),
  monthly_limit   int not null default 100 check (monthly_limit between 0 and 100000),
  check ((provider_id is null) = (confirmed_at is null)),
  check (provider_id is not null or key_ciphertext is null)
);
insert into ai_server default values on conflict do nothing;

create table if not exists ai_user_keys (
  user_id         uuid primary key references users (id) on delete cascade,
  provider_id     uuid not null references ai_providers (id) on delete cascade,
  key_ciphertext  bytea not null,
  confirmed_at    timestamptz not null default now()
);

alter table ai_providers enable row level security;
drop policy if exists signed_in_read on ai_providers;
create policy signed_in_read on ai_providers for select using (current_app_user() is not null);
grant select on ai_providers to app_user;

alter table ai_server enable row level security;

alter table ai_user_keys enable row level security;
drop policy if exists own_key_read on ai_user_keys;
create policy own_key_read on ai_user_keys for select using (user_id = current_app_user());
drop policy if exists own_key_delete on ai_user_keys;
create policy own_key_delete on ai_user_keys for delete using (user_id = current_app_user());
grant select, delete on ai_user_keys to app_user;

create or replace function set_my_ai_key(p_provider uuid, p_key bytea, p_confirmed boolean) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  if current_app_user() is null then
    raise exception 'not_found: nobody is signed in';
  end if;
  if p_confirmed is not true then
    raise exception 'ai_confirm_required: confirm the warning first';
  end if;
  if not exists (select 1 from ai_providers where id = p_provider) then
    raise exception 'not_found: no such provider';
  end if;
  insert into ai_user_keys (user_id, provider_id, key_ciphertext) values (current_app_user(), p_provider, p_key)
  on conflict (user_id) do update
     set provider_id = excluded.provider_id, key_ciphertext = excluded.key_ciphertext, confirmed_at = now();
end $$;
revoke execute on function set_my_ai_key(uuid, bytea, boolean) from public;
grant execute on function set_my_ai_key(uuid, bytea, boolean) to app_user;

-- Every signed-in user's questions go through the server's key, so the API reads its ciphertext for any of them.
create or replace function ai_server_settings()
returns table (provider_id uuid, key_ciphertext bytea, monthly_limit int)
language sql stable security definer set search_path = pg_catalog, public, pg_temp as $$
  select s.provider_id, s.key_ciphertext, s.monthly_limit from ai_server s where current_app_user() is not null
$$;
revoke execute on function ai_server_settings() from public;
grant execute on function ai_server_settings() to app_user;

create or replace function admin_add_ai_provider(p_name text, p_base_url text, p_model text) returns uuid
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare new_id uuid;
begin
  perform require_admin();
  insert into ai_providers (name, base_url, model) values (p_name, p_base_url, p_model) returning id into new_id;
  return new_id;
end $$;

-- The address can't be changed: a saved key is only ever sent to the address it was saved for.
create or replace function admin_change_ai_provider(p_id uuid, p_name text, p_model text) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  update ai_providers set name = coalesce(p_name, name), model = coalesce(p_model, model) where id = p_id;
  if not found then
    raise exception 'not_found: no such provider';
  end if;
end $$;

create or replace function admin_delete_ai_provider(p_id uuid) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  update ai_server set provider_id = null, key_ciphertext = null, confirmed_at = null, confirmed_by = null
   where provider_id = p_id;
  delete from ai_providers where id = p_id;
  if not found then
    raise exception 'not_found: no such provider';
  end if;
end $$;

create or replace function admin_set_ai_server(p_provider uuid, p_key bytea, p_confirmed boolean) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  if p_confirmed is not true then
    raise exception 'ai_confirm_required: confirm the warning first';
  end if;
  if not exists (select 1 from ai_providers where id = p_provider) then
    raise exception 'not_found: no such provider';
  end if;
  update ai_server set provider_id = p_provider, key_ciphertext = p_key, confirmed_at = now(),
                       confirmed_by = current_app_user();
end $$;

create or replace function admin_remove_ai_server() returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  update ai_server set provider_id = null, key_ciphertext = null, confirmed_at = null, confirmed_by = null;
end $$;

create or replace function admin_set_ai_limit(p_limit int) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  update ai_server set monthly_limit = p_limit;
end $$;

revoke execute on function admin_add_ai_provider(text, text, text), admin_change_ai_provider(uuid, text, text),
  admin_delete_ai_provider(uuid), admin_set_ai_server(uuid, bytea, boolean), admin_remove_ai_server(),
  admin_set_ai_limit(int) from public;
grant execute on function admin_add_ai_provider(text, text, text), admin_change_ai_provider(uuid, text, text),
  admin_delete_ai_provider(uuid), admin_set_ai_server(uuid, bytea, boolean), admin_remove_ai_server(),
  admin_set_ai_limit(int) to app_user;

-- A purged account keeps its bare users row, so no cascade reaches the key.
create or replace function drop_ai_key() returns trigger
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  delete from ai_user_keys where user_id = new.id;
  return null;
end $$;
revoke execute on function drop_ai_key() from public;
drop trigger if exists users_drop_ai_key on users;
create trigger users_drop_ai_key after update of deleted_at on users for each row
  when (old.deleted_at is null and new.deleted_at is not null) execute function drop_ai_key();
