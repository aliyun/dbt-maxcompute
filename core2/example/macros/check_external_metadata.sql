{% macro check_external_metadata() %}
  {% set project = var('source_project') %}
  {% set namespace = var('source_schema') %}
  {% set identifier = var('source_table') %}
  {% set scope = api.Relation.create(database=project, schema=namespace) %}
  {% set tables = adapter.list_relations_without_caching(scope) %}
  {% set found = [] %}
  {% for table in tables %}
    {% if table.identifier == identifier and table.database == project and table.schema == namespace %}
      {% do found.append(table) %}
    {% endif %}
  {% endfor %}
  {% if found | length != 1 or found[0].type != 'external' %}
    {{ exceptions.raise_compiler_error('Expected one external relation in the requested project') }}
  {% endif %}
  {% set columns = adapter.get_columns_in_relation(found[0]) | map(attribute='name') | list %}
  {% if var('value_column') not in columns or (var('partition_column', '') and var('partition_column') not in columns) %}
    {{ exceptions.raise_compiler_error('Missing sample or partition column') }}
  {% endif %}
  {{ log('External metadata verified', info=true) }}
{% endmacro %}
