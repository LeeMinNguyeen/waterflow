alter table transactions add column if not exists ai_added_for uuid references users (id);
alter table transactions add column if not exists ai_edited_for uuid references users (id);
alter table accounts add column if not exists ai_added_for uuid references users (id);
alter table accounts add column if not exists ai_edited_for uuid references users (id);
alter table contacts add column if not exists ai_added_for uuid references users (id);
alter table contacts add column if not exists ai_edited_for uuid references users (id);

-- The mark is permanent: the app's login gets no column grant on it, so only this trigger writes it.
-- A column added to accounts or contacts later needs its own grant to app_user.
do $$
declare
  t text;
  cols text;
begin
  foreach t in array array['accounts', 'contacts'] loop
    select string_agg(quote_ident(column_name), ', ') into cols from information_schema.columns
     where table_schema = 'public' and table_name = t and column_name not in ('ai_added_for', 'ai_edited_for');
    execute format('revoke insert, update on %I from app_user', t);
    execute format('grant insert (%s), update (%s) on %I to app_user', cols, cols, t);
  end loop;
end $$;

create or replace function mark_ai() returns trigger
language plpgsql as $$
begin
  if current_setting('waterflow.ai_save', true) = 'on' then
    if tg_op = 'INSERT' then
      new.ai_added_for := public.current_app_user();
    elsif new is distinct from old and not (old.ai_added_for is not null and old.created_at = now()) then
      new.ai_edited_for := public.current_app_user();
    end if;
  end if;
  return new;
end $$;
revoke execute on function mark_ai() from public;
grant execute on function mark_ai() to app_user;

-- Named to run after bump_version, which would otherwise take the mark itself for a change.
drop trigger if exists zz_ai_mark on transactions;
create trigger zz_ai_mark before insert or update on transactions for each row execute function mark_ai();
drop trigger if exists zz_ai_mark on accounts;
create trigger zz_ai_mark before insert or update on accounts for each row execute function mark_ai();
drop trigger if exists zz_ai_mark on contacts;
create trigger zz_ai_mark before insert or update on contacts for each row execute function mark_ai();

-- Keeps the name on a mark after its user leaves the book.
create or replace view book_people with (security_barrier = true) as
with seen as (
  select book_id, user_id from book_members
  union select book_id, invited_by from book_members where invited_by is not null
  union select book_id, created_by from transactions where created_by is not null
  union select book_id, modified_by from transactions where modified_by is not null
  union select book_id, changed_by from transaction_history where changed_by is not null
  union select book_id, ai_added_for from accounts where ai_added_for is not null
  union select book_id, ai_edited_for from accounts where ai_edited_for is not null
  union select book_id, ai_added_for from contacts where ai_added_for is not null
  union select book_id, ai_edited_for from contacts where ai_edited_for is not null
), labelled as (
  select s.book_id, s.user_id, u.username, u.display_name, u.deleted_at,
         rank() over (partition by s.book_id, u.deleted_at is null order by u.deleted_at, u.id) as n,
         count(*) over (partition by s.book_id, u.deleted_at is null) as of_kind
    from seen s join users u on u.id = s.user_id
   where s.book_id = any ((select my_readable_books())::uuid[])
)
select book_id, user_id,
       case when deleted_at is null then username
            when of_kind = 1 then 'Deleted user'
            else 'Deleted user ' || n end as name,
       display_name,
       deleted_at is not null as deleted
  from labelled;

create or replace function restore_transaction(p_book uuid, p_txn uuid) returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare
  gone transaction_history;
  s jsonb;
  plan installment_plans;
begin
  if not can_write_book(p_book) then
    raise exception 'not allowed to change this book' using errcode = 'insufficient_privilege';
  end if;
  select * into gone from transaction_history
   where book_id = p_book and transaction_id = p_txn and action = 'deleted' order by version desc, id desc limit 1;
  if not found then
    raise exception 'not_found: no deleted transaction with this id in this book';
  end if;
  if exists (select 1 from transactions where id = p_txn) then
    raise exception 'already_restored: this transaction is back already';
  end if;
  if gone.changed_at < now() - interval '30 days' then
    raise exception 'restore_expired: a deleted transaction can be brought back for 30 days';
  end if;
  -- This book's own snapshot: ids come from clients, and another book may have used the same one since.
  select snapshot into s from transaction_history
   where book_id = p_book and transaction_id = p_txn and action <> 'deleted' and version <= gone.version
   order by version desc, id desc limit 1;
  if s is null then
    raise exception 'not_found: no saved version of this transaction in this book';
  end if;
  -- The same number in another currency would be another amount.
  if exists (select 1 from jsonb_array_elements(s->'entries') e
               left join accounts a on a.id = (e->>'account_id')::uuid and a.book_id = p_book
              where a.id is null or a.currency is distinct from e->>'currency') then
    raise exception 'restore_changed: an account of this transaction is gone or has another currency now';
  end if;

  if exists (select 1 from transactions t join recurring r on r.id = t.recurring_id and r.book_id = t.book_id
              where t.book_id = p_book and t.recurring_id = (s->>'recurring_id')::uuid and t.due_on = (s->>'due_on')::date) then
    raise exception 'recurring_paid: this day of the recurring item is recorded again already';
  end if;

  insert into transactions (id, book_id, type, occurred_on, posted_on, counted_on, occurred_time, category_id, payee,
                            note, created_by, created_at, version, recurring_id, due_on, ai_added_for, ai_edited_for)
  values (p_txn, p_book, (s->>'type')::txn_type, (s->>'occurred_on')::date, (s->>'posted_on')::date, (s->>'counted_on')::date,
          coalesce((s->>'occurred_time')::time, '00:00'),
          (select c.id from categories c                -- a category deleted or changed since is left off
            where c.id = (s->>'category_id')::uuid and c.book_id = p_book and (c.kind = 'transfer') = (s->>'type' = 'transfer')),
          s->>'payee', s->>'note',
          (select id from users where id = (s->>'created_by')::uuid), (s->>'created_at')::timestamptz, gone.version + 1,
          (select id from recurring where id = (s->>'recurring_id')::uuid and book_id = p_book), (s->>'due_on')::date,
          (s->>'ai_added_for')::uuid, (s->>'ai_edited_for')::uuid)
  on conflict do nothing;        -- another restore of it committed first; this one waited for it
  if not found then
    raise exception 'already_restored: this transaction is back already';
  end if;
  insert into entries (book_id, transaction_id, account_id, amount)
  select p_book, p_txn, (e->>'account_id')::uuid, (e->>'amount')::bigint from jsonb_array_elements(s->'entries') e;

  -- The plan deleted with it: its audit row has the same time as the deletion. It comes back while the purchase is
  -- still an expense on a card with a statement day, converted when it was, even if the purchase moved later since.
  select p.* into plan
    from audit_log a, jsonb_populate_record(null::installment_plans, a.old_row) p
   where a.table_name = 'installment_plans' and a.action = 'DELETE' and a.book_id = p_book
     and a.old_row->>'transaction_id' = p_txn::text and a.at = gone.changed_at
   order by a.id desc limit 1;
  if found and s->>'type' = 'expense' and jsonb_array_length(s->'entries') = 1 and exists (
       select 1 from accounts a where a.id = (s->'entries'->0->>'account_id')::uuid and a.book_id = p_book
          and a.kind = 'credit_card' and a.statement_day is not null) then
    perform set_config('waterflow.restoring_plan', plan.id::text, true);
    insert into installment_plans values (plan.*) on conflict do nothing;
    perform set_config('waterflow.restoring_plan', '', true);
  end if;
