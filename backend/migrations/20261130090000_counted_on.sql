-- An expense, refund or income can count in the month after its date: the months of the Overview and of monthly,
-- quarterly and yearly budgets use counted_on, while balances, rates, daily and weekly budgets keep its date.
alter table transactions add column if not exists counted_on date;
alter table transactions drop constraint if exists transactions_counted_on_check;
alter table transactions add constraint transactions_counted_on_check
  check (counted_on is null or (type in ('expense', 'refund', 'income')
                                and counted_on = (date_trunc('month', occurred_on::timestamp) + interval '1 month')::date));
grant insert (counted_on), update (counted_on) on transactions to app_user;

insert into usage_features (name, from_client) values ('next_month', false) on conflict do nothing;

create or replace view book_txn_amounts with (security_invoker = true) as
select t.id as transaction_id, t.book_id, t.type, t.occurred_on,
       date_trunc('month', coalesce(t.counted_on, t.occurred_on)::timestamp)::date as month,
       t.category_id, e.amount, a.currency,
       convert_minor(t.book_id, e.amount, a.currency, b.base_currency, t.occurred_on) as base_amount,
       coalesce(t.counted_on, t.occurred_on) as counts_on
  from transactions t
  join entries e  on e.transaction_id = t.id
  join accounts a on a.id = e.account_id
  join books b    on b.id = t.book_id
 where t.type in ('expense', 'refund', 'income');

create or replace view budget_progress with (security_invoker = true) as
with b as (
  select bu.*, (now() at time zone bk.timezone)::date as today
    from budgets bu join books bk on bk.id = bu.book_id
), p as (
  select b.*,
         date_trunc(case b.period when 'daily' then 'day' when 'weekly' then 'week'
                                  when 'monthly' then 'month' when 'quarterly' then 'quarter'
                                  else 'year' end, b.today::timestamp)::date as period_start
    from b
   where b.starts_on <= b.today and (b.ends_on is null or b.ends_on >= b.today)
), q as (
  select p.*,
         (period_start + case period when 'daily' then interval '1 day' when 'weekly' then interval '1 week'
                                     when 'monthly' then interval '1 month' when 'quarterly' then interval '3 months'
                                     else interval '1 year' end)::date - 1 as period_end
    from p
)
select q.id as budget_id, q.book_id, q.category_id, c.name as category, q.period,
       q.period_start, q.period_end, q.amount as budget,
       coalesce(s.spent, 0)::bigint as spent,
       (q.amount - coalesce(s.spent, 0))::bigint as remaining,
       round(100.0 * coalesce(s.spent, 0) / q.amount, 1) as percent_used,
       coalesce(s.not_converted, 0) as not_converted,
       q.excluded_category_ids
  from q
  left join categories c on c.id = q.category_id
  left join lateral (
    select -sum(x.base_amount) as spent,
           count(*) filter (where x.base_amount is null) as not_converted
      from book_txn_amounts x
     where x.book_id = q.book_id
       and x.type in ('expense', 'refund')
       and x.occurred_on between greatest(q.period_start, q.starts_on) - 31 and q.period_end
       and case when q.period in ('daily', 'weekly') then x.occurred_on else x.counts_on end
           between greatest(q.period_start, q.starts_on) and q.period_end
       and case when q.category_id is null
                then not exists (select 1 from category_ancestors ca
                                  where ca.category_id = x.category_id and ca.ancestor_id = any (q.excluded_category_ids))
                else exists (select 1 from category_ancestors ca
                              where ca.category_id = x.category_id and ca.ancestor_id = q.category_id) end
  ) s on true
 where q.category_id is null or c.archived_at is null;   -- archiving a category hides its own budgets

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

  insert into transactions (id, book_id, type, occurred_on, posted_on, counted_on, occurred_time, category_id, payee,
                            note, created_by, created_at, version)
  values (p_txn, p_book, (s->>'type')::txn_type, (s->>'occurred_on')::date, (s->>'posted_on')::date, (s->>'counted_on')::date,
          coalesce((s->>'occurred_time')::time, '00:00'),
          (select c.id from categories c                -- a category deleted or changed since is left off
            where c.id = (s->>'category_id')::uuid and c.book_id = p_book and (c.kind = 'transfer') = (s->>'type' = 'transfer')),
          s->>'payee', s->>'note',
          (select id from users where id = (s->>'created_by')::uuid), (s->>'created_at')::timestamptz, gone.version + 1)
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
