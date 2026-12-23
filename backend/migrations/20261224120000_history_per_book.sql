-- Transaction ids come from clients, so two books can use one. Each book keeps its own history of it.
alter table transaction_history drop constraint if exists transaction_history_transaction_id_version_action_key;
alter table transaction_history drop constraint if exists transaction_history_book_txn_version_action_key;
alter table transaction_history add constraint transaction_history_book_txn_version_action_key
  unique (book_id, transaction_id, version, action);

-- Saves what's there now for a transaction whose history went missing. Versions deleted before this can't be rebuilt.
insert into transaction_history (book_id, transaction_id, version, action, snapshot, changed_by, changed_at)
select t.book_id, t.id, t.version, case when t.version = 1 then 'created' else 'edited' end,
       to_jsonb(t) || jsonb_build_object('entries',
         (select coalesce(jsonb_agg(jsonb_build_object('account_id', e.account_id, 'amount', e.amount,
                                                       'currency', a.currency) order by e.amount), '[]'::jsonb)
            from entries e join accounts a on a.id = e.account_id where e.transaction_id = t.id)),
       t.modified_by, t.modified_at
  from transactions t
 where not exists (select 1 from transaction_history h where h.book_id = t.book_id and h.transaction_id = t.id
                      and h.version = t.version and h.action <> 'deleted')
on conflict do nothing;
