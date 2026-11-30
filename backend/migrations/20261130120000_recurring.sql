-- Recurring items: a transaction that comes back on a schedule. An automatic one is added by the daily job (or at
-- once, by the API, for days already past when it's made); a reminder is only shown as due until it's paid or skipped.
create table if not exists recurring (
  id               uuid primary key default gen_random_uuid(),
  book_id          uuid not null references books(id) on delete cascade,
  type             txn_type not null check (type in ('expense', 'income', 'transfer')),
  account_id       uuid not null,
  to_account_id    uuid,
  amount           bigint not null check (amount > 0),
  category_id      uuid,
  payee            text,
  note             text,
  count_next_month boolean not null default false,
  mode             text not null check (mode in ('auto', 'remind')),
  every            int not null check (every between 1 and 366),
  unit             text not null check (unit in ('day', 'week', 'month', 'year')),
  starts_on        date not null,
  ends_on          date,
  paused_at        timestamptz,
  paused_reason    text check (paused_reason in ('archived', 'creator_left', 'failed')),
  version          int not null default 1,
  created_by       uuid references users(id) on delete set null default current_app_user(),
  created_at       timestamptz not null default now(),
  unique (id, book_id),
  check (ends_on is null or ends_on >= starts_on),
  check ((type = 'transfer') = (to_account_id is not null)),
  check (to_account_id is distinct from account_id),
  check (not count_next_month or type in ('expense', 'income')),
  check (paused_reason is null or paused_at is not null),
  foreign key (account_id, book_id) references accounts(id, book_id) on delete cascade,
  foreign key (to_account_id, book_id) references accounts(id, book_id) on delete cascade,
  foreign key (category_id, book_id) references categories(id, book_id) on delete set null (category_id)
);
create index if not exists recurring_book_idx on recurring (book_id);

create or replace function recurring_valid() returns trigger
language plpgsql set search_path = pg_catalog, public, pg_temp as $$
begin
  if new.category_id is not null
     and ((select kind from categories where id = new.category_id) = 'transfer') <> (new.type = 'transfer') then
    raise exception 'category_kind: a transfer needs a transfer category, and only a transfer can have one';
  end if;
  if new.type = 'transfer' and (select currency from accounts where id = new.account_id)
                               <> (select currency from accounts where id = new.to_account_id) then
    raise exception 'transfer_currency: a recurring transfer is between two accounts in one currency';
  end if;
  return new;
end $$;
drop trigger if exists recurring_valid on recurring;
create trigger recurring_valid before insert or update of type, account_id, to_account_id, category_id on recurring
  for each row execute function recurring_valid();
drop trigger if exists recurring_version on recurring;
create trigger recurring_version before update on recurring for each row execute function bump_version();
drop trigger if exists audit_recurring on recurring;
create trigger audit_recurring after insert or update or delete on recurring for each row execute function write_audit();

alter table recurring enable row level security;
drop policy if exists members_read on recurring;
create policy members_read on recurring for select using (can_read_book(book_id));
drop policy if exists editors_write on recurring;
create policy editors_write on recurring for all using (can_write_book(book_id)) with check (can_write_book(book_id));
grant select, delete on recurring to app_user;
grant insert (id, book_id, type, account_id, to_account_id, amount, category_id, payee, note, count_next_month, mode,
              every, unit, starts_on, ends_on),
      update (type, account_id, to_account_id, amount, category_id, payee, note, count_next_month, mode, every, unit,
              starts_on, ends_on, paused_at, paused_reason) on recurring to app_user;

create table if not exists recurring_skips (
  id           uuid primary key default gen_random_uuid(),
  recurring_id uuid not null,
  book_id      uuid not null,
  due_on       date not null,
  created_at   timestamptz not null default now(),
  unique (recurring_id, due_on),
  foreign key (recurring_id, book_id) references recurring(id, book_id) on delete cascade
);
drop trigger if exists audit_recurring_skips on recurring_skips;
create trigger audit_recurring_skips after insert or update or delete on recurring_skips
  for each row execute function write_audit();
alter table recurring_skips enable row level security;
drop policy if exists members_read on recurring_skips;
create policy members_read on recurring_skips for select using (can_read_book(book_id));
drop policy if exists editors_write on recurring_skips;
create policy editors_write on recurring_skips for all using (can_write_book(book_id)) with check (can_write_book(book_id));
grant select, insert, delete on recurring_skips to app_user;

-- The last day added for each item: the job adds only days after it, so an occurrence deleted since stays deleted.
-- Its own table, so moving it isn't an edit of the item (the version clients hold).
create table if not exists recurring_added (
  recurring_id uuid primary key references recurring(id) on delete cascade,
  through      date not null
);
alter table recurring_added enable row level security;

alter table transactions add column if not exists recurring_id uuid;
alter table transactions add column if not exists due_on date;
alter table transactions drop constraint if exists transactions_due_on_check;
alter table transactions add constraint transactions_due_on_check check (recurring_id is null or due_on is not null);
-- No foreign key: deleting an item leaves its transactions as they are, instead of editing each one (a new version,
-- an edit history row) to clear the link. The book is part of the key, so a link can't block another book's day.
create unique index if not exists transactions_recurring_due_key on transactions (book_id, recurring_id, due_on);
grant insert (recurring_id, due_on) on transactions to app_user;

create or replace function recurring_dates(p_start date, p_every int, p_unit text, p_end date, p_from date, p_to date)
returns setof date
language sql immutable set search_path = pg_catalog, public, pg_temp as $$
  with s as (
    select p_unit in ('day', 'week') as by_day,
           p_every * case p_unit when 'week' then 7 when 'year' then 12 else 1 end as step,
           extract(year from p_from) * 12 + extract(month from p_from) - extract(year from p_start) * 12 - extract(month from p_start) as m_lo,
           extract(year from p_to) * 12 + extract(month from p_to) - extract(year from p_start) * 12 - extract(month from p_start) as m_hi
  ), r as (
    select by_day, step,
           case when by_day then (p_from - p_start)::numeric else m_lo end as lo,
           case when by_day then (p_to - p_start)::numeric else m_hi end as hi
      from s
  )
  select x.d
    from r, generate_series(greatest(0, floor(r.lo / r.step)::int - 1), ceil(r.hi / r.step)::int + 1) n,
         lateral (select case when r.by_day then p_start + n * r.step
                              else (p_start + make_interval(months => n * r.step))::date end as d) x
   where x.d between greatest(p_start, p_from) and least(p_to, coalesce(p_end, p_to))
   order by x.d
$$;
revoke execute on function recurring_dates(date, int, text, date, date, date) from public;
grant execute on function recurring_dates(date, int, text, date, date, date) to app_user;

-- Adds an automatic item's due days up to today in its book's timezone, at most a year back, as the user who asked
-- (the job: the item's creator). Pauses it instead when its book or an account is archived, or its creator is no
-- longer an owner or editor of the book.
create or replace function add_due_recurring_item(p_item uuid) returns int
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare
  r recurring;
  today date;
  d date;
  t_id uuid;
  by_user uuid;
  n int := 0;
begin
  select * into r from recurring where id = p_item and mode = 'auto' and paused_at is null for update;
  if not found then
    return 0;
  end if;
  select (now() at time zone b.timezone)::date into today from books b where b.id = r.book_id;
  if exists (select 1 from books b where b.id = r.book_id and b.archived_at is not null)
     or exists (select 1 from accounts a where a.id in (r.account_id, r.to_account_id) and a.archived_at is not null) then
    update recurring set paused_at = now(), paused_reason = 'archived' where id = r.id;
    return 0;
  end if;
  if not exists (select 1 from book_members m join users u on u.id = m.user_id
                  where m.book_id = r.book_id and m.user_id = r.created_by and m.accepted_at is not null
                    and m.role in ('owner', 'editor') and u.deletion_requested_at is null) then
    update recurring set paused_at = now(), paused_reason = 'creator_left' where id = r.id;
    return 0;
  end if;
  if r.type = 'transfer' and (select currency from accounts where id = r.account_id)
                             <> (select currency from accounts where id = r.to_account_id) then
    raise exception 'transfer_currency: a recurring transfer is between two accounts in one currency';
  end if;
  by_user := coalesce(current_app_user(), r.created_by);
  for d in select x from recurring_dates(r.starts_on, r.every, r.unit, r.ends_on,
                                         greatest(coalesce((select through + 1 from recurring_added where recurring_id = r.id),
                                                           r.starts_on), today - 366), today) x loop
    continue when exists (select 1 from recurring_skips s where s.recurring_id = r.id and s.due_on = d);
    t_id := gen_random_uuid();
    insert into transactions (id, book_id, type, occurred_on, counted_on, category_id, payee, note,
                              created_by, modified_by, recurring_id, due_on)
    values (t_id, r.book_id, r.type, d,
            case when r.count_next_month then (date_trunc('month', d::timestamp) + interval '1 month')::date end,
            r.category_id, r.payee, r.note, by_user, by_user, r.id, d)
    on conflict (book_id, recurring_id, due_on) do nothing;
    if found then
      insert into entries (book_id, transaction_id, account_id, amount)
      select r.book_id, t_id, x.account_id, x.amount
        from (values (r.account_id, case when r.type = 'income' then r.amount else -r.amount end),
                     (r.to_account_id, r.amount)) x (account_id, amount)
       where x.account_id is not null;
      perform check_transaction_shape(t_id);
      n := n + 1;
    end if;
  end loop;
  if today >= r.starts_on then
    insert into recurring_added (recurring_id, through) values (r.id, today)
    on conflict (recurring_id) do update set through = greatest(recurring_added.through, excluded.through);
  end if;
  return n;
end $$;
revoke execute on function add_due_recurring_item(uuid) from public;

-- The daily job. An item that fails (its category switched to the transfer kind since, say) is paused with the
-- reason 'failed' and the others still run; one that only met a lock or a deadlock waits for the next run.
create or replace function add_due_recurring() returns int
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare
  item uuid;
  n int := 0;
begin
  for item in select id from recurring where mode = 'auto' and paused_at is null order by book_id, id loop
    begin
      n := n + add_due_recurring_item(item);
    exception
      when sqlstate '40001' or sqlstate '40P01' or sqlstate '55P03' then
        null;
      when others then
        raise warning 'recurring item % paused: %', item, sqlerrm;
        update recurring set paused_at = now(), paused_reason = 'failed' where id = item and paused_at is null;
    end;
  end loop;
  return n;
end $$;
revoke execute on function add_due_recurring() from public;

create or replace function add_due_recurring_for(p_item uuid) returns int
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  if not coalesce((select can_write_book(book_id) from recurring where id = p_item), false) then
    raise exception 'not_found: no recurring item with this id in a book you can change';
  end if;
  return add_due_recurring_item(p_item);
end $$;
revoke execute on function add_due_recurring_for(uuid) from public;
grant execute on function add_due_recurring_for(uuid) to app_user;

-- Resumed, or switched from a reminder to automatic, an item adds days from today on: not the ones it missed.
create or replace function recurring_from_today() returns trigger
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare
  yesterday date := (select (now() at time zone timezone)::date - 1 from books where id = new.book_id);
begin
  if (old.paused_at is not null and new.paused_at is null and new.mode = 'auto')
     or (old.mode = 'remind' and new.mode = 'auto' and new.paused_at is null) then
    insert into recurring_added (recurring_id, through) values (new.id, yesterday)
    on conflict (recurring_id) do update set through = greatest(recurring_added.through, excluded.through);
  end if;
  return null;
end $$;
revoke execute on function recurring_from_today() from public;
drop trigger if exists recurring_from_today on recurring;
create trigger recurring_from_today after update of paused_at, mode on recurring
  for each row execute function recurring_from_today();

-- An account or category a recurring item uses keeps what the item relies on, as it does once transactions use it.
create or replace function account_currency() returns trigger
language plpgsql set search_path = pg_catalog, public, pg_temp as $$
begin
  if tg_op = 'INSERT' and new.currency is null then
    select base_currency into new.currency from books where id = new.book_id;
  elsif tg_op = 'UPDATE' and new.currency is distinct from old.currency
        and (exists (select 1 from entries where account_id = old.id)
             or exists (select 1 from recurring where old.id in (account_id, to_account_id))) then
    raise exception 'currency_locked: account % already has transactions; its currency can''t change', old.id;
  end if;
  return new;
end $$;

create or replace function category_kind_locked() returns trigger
language plpgsql set search_path = pg_catalog, public, pg_temp as $$
begin
  if (new.kind = 'transfer') <> (old.kind = 'transfer')
     and (exists (select 1 from transactions where category_id = old.id)
          or exists (select 1 from recurring where category_id = old.id)) then
    raise exception 'category_kind: category % is used by transactions; it can''t switch to or from the transfer kind', old.id;
  end if;
  return new;
end $$;

do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'recurring_runner') then
    create role recurring_runner nologin;
  end if;
end $$;
grant usage on schema public to recurring_runner;
-- The transactions it adds are checked again at commit, by a trigger that runs as the job's login.
grant execute on function add_due_recurring(), check_transaction_shape(uuid) to recurring_runner;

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
                            note, created_by, created_at, version, recurring_id, due_on)
  values (p_txn, p_book, (s->>'type')::txn_type, (s->>'occurred_on')::date, (s->>'posted_on')::date, (s->>'counted_on')::date,
          coalesce((s->>'occurred_time')::time, '00:00'),
          (select c.id from categories c                -- a category deleted or changed since is left off
            where c.id = (s->>'category_id')::uuid and c.book_id = p_book and (c.kind = 'transfer') = (s->>'type' = 'transfer')),
          s->>'payee', s->>'note',
          (select id from users where id = (s->>'created_by')::uuid), (s->>'created_at')::timestamptz, gone.version + 1,
          (select id from recurring where id = (s->>'recurring_id')::uuid and book_id = p_book), (s->>'due_on')::date)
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
grant execute on function restore_transaction(uuid, uuid) to app_user;
