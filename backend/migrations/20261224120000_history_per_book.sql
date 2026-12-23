-- Transaction ids come from clients, so two books can use one. Each book keeps its own history of it.
alter table transaction_history drop constraint if exists transaction_history_transaction_id_version_action_key;
alter table transaction_history drop constraint if exists transaction_history_book_txn_version_action_key;
alter table transaction_history add constraint transaction_history_book_txn_version_action_key
  unique (book_id, transaction_id, version, action);

-- An id used again after its transaction was deleted carries the numbering on: at version 1 its history would
-- collide with the old rows and be dropped, and a restore would bring the old amounts back.
create or replace function continue_transaction_version() returns trigger
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  if new.version = 1 then
    new.version := 1 + coalesce((select max(version) from transaction_history
                                  where book_id = new.book_id and transaction_id = new.id), 0);
  -- Otherwise it's a restore. It takes the highest-numbered deletion in the history: if a later one happened, that
  -- row is an older transaction with this id.
  elsif exists (select 1 from audit_log a
                 where a.book_id = new.book_id and a.table_name = 'transactions' and a.action = 'DELETE'
                   and a.row_id = new.id::text
                   and a.at > (select changed_at from transaction_history
                                where book_id = new.book_id and transaction_id = new.id and action = 'deleted'
                                order by version desc, id desc limit 1)) then
    raise exception 'not_found: the last deleted transaction with this id has no saved version';
  end if;
  return new;
end $$;
drop trigger if exists transactions_continue_version on transactions;
create trigger transactions_continue_version before insert on transactions
  for each row execute function continue_transaction_version();

create or replace function record_transaction_history() returns trigger
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
declare
  t transactions;
begin
  if tg_op = 'DELETE' then
    -- The whole book is being deleted: nothing to keep.
    if not exists (select 1 from books where id = old.book_id) then return null; end if;
    insert into transaction_history (book_id, transaction_id, version, action, snapshot, changed_by)
    values (old.book_id, old.id, old.version, 'deleted', to_jsonb(old), current_app_user())
    on conflict do nothing;
    return null;
  end if;

  -- Deferred to commit: read the row as finally saved, with its entries.
  select * into t from transactions where id = new.id;
  if not found then return null; end if;   -- created and deleted in the same DB transaction
  insert into transaction_history (book_id, transaction_id, version, action, snapshot, changed_by)
  values (t.book_id, t.id, t.version,
          -- Only restore_transaction() inserts a row with an earlier creation time.
          case when tg_op = 'INSERT' and t.created_at <> now() then 'restored'
               when t.modified_at = t.created_at then 'created' else 'edited' end,
          to_jsonb(t) || jsonb_build_object('entries',
            (select coalesce(jsonb_agg(jsonb_build_object('account_id', e.account_id, 'amount', e.amount,
                                                          'currency', a.currency)
                                       order by e.amount), '[]'::jsonb)
               from entries e join accounts a on a.id = e.account_id where e.transaction_id = t.id)),
          t.modified_by)
  on conflict do nothing;                  -- one snapshot per version
  return null;
end $$;

-- Transactions saved on an id used before in the same book: move them past the earlier numbers.
alter table transactions disable trigger transactions_version, disable trigger transactions_history;
update transactions t set version = m.top + 1
  from (select book_id, transaction_id, max(version) as top, max(version) filter (where action = 'deleted') as gone
          from transaction_history group by book_id, transaction_id) m
 where m.book_id = t.book_id and m.transaction_id = t.id and m.top >= t.version
   and (m.gone >= t.version or not exists (
          select 1 from transaction_history h where h.book_id = t.book_id and h.transaction_id = t.id
             and h.version = t.version and h.action <> 'deleted'
             and (h.snapshot->>'created_at')::timestamptz = t.created_at));
set constraints all immediate;
alter table transactions enable trigger transactions_version, enable trigger transactions_history;

-- Saves what's there now for a transaction whose current version has no history. Versions deleted earlier can't be
-- rebuilt.
insert into transaction_history (book_id, transaction_id, version, action, snapshot, changed_by, changed_at)
select t.book_id, t.id, t.version, case when t.modified_at = t.created_at then 'created' else 'edited' end,
       to_jsonb(t) || jsonb_build_object('entries',
         (select coalesce(jsonb_agg(jsonb_build_object('account_id', e.account_id, 'amount', e.amount,
                                                       'currency', a.currency) order by e.amount), '[]'::jsonb)
            from entries e join accounts a on a.id = e.account_id where e.transaction_id = t.id)),
       t.modified_by, t.modified_at
  from transactions t
 where not exists (select 1 from transaction_history h where h.book_id = t.book_id and h.transaction_id = t.id
                      and h.version = t.version and h.action <> 'deleted')
on conflict do nothing;
