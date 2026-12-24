-- A provider has a list of allowed models and, optionally, its own server key. ai_server.provider_id and default_model
-- now name the default model; its key columns are no longer read.
create table if not exists ai_models (
  provider_id  uuid not null references ai_providers (id) on delete cascade,
  model        text not null check (length(model) between 1 and 200),
  primary key (provider_id, model)
);
insert into ai_models (provider_id, model) select id, model from ai_providers on conflict do nothing;

-- A row means the server uses the provider for everyone; no key for one that needs none.
create table if not exists ai_server_keys (
  provider_id     uuid primary key references ai_providers (id) on delete cascade,
  key_ciphertext  bytea,
  confirmed_at    timestamptz not null default now(),
  confirmed_by    uuid references users (id)
);
insert into ai_server_keys (provider_id, key_ciphertext, confirmed_at, confirmed_by)
  select provider_id, key_ciphertext, confirmed_at, confirmed_by from ai_server where provider_id is not null
  on conflict do nothing;

alter table ai_server drop constraint if exists ai_server_check, drop constraint if exists ai_server_check1;
alter table ai_server add column if not exists default_model text;
alter table ai_server add column if not exists own_keys boolean not null default true;
update ai_server s set default_model = p.model, key_ciphertext = null from ai_providers p where p.id = s.provider_id;

alter table ai_user_keys drop constraint if exists ai_user_keys_pkey;
alter table ai_user_keys add primary key (user_id, provider_id);

create table if not exists ai_user_choice (
  user_id      uuid primary key references users (id) on delete cascade,
  provider_id  uuid not null references ai_providers (id) on delete cascade,
  model        text not null,
  own_key      boolean not null
);

alter table ai_chats add column if not exists provider_id uuid references ai_providers (id) on delete set null;
alter table ai_chats add column if not exists model text;
alter table ai_chats add column if not exists own_key boolean;
grant update (provider_id, model, own_key) on ai_chats to app_user;

alter table ai_models enable row level security;
drop policy if exists signed_in_read on ai_models;
create policy signed_in_read on ai_models for select using (current_app_user() is not null);
grant select on ai_models to app_user;

alter table ai_server_keys enable row level security;

alter table ai_user_choice enable row level security;
drop policy if exists own_choice on ai_user_choice;
create policy own_choice on ai_user_choice using (user_id = current_app_user()) with check (user_id = current_app_user());
grant select, insert, update, delete on ai_user_choice to app_user;

-- Kept for one release: code from before this migration still calls it during a rolling update.
create or replace function ai_server_settings()
returns table (provider_id uuid, key_ciphertext bytea, monthly_limit int)
language sql stable security definer set search_path = pg_catalog, public, pg_temp as $$
  select k.provider_id, k.key_ciphertext, s.monthly_limit
    from ai_server s left join ai_server_keys k on k.provider_id = s.provider_id
   where current_app_user() is not null
$$;

create or replace function ai_settings()
returns table (provider_id uuid, default_model text, own_keys boolean, monthly_limit int)
language sql stable security definer set search_path = pg_catalog, public, pg_temp as $$
  select s.provider_id, s.default_model, s.own_keys, s.monthly_limit from ai_server s where current_app_user() is not null
$$;

create or replace function ai_server_key_list()
returns table (provider_id uuid, key_ciphertext bytea)
language sql stable security definer set search_path = pg_catalog, public, pg_temp as $$
  select k.provider_id, k.key_ciphertext from ai_server_keys k where current_app_user() is not null
$$;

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
  if not (select own_keys from ai_server)
     or exists (select 1 from ai_server_keys where provider_id = p_provider and key_ciphertext is null) then
    raise exception 'ai_own_keys_off: this server does not take own keys';
  end if;
  insert into ai_user_keys (user_id, provider_id, key_ciphertext) values (current_app_user(), p_provider, p_key)
  on conflict (user_id, provider_id) do update set key_ciphertext = excluded.key_ciphertext, confirmed_at = now();
end $$;

