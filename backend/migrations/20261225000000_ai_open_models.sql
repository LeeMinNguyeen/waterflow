-- A provider the server doesn't use may have no models ticked: each person then picks from what their own key lists.
-- The server's key is only ever used with ticked models.
alter table ai_providers alter column model drop not null;
alter table ai_user_keys add column if not exists models text[] not null default '{}';

create or replace function set_my_ai_key_models(p_provider uuid, p_models text[]) returns void
language sql security definer set search_path = pg_catalog, public, pg_temp as $$
  update ai_user_keys set models = p_models where user_id = current_app_user() and provider_id = p_provider
$$;
revoke execute on function set_my_ai_key_models(uuid, text[]) from public;
grant execute on function set_my_ai_key_models(uuid, text[]) to app_user;

create or replace function admin_add_ai_provider(p_name text, p_base_url text, p_model text) returns uuid
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare new_id uuid;
begin
  perform require_admin();
  insert into ai_providers (name, base_url, model) values (p_name, p_base_url, p_model) returning id into new_id;
  if p_model is not null then
    insert into ai_models (provider_id, model) values (new_id, p_model);
  end if;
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
  if p_model is not null and p_model is distinct from old then
    delete from ai_models where provider_id = p_id and model = old;
    insert into ai_models (provider_id, model) values (p_id, p_model) on conflict do nothing;
    update ai_server set default_model = p_model where provider_id = p_id and default_model = old;
  end if;
end $$;

create or replace function admin_set_ai_models(p_provider uuid, p_models text[]) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  perform require_admin();
  if not exists (select 1 from ai_providers where id = p_provider) then
    raise exception 'not_found: no such provider';
  end if;
  if cardinality(p_models) = 0 and exists (select 1 from ai_server_keys where provider_id = p_provider) then
    raise exception 'ai_models_required: the server uses this provider, so tick at least one model';
  end if;
  delete from ai_models where provider_id = p_provider and model <> all (p_models);
  insert into ai_models (provider_id, model) select p_provider, unnest(p_models) on conflict do nothing;
  update ai_providers set model = p_models[1]
   where id = p_provider and (model is null or model <> all (p_models));
  if cardinality(p_models) = 0 then
    update ai_server set provider_id = null, default_model = null where provider_id = p_provider;
    return;
  end if;
  update ai_server set default_model = p_models[1] where provider_id = p_provider and default_model <> all (p_models);
  update ai_server set provider_id = p_provider, default_model = p_models[1]
   where provider_id is null and exists (select 1 from ai_server_keys where provider_id = p_provider);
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
   where provider_id is null and exists (select 1 from ai_providers where id = p_provider and model is not null);
end $$;

create or replace function admin_set_ai_server(p_provider uuid, p_key bytea, p_confirmed boolean) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  if exists (select 1 from ai_providers where id = p_provider and model is null) then
    perform require_admin();
    raise exception 'ai_models_required: tick at least one model first';
  end if;
  perform admin_set_ai_key(p_provider, p_key, p_confirmed);
  delete from ai_server_keys where provider_id <> p_provider;
  update ai_server set provider_id = p_provider,
         default_model = (select model from ai_providers where id = p_provider);
end $$;
