insert into usage_features (name, from_client) values ('recurring', false), ('recurring_pay', false)
on conflict (name) do nothing;
