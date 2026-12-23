-- Transaction ids come from clients, so two books can use one. Each book keeps its own history of it.
alter table transaction_history drop constraint if exists transaction_history_transaction_id_version_action_key;
alter table transaction_history drop constraint if exists transaction_history_book_txn_version_action_key;
alter table transaction_history add constraint transaction_history_book_txn_version_action_key
  unique (book_id, transaction_id, version, action);
