{% macro compact_table(relation, enabled=true, max_partition_count=none) %}
    {% if execute and enabled %}
        {% do adapter.compact_table(relation, max_partition_count) %}
    {% endif %}
    {{ return('') }}
{% endmacro %}
