-- The Assistant test bench's login (assistant_eval.py). Run once, as the database's owner, on a DEVELOPMENT database
-- only, again after a migration adds something the tools read; then give it a password with \password waterflow_bench.
-- On the app's data it can only SELECT, row-level security still applies (no policy names a role), and it has no
-- sign-in data. Postgres still lets any login make temporary tables and large objects.
-- The schema waterflow_bench marks the database as one the bench may use.
do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'waterflow_bench') then
    create role waterflow_bench login noinherit connection limit 5;
  end if;
end $$;
alter role waterflow_bench set default_transaction_read_only = on;
alter role waterflow_bench set statement_timeout = '15s';

create schema if not exists waterflow_bench;
grant usage on schema waterflow_bench, public to waterflow_bench;
grant select (id, username, display_name, timezone, language, created_at) on users to waterflow_bench;
grant select on books, book_members, accounts, contacts, categories, transactions, entries, budgets, recurring,
  recurring_skips, installment_plans, account_pins, recurring_added,
  currencies, fx_rates, book_fx_rates, account_balances, contact_balances,
  book_member_list, book_balances_converted, book_net_worth, book_txn_amounts, book_monthly_cashflow,
  book_monthly_category_spend, book_people, category_ancestors, budget_progress to waterflow_bench;
grant select (book_id, transaction_id, action) on transaction_history to waterflow_bench;
grant execute on function current_app_user(), can_read_book(uuid), can_write_book(uuid), is_book_owner(uuid),
  shares_a_book_with(uuid), my_readable_books(), my_book_role(uuid), find_user_by_username(text), book_ai_on(uuid),
  book_rate(uuid, char, char, date),
  convert_minor(uuid, bigint, char, char, date),
  convert_minor_across(uuid, bigint, char, char, date), recurring_dates(date, int, text, date, date, date) to waterflow_bench;