end $$;

-- message_id has no foreign key: a draft is stored while its answer is still being written.
create table if not exists ai_drafts (
  id          uuid primary key default gen_random_uuid(),
  seq         bigint generated always as identity,
  chat_id     uuid not null references ai_chats (id) on delete cascade,
  message_id  uuid not null,
  steps       jsonb not null check (jsonb_typeof(steps) = 'array'),
  saved_at    timestamptz,
  auto        boolean not null default false
);
create index if not exists ai_drafts_chat_seq_idx on ai_drafts (chat_id, seq);

alter table ai_drafts enable row level security;
drop policy if exists with_its_chat_read on ai_drafts;
create policy with_its_chat_read on ai_drafts for select using (chat_id in (select id from ai_chats));
drop policy if exists author_insert on ai_drafts;
create policy author_insert on ai_drafts for insert
  with check (exists (select 1 from ai_chats c where c.id = chat_id and c.user_id = current_app_user()));
drop policy if exists author_update on ai_drafts;
create policy author_update on ai_drafts for update
  using (exists (select 1 from ai_chats c where c.id = chat_id and c.user_id = current_app_user()));
grant select on ai_drafts to app_user;
grant insert (id, chat_id, message_id, steps) on ai_drafts to app_user;
grant update (saved_at, auto) on ai_drafts to app_user;

-- A row means this user lets the Assistant save new records in this book without asking.
create table if not exists ai_auto_save (
  book_id  uuid not null,
  user_id  uuid not null default current_app_user(),
  primary key (book_id, user_id),
  foreign key (book_id, user_id) references book_members (book_id, user_id) on delete cascade
);
alter table ai_auto_save enable row level security;
drop policy if exists own on ai_auto_save;
create policy own on ai_auto_save using (user_id = current_app_user() and can_read_book(book_id))
  with check (user_id = current_app_user() and can_read_book(book_id));
grant select, delete on ai_auto_save to app_user;
grant insert (book_id) on ai_auto_save to app_user;

-- Questions on the server's key, kept apart from the chats so that deleting one gives none back.
create table if not exists ai_usage (
  user_id    uuid not null references users (id),
  month      date not null,
  questions  int not null,
  primary key (user_id, month)
);
alter table ai_usage enable row level security;

create or replace function ai_questions_used() returns int
language sql stable security definer set search_path = pg_catalog, public, pg_temp as $$
  select coalesce((select questions from ai_usage where user_id = current_app_user()
                      and month = date_trunc('month', now() at time zone 'UTC')::date), 0)
$$;

create or replace function ai_count_question() returns void
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare
  allowed int := (select monthly_limit from ai_server);
begin
  if current_app_user() is null or allowed < 1 then
    raise exception 'ai_limit: no questions left this month';
  end if;
  insert into ai_usage as u values (current_app_user(), date_trunc('month', now() at time zone 'UTC')::date, 1)
  on conflict (user_id, month) do update set questions = u.questions + 1 where u.questions < allowed;
  if not found then
    raise exception 'ai_limit: no questions left this month';
  end if;
end $$;
revoke execute on function ai_questions_used(), ai_count_question() from public;
grant execute on function ai_questions_used(), ai_count_question() to app_user;

-- Someone else's words may be in the book: they're a member, or once wrote in it.
create or replace function ai_others_wrote(p_book uuid) returns boolean
language sql stable security definer set search_path = pg_catalog, public, pg_temp as $$
  select can_read_book(p_book) and (
    exists (select 1 from book_members where book_id = p_book and user_id <> current_app_user())
    or exists (select 1 from audit_log where book_id = p_book and actor_id <> current_app_user()
                  and table_name <> 'book_members'))
$$;
revoke execute on function ai_others_wrote(uuid) from public;
grant execute on function ai_others_wrote(uuid) to app_user;
