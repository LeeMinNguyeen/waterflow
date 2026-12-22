-- (select ...) makes Postgres run a check once per query instead of once per row.
create or replace function my_readable_books() returns uuid[]
language sql stable security definer set search_path = pg_catalog, public, pg_temp as $$
  select coalesce(array_agg(m.book_id), '{}') from book_members m
    join users u on u.id = m.user_id
   where m.user_id = current_app_user() and m.accepted_at is not null
     and u.deletion_requested_at is null
$$;
grant execute on function my_readable_books() to app_user;

alter policy members_read on books using (id = any ((select my_readable_books())::uuid[]));
alter policy members_read on accounts using (book_id = any ((select my_readable_books())::uuid[]));
alter policy members_read on book_fx_rates using (book_id = any ((select my_readable_books())::uuid[]));
alter policy members_read on budgets using (book_id = any ((select my_readable_books())::uuid[]));
alter policy members_read on categories using (book_id = any ((select my_readable_books())::uuid[]));
alter policy members_read on contacts using (book_id = any ((select my_readable_books())::uuid[]));
alter policy members_read on entries using (book_id = any ((select my_readable_books())::uuid[]));
alter policy members_read on installment_plans using (book_id = any ((select my_readable_books())::uuid[]));
alter policy members_read on recurring using (book_id = any ((select my_readable_books())::uuid[]));
alter policy members_read on recurring_skips using (book_id = any ((select my_readable_books())::uuid[]));
alter policy members_read on transaction_history using (book_id = any ((select my_readable_books())::uuid[]));
alter policy members_read on transactions using (book_id = any ((select my_readable_books())::uuid[]));

create or replace view book_people with (security_barrier = true) as
with seen as (
  select book_id, user_id from book_members
  union select book_id, invited_by from book_members where invited_by is not null
  union select book_id, created_by from transactions where created_by is not null
  union select book_id, modified_by from transactions where modified_by is not null
  union select book_id, changed_by from transaction_history where changed_by is not null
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

create or replace function convert_minor_across(p_book uuid, p_amount bigint, p_from char(3), p_to char(3), p_on date)
returns bigint
language sql stable as $$
  select round(p_amount * book_rate(p_book, p_from, p_to, p_on)
               * power(10::numeric, ct.minor_unit - cf.minor_unit))::bigint
    from currencies cf, currencies ct
   where cf.code = p_from and ct.code = p_to
$$;
grant execute on function convert_minor_across(uuid, bigint, char, char, date) to app_user;

-- A single expression, so Postgres inlines it and an amount already in the right currency costs nothing.
create or replace function convert_minor(p_book uuid, p_amount bigint, p_from char(3), p_to char(3), p_on date)
returns bigint
language sql stable as $$
  select case when p_from = p_to then p_amount else convert_minor_across(p_book, p_amount, p_from, p_to, p_on) end
$$;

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
    select array(select ca.category_id from category_ancestors ca where ca.ancestor_id = q.category_id) as within,
           array(select ca.category_id from category_ancestors ca where ca.ancestor_id = any (q.excluded_category_ids)) as left_out
  ) k on true
  left join lateral (
    select -sum(x.base_amount) as spent,
           count(*) filter (where x.base_amount is null) as not_converted
      from book_txn_amounts x
     where x.book_id = q.book_id
       and x.type in ('expense', 'refund')
       and x.occurred_on between greatest(q.period_start, q.starts_on) - 31 and q.period_end
       and case when q.period in ('daily', 'weekly') then x.occurred_on else x.counts_on end
           between greatest(q.period_start, q.starts_on) and q.period_end
       and case when q.category_id is null then x.category_id is null or not x.category_id = any (k.left_out)
                else x.category_id = any (k.within) end
  ) s on true
 where q.category_id is null or c.archived_at is null;
