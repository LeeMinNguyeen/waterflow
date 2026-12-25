alter table books add column if not exists ai_confirmed_at timestamptz;
alter table books add column if not exists ai_confirmed_by uuid references users(id);
comment on column books.ai_confirmed_at is 'When an owner confirmed the warning and turned the Assistant on; null while it is off';

create or replace function set_book_ai(p_book uuid, p_on boolean, p_confirmed boolean) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  if not is_book_owner(p_book) then
    raise exception 'owner_required: only an owner turns the Assistant on or off';
  end if;
  if p_on is not true then
    update books set ai_confirmed_at = null, ai_confirmed_by = null where id = p_book and ai_confirmed_at is not null;
    return;
  end if;
  if p_confirmed is not true then
    raise exception 'ai_confirm_required: confirm the warning first';
  end if;
  update books set ai_confirmed_at = now(), ai_confirmed_by = current_app_user()
   where id = p_book and ai_confirmed_at is null;
end $$;
revoke execute on function set_book_ai(uuid, boolean, boolean) from public;
grant execute on function set_book_ai(uuid, boolean, boolean) to app_user;

create or replace function book_ai_on(p_book uuid) returns boolean
language sql stable as $$
  select exists (select 1 from public.books where id = p_book and ai_confirmed_at is not null)
$$;
revoke execute on function book_ai_on(uuid) from public;
grant execute on function book_ai_on(uuid) to app_user;

-- No audit trigger on either table: a book's owner reads audit_log, and a private chat isn't theirs to read.
create table if not exists ai_chats (
  id               uuid primary key default gen_random_uuid(),
  book_id          uuid not null,
  user_id          uuid not null default current_app_user(),
  title            text not null check (length(title) between 1 and 100),
  shared           boolean not null default false,
  created_at       timestamptz not null default now(),
  last_message_at  timestamptz not null default now(),
  foreign key (book_id, user_id) references book_members (book_id, user_id) on delete cascade
);
create index if not exists ai_chats_book_user_idx on ai_chats (book_id, user_id);

create table if not exists ai_messages (
  id          uuid primary key default gen_random_uuid(),
  seq         bigint generated always as identity,
  chat_id     uuid not null references ai_chats (id) on delete cascade,
  role        text not null check (role in ('user', 'assistant')),
  content     text not null check (length(content) <= case role when 'user' then 4000 else 100000 end),
  tools       jsonb not null default '[]' check (jsonb_typeof(tools) = 'array'),
  model       text check (length(model) <= 200),
  tokens_in   int check (tokens_in >= 0),
  tokens_out  int check (tokens_out >= 0),
  error       text check (length(error) between 1 and 100),
  created_at  timestamptz not null default now(),
  check (content <> '' or error is not null)
);
create index if not exists ai_messages_chat_seq_idx on ai_messages (chat_id, seq);

alter table ai_chats enable row level security;
drop policy if exists own_or_shared_read on ai_chats;
create policy own_or_shared_read on ai_chats for select
  using ((user_id = current_app_user() or shared) and book_id = any ((select my_readable_books())::uuid[]));
drop policy if exists author_insert on ai_chats;
create policy author_insert on ai_chats for insert
  with check (user_id = current_app_user() and can_read_book(book_id) and book_ai_on(book_id));
drop policy if exists author_update on ai_chats;
create policy author_update on ai_chats for update
  using (user_id = current_app_user() and can_read_book(book_id))
  with check (user_id = current_app_user() and can_read_book(book_id));
drop policy if exists author_delete on ai_chats;
create policy author_delete on ai_chats for delete
  using (user_id = current_app_user() and can_read_book(book_id));
grant select, delete on ai_chats to app_user;
grant insert (id, book_id, user_id, title) on ai_chats to app_user;
grant update (title, shared) on ai_chats to app_user;

-- Who sees a message follows from ai_chats' own policies, which apply inside these too.
alter table ai_messages enable row level security;
drop policy if exists with_its_chat_read on ai_messages;
create policy with_its_chat_read on ai_messages for select using (chat_id in (select id from ai_chats));
drop policy if exists author_insert on ai_messages;
create policy author_insert on ai_messages for insert
  with check (exists (select 1 from ai_chats c where c.id = chat_id and c.user_id = current_app_user()
                         and (role = 'assistant' or book_ai_on(c.book_id))));
grant select on ai_messages to app_user;
grant insert (id, chat_id, role, content, tools, model, tokens_in, tokens_out, error) on ai_messages to app_user;

create or replace function chat_has_new_message() returns trigger
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  update ai_chats set last_message_at = now() where id = new.chat_id;
  return null;
end $$;
revoke execute on function chat_has_new_message() from public;
drop trigger if exists ai_messages_move_chat_up on ai_messages;
create trigger ai_messages_move_chat_up after insert on ai_messages for each row execute function chat_has_new_message();