create or replace function admin_set_ai_key(p_provider uuid, p_key bytea, p_confirmed boolean) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  if p_confirmed is not true then
    raise exception 'ai_confirm_required: confirm the warning first';
  end if;
  if not exists (select 1 from ai_providers where id = p_provider) then
    raise exception 'not_found: no such provider';
  end if;
  insert into ai_server_keys (provider_id, key_ciphertext, confirmed_by) values (p_provider, p_key, current_app_user())
  on conflict (provider_id) do update
     set key_ciphertext = excluded.key_ciphertext, confirmed_at = now(), confirmed_by = excluded.confirmed_by;
  update ai_server set provider_id = p_provider,
         default_model = (select model from ai_providers where id = p_provider)
   where provider_id is null;
end $$;

create or replace function admin_remove_ai_key(p_provider uuid) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  delete from ai_server_keys where provider_id = p_provider;
end $$;

create or replace function admin_set_ai_models(p_provider uuid, p_models text[]) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  if not exists (select 1 from ai_providers where id = p_provider) then
    raise exception 'not_found: no such provider';
  end if;
  delete from ai_models where provider_id = p_provider and model <> all (p_models);
  insert into ai_models (provider_id, model) select p_provider, unnest(p_models) on conflict do nothing;
  update ai_providers set model = p_models[1] where id = p_provider and model <> all (p_models);
  update ai_server set default_model = p_models[1] where provider_id = p_provider and default_model <> all (p_models);
end $$;

create or replace function admin_set_ai_default(p_provider uuid, p_model text) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  if not exists (select 1 from ai_models where provider_id = p_provider and model = p_model) then
    raise exception 'not_found: no such model';
  end if;
  update ai_server set provider_id = p_provider, default_model = p_model;
end $$;

create or replace function admin_set_ai_own_keys(p_on boolean) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  update ai_server set own_keys = p_on;
end $$;

create or replace function admin_add_ai_provider(p_name text, p_base_url text, p_model text) returns uuid
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare new_id uuid;
begin
  perform require_admin();
  insert into ai_providers (name, base_url, model) values (p_name, p_base_url, p_model) returning id into new_id;
  insert into ai_models (provider_id, model) values (new_id, p_model);
  return new_id;
end $$;

create or replace function admin_change_ai_provider(p_id uuid, p_name text, p_model text) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare old text;
begin
  perform require_admin();
  select model into old from ai_providers where id = p_id;
  if not found then
    raise exception 'not_found: no such provider';
  end if;
  update ai_providers set name = coalesce(p_name, name), model = coalesce(p_model, model) where id = p_id;
  if p_model is not null and p_model <> old then
    delete from ai_models where provider_id = p_id and model = old;
    insert into ai_models (provider_id, model) values (p_id, p_model) on conflict do nothing;
    update ai_server set default_model = p_model where provider_id = p_id and default_model = old;
  end if;
end $$;

create or replace function admin_delete_ai_provider(p_id uuid) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  update ai_server set provider_id = null, default_model = null where provider_id = p_id;
  delete from ai_providers where id = p_id;
  if not found then
    raise exception 'not_found: no such provider';
  end if;
end $$;

-- The one-key form of the settings: this provider becomes the default and the only one with a server key.
create or replace function admin_set_ai_server(p_provider uuid, p_key bytea, p_confirmed boolean) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform admin_set_ai_key(p_provider, p_key, p_confirmed);
  delete from ai_server_keys where provider_id <> p_provider;
  update ai_server set provider_id = p_provider,
         default_model = (select model from ai_providers where id = p_provider);
end $$;

create or replace function admin_remove_ai_server() returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  delete from ai_server_keys;
  update ai_server set provider_id = null, default_model = null;
end $$;

create or replace function drop_ai_key() returns trigger
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  delete from ai_user_keys where user_id = new.id;
  delete from ai_user_choice where user_id = new.id;
  return null;
end $$;

revoke execute on function ai_settings(), ai_server_key_list(), admin_set_ai_key(uuid, bytea, boolean),
  admin_remove_ai_key(uuid), admin_set_ai_models(uuid, text[]), admin_set_ai_default(uuid, text),
  admin_set_ai_own_keys(boolean) from public;
grant execute on function ai_settings(), ai_server_key_list(), admin_set_ai_key(uuid, bytea, boolean),
  admin_remove_ai_key(uuid), admin_set_ai_models(uuid, text[]), admin_set_ai_default(uuid, text),
  admin_set_ai_own_keys(boolean) to app_user;
