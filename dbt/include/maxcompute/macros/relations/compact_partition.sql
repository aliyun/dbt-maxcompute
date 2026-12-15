{% macro compact_partition(relation, partition_value=none) %}
    {% if execute and partition_value is not none %}
        {% do adapter.compact_partition(relation, partition_value) %}
    {% endif %}
    {{ return('') }}
{% endmacro %}
