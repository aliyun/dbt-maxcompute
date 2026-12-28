{{ config(materialized=('ephemeral' if var('read_only', true) else 'table'), alias=var('probe_prefix') ~ '_external_orders') }}

select count(*) as observed, count(k) as populated
from (
  select {{ adapter.quote(var('value_column')) }} as k
  from {{ source('raw', 'sample') }}
  where {{ adapter.quote(var('value_column')) }} is not null
  {% if var('partition_column', '') %}
    and {{ adapter.quote(var('partition_column')) }} = '{{ var("partition_value") | replace("'", "''") }}'
  {% endif %}
  limit 3
) as s
