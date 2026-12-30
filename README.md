<p align="left">
  <img src="https://raw.githubusercontent.com/aliyun/dbt-maxcompute/master/icon_MaxCompute.svg" alt="MaxCompute logo" width="300" height="150" style="margin-right: 100px;"/>
  <img src="https://raw.githubusercontent.com/dbt-labs/dbt/ec7dee39f793aa4f7dd3dae37282cc87664813e4/etc/dbt-logo-full.svg" alt="dbt logo" width="300" height="150"/>
</p>

# dbt-maxcompute
[![PyPI version](https://img.shields.io/pypi/v/dbt-maxcompute.svg?style=flat-square)](https://pypi.python.org/pypi/dbt-maxcompute)
[![License](https://img.shields.io/pypi/l/pyodps.svg?style=flat-square)](https://github.com/aliyun/dbt-maxcompute/blob/master/License)
<a href="https://github.com/aliyun/dbt-maxcompute/actions/workflows/main.yml">
<img src="https://github.com/aliyun/dbt-maxcompute/actions/workflows/main.yml/badge.svg?event=push" alt="Unit Tests Badge"/>
</a>

Welcome to the **dbt-maxCompute** repository! This project aims to extend the capabilities of **dbt** (data build tool)
for users of Alibaba MaxCompute, a cutting-edge data processing platform.

For the [dbt Core 2.0.15 CLI preview and DLF/Paimon example](core2/README.md), use `pip install dbt-maxcompute==2.0.0a1` in a new virtual environment. Keep dbt 1.x in its own environment.

## What is dbt?

**[dbt](https://www.getdbt.com/)** empowers data analysts and engineers to transform their data using software
engineering best practices. It serves as the **T** in the ELT (Extract, Load, Transform) process, allowing users to
organize, cleanse, denormalize, filter, rename, and pre-aggregate raw data, making it analysis-ready.

## About MaxCompute

MaxCompute is Alibaba Group's cloud data warehouse and big data processing platform, supporting massive data storage and
computation, widely used for data analysis and business intelligence. With MaxCompute, users can efficiently manage and
analyze large volumes of data and gain real-time business insights.

This repository contains the foundational code for the **dbt-maxcompute** adapter plugin. For guidance on developing the
adapter, please refer to the [official documentation](https://docs.getdbt.com/docs/contributing/building-a-new-adapter).

### Adapter Versioning

This adapter follows [semantic versioning](https://semver.org/). **dbt-maxcompute
1.12.0 adds verified compatibility with dbt Core 1.12**, while retaining support
for the tested dbt Core 1.11 combinations (minimum 1.11.2). The exact versions
and feature boundaries are documented in the
[Core compatibility guide](docs/dbt-core-compatibility.md). Individual capabilities
can have a narrower maturity level than the adapter package:

| Capability | Status | Intended use |
|---|---|---|
| SQL models and established materializations | Generally Available | Production |
| MaxFrame Python models | Generally Available | Production within the documented supported scope |
| Python scalar and aggregate UDFs | Generally Available | Production within the documented supported scope |

MaxFrame Python models and Python scalar/aggregate UDFs are Generally Available
starting with `1.11.3`. Their guides retain the supported scope and known
limitations, including remote MaxFrame DAG cancellation.

## Getting Started

### Install the plugin

Use the standard adapter installation for SQL models and commands such as `dbt run`,
`dbt test`, and `dbt build`.

```bash
conda create --name dbt-maxcompute-example python=3.11
conda activate dbt-maxcompute-example

python -m pip install "dbt-maxcompute==1.12.0" "dbt-core==1.12.6"
```

To run Python models on MaxFrame, install the optional MaxFrame runtime. Python
3.11 is the baseline for MaxFrame custom UDF workloads.

```bash
python -m pip install "dbt-maxcompute[maxframe]==1.12.0" "dbt-core==1.12.6"
```

MaxFrame 2.x requires NumPy 1.x, so this extra selects PyArrow below 26. PyArrow 26
requires NumPy 2 at import time; installing it alongside MaxFrame can make `dbt seed`
report that PyArrow is missing even though it is installed.

For an existing preview environment affected by this problem, upgrade to the
release that includes the dependency guard:

```bash
python -m pip install --upgrade "dbt-maxcompute[maxframe]==1.12.0"
```

### Configure the dbt profile

1. Create a file in the ~/.dbt/ directory named profiles.yml.
2. Copy the following and paste into the new profiles.yml file. Make sure you update the values where noted.

```yaml
jaffle_shop: # this needs to match the profile in your dbt_project.yml file
  target: dev
  outputs:
    dev:
      type: maxcompute
      project: dbt-example # Replace this with your project name
      schema: default # Replace this with schema name, e.g. dbt_bilbo
      endpoint: http://service.cn-shanghai.maxcompute.aliyun.com/api # Replace this with your maxcompute endpoint
      # catalog_endpoint: https://catalog.example.com  # Optional CatalogAPI override for this target
      auth_type: access_key
      access_key_id: XXX # Replace this with your accessId(ak)
      access_key_secret: XXX # Replace this with your accessKey(sk)
```

MaxCompute profiles accept the following fields.

| **Field**           | **Description**                                                                                             | **Default Value**                     |
|---------------------|-------------------------------------------------------------------------------------------------------------|---------------------------------------|
| `type`              | The type of database connection. Must be set to `"maxcompute"` for MaxCompute connections.                  | `"maxcompute"`                        |
| `project`           | The name of your MaxCompute project.                                                                        | **Required (no default)**             |
| `endpoint`          | The endpoint URL used to connect to MaxCompute.                                                             | **Required (no default)**             |
| `schema`            | The namespace schema that the models will use in MaxCompute.                                                | **Required (no default)**             |
| `auth_type`         | Authentication method for accessing MaxCompute.                                                             | `"access_key"`                        |
| `access_key_id`     | Access ID used for authentication.                                                                          | **Required if using access key auth** |
| `access_key_secret` | Access Key Secret used for authentication.                                                                  | **Required if using access key auth** |
| `timezone`          | The Timezone used for MaxCompute.                                                                           | `"GMT"`                               |
| `tunnel_endpoint`   | The tunnel endpoint URL used to fetch result from MaxCompute.                                               | **Auto detected by endpoint**         |
| `catalog_endpoint` | Override the PyODPS CatalogAPI base URL for this target, for example when a VPC cannot reach the discovered address. This leaves `endpoint` and `tunnel_endpoint` unchanged. | PyODPS checks `options.catalog.endpoint`, then `ODPS_CATALOG_ENDPOINT`, then auto-discovery. |
| `idempotent_submission` | Retry interrupted offline SQL submissions with the same MaxCompute Job Guid. Disable for targets without server-side deduplication. | `true` |
| `execution_mode`    | SQL execution engine. `"offline"` uses the standard batch engine; `"maxqa"` routes queries through MaxQA (MCQA V2) for interactive acceleration. | `"offline"` |
| `quota_name`        | Interactive quota group name for MaxQA. When omitted, the server returns a default connection (if available). | -                                     |
| `maxqa_fallback`    | Enable server-side fallback to offline when MaxQA cannot handle a query (e.g. DDL).                         | `true`                                |
| `maxqa_fallback_quota` | Offline quota group name used for fallback. When omitted, the server uses the project default.           | -                                     |
| `catalog_strict_metadata` | Fail catalog generation when a listed relation stays unreadable after metadata retries, instead of skipping it with a warning. | `false` |
| `catalog_comments` | Use CatalogAPI for supported table and column comment updates. The initial table read uses one attempt with up to 3 seconds for connection and 5 seconds for socket reads. After a connection error or timeout, subsequent comment updates to that endpoint use SQL for the rest of the dbt invocation. Set to `false` to use SQL from the start. | `true` |
| `submission_method` | Default Python model submission method. The supported value is `maxframe`. | `maxframe` |
| `maxframe_quota_name` | Optional quota used by MaxFrame sessions. | Project default |
| `maxframe_retries` | Number of new-session retries for transient MaxFrame DAG transport failures. | `2` |
| `maxframe_python_version_check` | Custom-UDF CP311 compatibility policy: `warn`, `error`, or `off`. It does not affect installation. | `warn` |
| `maxframe_pythonpack_production` | Reuse successful PythonPack builds from MaxFrame's production cache. | `true` |
| Other auth options  | Alternative authentication methods such as STS. See [Authentication Configuration](docs/authentication.md). | **Varies by auth type**               |

> **Note**: Fields marked with "Required" must be explicitly specified in your configuration.

### Recovering from interrupted offline SQL requests

Offline SQL submissions use MaxCompute Job Guid deduplication by default.
For an endpoint without this capability, set `idempotent_submission: false`
in the target in `profiles.yml`. To check support, use PyODPS `run_sql` twice
with the same read-only query and the same fresh `unique_identifier_id`.
Verify that both calls return the same instance ID before using writes.

The adapter assigns one Guid per logical submission. On transient connection
errors, lost responses or pending deduplication (`ODPS-0424140`), it can
retry up to four times with the same Guid. Backoff starts at 1, 2, 4 and 8
seconds respectively, or the server's `Retry-After` in seconds if longer,
plus up to 250 ms of jitter. The adapter starts no further retries after 60
seconds. This window does not limit the running time of an accepted job.
Once the instance ID is available, waiting and opening a result reader each
allow one extra attempt on that instance. The adapter never rewinds a partially
consumed result. Project and table metadata reloads allow one additional
attempt after SDK retries, independently of this setting.

SQL errors propagate without resubmission. The one adapter exception is a
single offline `MERGE INTO` with a recognized commit conflict and a confirmed
aborted instance. It may start a new job with a fresh Guid, up to ten jobs
including the first. `SET dbt.retry=false;` disables adapter SQL retries
for that statement. MaxQA, Python models and direct SDK calls outside the SQL
cursor do not use this Guid retry mechanism. Separate statements and dbt runs
do not share a Guid. Check job history and target partitions before rerunning
a model after retries are exhausted.

### Run your dbt models

If you are new to DBT, we have prepared a [Tutorial document](docs/Tutorial.md) for your reference. Of course, you can also access the
official documentation provided by DBT (but some additional adaptations may be required for MaxCompute)

### Configure Your dbt Models

You can customize dbt materialization behavior through model configurations. For general dbt configuration reference,
see the official documentation: [dbt Model Configs](https://docs.getdbt.com/reference/model-configs).

While dbt core provides native configurations like `materialized` and `sql_header`, this section focuses on
**dbt-maxcompute specific configurations** that control table creation behavior during materialization.

For Append and PK Delta Table creation with SQL `table` and `incremental` models, see
[Delta Table support and configuration (Chinese)](docs/delta-tables.md).

For `materialized='snapshot'`, see [Snapshot support on MaxCompute](docs/snapshot-support.md):
which strategies and target tables hold history, how hard deletes are opted into, and
which config keys the snapshot materialization does not apply.


#### dbt-maxcompute Specific Configurations

| Parameter                  | Type               | Default                | Description                                                                                                                                                                                                                                                                                                                          |
|----------------------------|--------------------|------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| **tblproperties**          | Map[String,String] | -                      | Additional table properties. Example: `{'table.format.version'='2'}` creates an Append2 table.                                                                                                                                                                                                                                       |
| **transactional**          | Boolean            | `false`                | Equivalent to `tblproperties ('transactional' = 'true')`. Indicates whether to create a transactional table.                                                                                                                                                                                                                         |
| **delta**                  | Boolean            | `false`                | Same to **transactional**, additional primary key validation.                                                                                                                                                                                                                                                                        |
| **primary_keys**           | List[String]       | -                      | List of primary key column names (e.g., `['c1']`). Required when `delta=true`.                                                                                                                                                                                                                                                       |
| **delta_table_bucket_num** | Integer            | `16`                   | Equivalent to `tblproperties ('write.bucket.num' = 'xx')`. Controls bucket count for Delta tables.                                                                                                                                                                                                                                   |
| **partition_by**           | Map                | -                      | Defines partitioning strategy with two fields:<br>• `fields`: Comma-separated partition columns<br>• `data_types`: Optional data types (default: `string`). When specifying time types (`date`, `datetime`, `timestamp`), creates auto-partitioned tables.<br>Example: `{"fields": "name,some_date", "data_types": "string,string"}` |
| **lifecycle**              | Integer            | -                      | Table retention period in days (e.g., `30` for 30-day lifecycle).                                                                                                                                                                                                                                                                    |
| **sql_hints**              | Map[String,String] | See below for defaults | SQL hints applied to all queries for optimization or compatibility.                                                                                                                                                                                                                                                                  |
| **expand_column_types**    | String             | `bounded`              | How far an incremental or snapshot run may widen a declared `varchar`/`char` column to fit the incoming values: `bounded` (keep the declared width and report what will be truncated), `widen` (also give the width up to unbounded `string`, which MaxCompute cannot undo), or `off` (never change the target schema). Contract-enforced models are skipped. |

**Default SQL Hints**

MaxCompute supports global SQL hints to control query behavior and optimize performance. The following are the default global hints used by our system:
```yaml
odps.sql.type.system.odps2: "true"
odps.sql.decimal.odps2: "true"
odps.sql.allow.fullscan: "true"
odps.sql.select.output.format: "csv"
odps.sql.submit.mode: "script"
odps.sql.python.version: "cp311"
odps.sql.allow.cartesian: "true"
odps.sql.allow.schema.evolution: "true"
odps.table.append2.enable: "true"
```
You can override these defaults by specifying your own `sql_hints` use model config. Your custom hints will be merged with the defaults — you do not need to repeat the entire list unless you want to change specific values.

### Choose an incremental strategy

The model query controls which rows dbt processes. Built-in incremental
strategies handle the result as a batch of rows, keys, or whole partitions.
By default, `merge` updates matching keys even when their values are unchanged.
Repeating those updates can increase storage and downstream scan bytes.
See [Incremental strategy costs](docs/incremental-strategy-costs.md) before
choosing a strategy or replaying a batch.

#### Update matched rows conditionally

For a native MaxCompute incremental model using `merge` and a `unique_key`,
set `merge_update_condition` (available since `1.12.2b4`) to update matched
rows only when the condition is true. A model that replays order rows can
compare its business columns with MaxCompute's NULL-safe equality operator.

```sql
{{ config(
    materialized='incremental',
    incremental_strategy='merge',
    unique_key='order_id',
    merge_update_condition="""
        NOT (DBT_INTERNAL_SOURCE.amount <=> DBT_INTERNAL_DEST.amount)
        OR NOT (DBT_INTERNAL_SOURCE.status <=> DBT_INTERNAL_DEST.status)
    """
) }}

select * from {{ ref('stg_orders') }}
```

The condition goes in `WHEN MATCHED AND (...)`. New keys still insert, and
`merge_update_columns` and `merge_exclude_columns` still control which columns
are written on update. Include every business field whose changes should
trigger an update. Omitting the condition updates every matched row as
before. The condition applies only when an incremental MERGE runs.

### DLF Paimon models on external projects (EP v2)

This preview covers SQL models on DLF Paimon. See the [DLF Paimon preview guide (中文)](docs/epv2-dlf-paimon.zh-CN.md) for installation, scheduling, and retry behavior.

SQL `table` and `view` models require a new relation name on every run. A table
is populated only after its creation succeeds. The current MaxCompute DLF
Paimon backend rejects `CREATE VIEW` on EP v2.

SQL `incremental` models can add one new static partition per run. Specify all
partition keys in `partition_values` and return the partition columns in the
model query. The adapter writes only the rows for the requested partition.

```sql
{{ config(
    materialized='incremental',
    incremental_strategy='insert_overwrite',
    partition_by={'fields': ['dt', 'region']},
    partition_values={'dt': var('run_date'), 'region': var('region')}
) }}
select order_id, amount, dt, region from {{ ref('stg_orders') }}
```

The adapter rejects an existing partition and disables full refresh and
automatic schema changes on this path. Finish the first write to a new table
before giving other jobs access to write it. The scheduler must allow at most
one writer per complete partition key across dbt and other engines, from the
existence check until the write job reaches a terminal state. Different
partition keys can run in parallel.

### Model Hooks

`pre-hook` and `post-hook` statements run as ordinary MaxCompute SQL jobs.
dbt-maxcompute does not open a transaction across model and hook statements.
The `transaction` flag controls the execution order. `transaction: false`
pre-hooks run first, and `transaction: false` post-hooks run after the adapter
cleans up scratch relations.

```yaml
models:
  my_project:
    pre-hook:
      - sql: "insert into dbt_hook_audit values ('first, outside')"
        transaction: false
      - "insert into dbt_hook_audit values ('then, inside')"
    post-hook:
      - "insert into dbt_hook_audit values ('first, inside')"
      - sql: "insert into dbt_hook_audit values ('last, outside')"
        transaction: false
```

dbt-core's `before_begin()` / `in_transaction()` / `after_commit()` helper macros
produce the same shape and behave the same way here. A hook is only visible to
later statements once its own job finishes -- there is no rollback point, so a
failing model leaves whatever its earlier hooks already wrote.

#### Compact an automatic partition on demand

Use the built-in macro (available since `1.12.2b5`) as a model post-hook. It
reads the partition column name from the target table, including any custom
name on an automatically partitioned table. The target must be transactional
with one partition column. Compaction reads and rewrites data using compute
resources. A failed compaction can fail the dbt run after the model write
has committed. See [when to compact](docs/incremental-strategy-costs.md#compact-affected-partitions).

```sql
{{ config(post_hook="{{ dbt.compact_partition(this, var('compact_partition', none)) }}") }}
```

Pass an existing partition value as a string to run `COMPACT MAJOR` after the
model writes. An omitted or null value skips compaction. Use the actual stored
value for the table's partition granularity.

```bash
dbt run --select core_header --vars '{"compact_partition":"2026-01-01"}'
```

#### Compact a whole transactional table

Add `dbt.compact_table` as a model post-hook to submit `COMPACT MAJOR` after a
successful model run. Set `max_partition_count` to pass the MaxCompute job
setting `odps.merge.max.partition.count`. Omit it to use the service default.

```sql
{{ config(post_hook="{{ dbt.compact_table(this, max_partition_count=200) }}") }}
```

For on-demand maintenance, set `enabled=var('compact_all', false)` and run
the model with `--vars '{"compact_all": true}'` when needed.

### MaxQA (Interactive Query Acceleration)

MaxQA (MCQA V2) is MaxCompute's interactive query acceleration engine. It provides significantly faster execution for suitable workloads — queries that take 30+ seconds in offline mode can often complete in under 5 seconds with MaxQA.

#### Enable MaxQA in your profile

```yaml
my_profile:
  target: dev
  outputs:
    dev:
      type: maxcompute
      project: my_project
      schema: default
      endpoint: http://service.cn-hangzhou.maxcompute.aliyun.com/api
      access_key_id: "{{ env_var('ODPS_ACCESS_ID') }}"
      access_key_secret: "{{ env_var('ODPS_SECRET_ACCESS_KEY') }}"
      execution_mode: maxqa
      quota_name: my_interactive_quota   # optional
```

When `execution_mode` is set to `maxqa`, all SQL is submitted through the MaxQA endpoint. By default, server-side fallback is enabled (`maxqa_fallback: true`), so DDL and complex queries that MaxQA cannot handle are automatically routed to the offline engine.

#### Fallback configuration

| Setting | Behavior |
|---------|----------|
| `maxqa_fallback: true` (default) | Server automatically falls back to offline for unsupported queries |
| `maxqa_fallback: false` | No fallback — unsupported queries will fail |
| `maxqa_fallback_quota: my_offline_quota` | Falls back to a specific offline quota group |

#### Per-model override

You can override the execution mode on individual models using `sql_hints`:

```sql
-- Force a heavy model to use offline, even when the profile default is maxqa
{{ config(
    materialized='table',
    sql_hints={'dbt.execution_mode': 'offline'}
) }}
SELECT ...
```

```sql
-- Use MaxQA for a specific model when the profile default is offline
{{ config(
    materialized='table',
    sql_hints={'dbt.execution_mode': 'maxqa', 'dbt.quota_name': 'my_quota'}
) }}
SELECT ...
```

The `dbt.execution_mode` and `dbt.quota_name` hints are consumed by the adapter and never sent to MaxCompute.


### MaxFrame Python Models

Python models can use MaxFrame DataFrames with the standard dbt `ref`, `source`,
`config`, and `this` objects. The adapter creates an isolated MaxFrame session,
writes to a dbt intermediate table, and then uses the normal table swap flow so
an existing target is not replaced until the MaxFrame job succeeds.

Start with the [MaxFrame Python user guide](docs/maxframe-python-user-guide.md),
then use the [MaxFrame Python Models reference](docs/maxframe-python-models.md)
for complete installation, partitioning, incremental, operations, and
migration details. Run the
[production readiness checklist](docs/maxframe-production-readiness.md) before
promoting a project workload.

```python
def model(dbt, session):
    dbt.config(
        materialized="table",
        submission_method="maxframe",
        timeout=3600,
        lifecycle=7,
    )

    orders = dbt.ref("stg_orders")
    return orders[orders.amount > 0][["order_id", "amount"]]
```

Run it like any other dbt model:

```bash
dbt run --select path:models/my_maxframe_model.py
```

The dbt output includes the MaxFrame session ID and reports whether LogView is
available. Signed LogView URLs are not written to logs or artifacts because
they contain temporary access tokens. Model-level `sql_hints` are forwarded to
MaxFrame, and `maxframe_quota_name` can be set in the model or profile.

Table and incremental materializations support regular MaxCompute partitions.
Both the MaxCompute plural form and the BigQuery-style singular form are
accepted, which makes migrated Python models easier to reuse:

```python
def model(dbt, session):
    dbt.config(
        materialized="incremental",
        incremental_strategy="merge",
        unique_key="order_id",
        partition_by={"field": "ds", "data_type": "string"},
        on_schema_change="sync_all_columns",
    )

    orders = dbt.ref("stg_orders")
    if dbt.is_incremental:
        # Replace this predicate with the project's watermark policy.
        orders = orders[orders["order_id"] > 1_000_000]
    return orders
```

Time columns create MaxCompute automatic partitions. `granularity` and
`generate_column_name` control the generated partition column:

```python
partition_by={
    "field": "event_time",
    "data_type": "timestamp",
    "granularity": "day",
    "generate_column_name": "ds",
}
```

Supported incremental strategies are `merge`, `append`, `delete+insert`,
`insert_overwrite`, `microbatch`, and the opt-in `truncate_insert` for
[whole-table replacement on non-partitioned targets](docs/truncate-insert.md).
Incremental targets are created as
transactional MaxCompute tables because MaxCompute `MERGE` requires that
property. Python microbatch models apply dbt's half-open event-time window to
the returned DataFrame before writing each batch. For what a `microbatch` batch
actually writes - partition scoping, replay, late data, and the profile
`timezone` dependency - see [Microbatch models](docs/microbatch-support.md).

Python table models and Python incremental full refreshes replace the target
after the MaxFrame DAG succeeds and the intermediate table is ready. The
adapter uses bounded retries to remove failed DAG outputs. Automatic-partition
staging tables use lifecycle `1` and are cleaned before reuse and after a
successful run. Transient DAG transport errors are retried in a new MaxFrame
session (`maxframe_retries`, default `2`). The compiled Python model is
re-executed against the new session after its failed staging relation is
cleaned. Successful remote dependency builds use MaxFrame's production
PythonPack cache by default; set `maxframe_pythonpack_production: false` only
when short-lived dependency builds should not be retained.

Current intentional differences from dbt-bigquery Python models:

- `cluster_by` is rejected because MaxCompute partitioning and transactional
  tables do not provide BigQuery's clustering contract.
- Enforced dbt model contracts are rejected for Python models. Schema changes
  on incremental models should use `on_schema_change`.
- `packages` is not installed dynamically into the dbt process. Install
  graph-building dependencies in the dbt runtime. For dependencies used by a
  remote MaxFrame UDF, decorate the function with
  `maxframe.udf.with_python_requirements(...)`.


### Python UDFs

dbt `functions:` resources can create persistent MaxCompute Python scalar and
aggregate functions. Scalar functions keep the standard dbt plain-function
authoring experience; aggregate functions use MaxCompute's bounded
`BaseUDAF` buffer lifecycle.

See the [Python UDF guide](docs/python-udfs.md) for deployment safety,
dependencies, data types, UDAF examples, and BigQuery migration differences.

```python
# functions/double_value.py
def main(value):
    return None if value is None else value * 2
```

```yaml
# functions/double_value.yml
functions:
  - name: double_value
    config:
      entry_point: main
      runtime_version: "3.11"
    arguments:
      - name: value
        data_type: bigint
    returns:
      data_type: bigint
```

Build and reference it through dbt's normal function DAG:

```bash
dbt build --select double_value
```

```sql
select {{ function('double_value') }}(quantity) from {{ ref('orders') }}
```

dbt-maxcompute defaults SQL UDF execution to MaxCompute CPython 3.11
(`cp311`). Third-party libraries must be uploaded as compatible MaxCompute
resources; dynamic dbt `packages` installation is not available on this
runtime. To avoid repeating `runtime_version` on every Python function, set
`functions: {+runtime_version: "3.11"}` once in `dbt_project.yml`.


## Compatible dbt Packages for MaxCompute

"Compatible" is not a single state, so this table records the level we have evidence for, from a
dbt-core 1.11.2 + dbt-maxcompute 1.11.3b3 run on 2026-09-25 against a three-tier MaxCompute project:

* **build** — `dbt deps`, `dbt parse`, `dbt compile` and a real `dbt build` of representative models all ran green.
* **partial** — installs and compiles, but at least one macro family fails once the SQL reaches MaxCompute.
* **blocked** — `dbt build` stops early, so the package cannot be relied on end to end yet.

| Package (MaxCompute Edition) | Level | What the 2026-09-25 run showed |
|---|---|---|
| [dbt-utils](https://github.com/dingxin-tech/dbt-utils) | build | `width_bucket`, `deduplicate`, `get_relations_by_pattern` and the generic tests all executed. |
| [dbt-expectations](https://github.com/dingxin-tech/dbt-expectations) | build | `type_timestamp` plus the unique / in-set / of-type / stdev tests executed; the date-part coverage test works and reports real gaps. |
| [dbt-date](https://github.com/dingxin-tech/dbt-date) | partial | Calendar macros (`day_of_week`, `week_start`, `iso_week_of_year`, `date_part`, `convert_timezone`) executed. The date-spine family (`get_base_dates`, `get_date_dimension`, fiscal macros) fails with `ODPS-0130161 invalid TIMESTAMP format` when a plain `YYYY-MM-DD` date is passed, because `maxcompute__get_base_dates` emits a `timestamp'YYYY-MM-DD'` literal without a time part. |
| [elementary](https://github.com/dingxin-tech/elementary) | partial | Its own models and tests build; the `monitors_runs` view fails with `ODPS-0130071` because a DOUBLE value is written into the FLOAT-typed `execution_time` column. |
| [dbt-project-evaluator](https://github.com/dingxin-tech/dbt-project-evaluator) | blocked | `stg_nodes` fails on the same DOUBLE/FLOAT conflict, which cascades to skip most of the package's models and tests. |
| [dbt-data-reliability](https://github.com/dingxin-tech/dbt-data-reliability) | partial | Same `monitors_runs` failure as elementary; that run installed hub `dbt-labs/dbt_utils` 1.4.1 and 32 of 33 nodes still built, so the hub dependency was not what stopped this build. It is still the wrong dependency for macros that need MaxCompute dispatch (`width_bucket`, `deduplicate`), which the hub edition does not provide. |

Two things to watch when installing these packages:

* As of 2026-11-08, one root `packages.yml` still installs from a branch (`elementary`: revision `main`),
  and `dbt-data-reliability` uses an open hub version range instead of a pinned tag, so a build is only
  reproducible if you commit `package-lock.yml`; `dbt-data-reliability` has no release tag of its own.
  Pinned refs and the lock-file workflow are spelled out below (each row states the date its ref was read from the live remote).
* dbt needs a three-tier MaxCompute project (`project.schema.table`). On a two-tier project, `dbt build`
  fails up front with `ODPS-0110061 Invalid database operations on two-tier model`.


### Reproducing an install

Pin the ref, then let dbt record what it resolved to. `package-lock.yml` holds full commit shas,
so a rebuild months later installs the same code even if a branch moved or a tag was retargeted:

```yaml
# your_project/packages.yml
packages:
  - git: "https://github.com/dingxin-tech/dbt-expectations.git"
    revision: 0.10.4-mc.1
```

```bash
rm -rf dbt_packages package-lock.yml && dbt deps   # first install: resolves, installs, writes the lock
dbt deps                                           # later runs: install exactly what the committed lock records
dbt deps --lock                                    # regenerate the lock file only - it installs nothing
```

`--lock` is not an install command. On dbt-core 1.11 `dbt deps --help` describes it as
"Generate the package-lock.yml file without install the packages." - it writes
`package-lock.yml` and stops there. Reproducing an install is plain `dbt deps`: with a
committed lock and an unchanged `packages.yml`, that is what reads the lock as its source
of truth, and it is what a rebuild months later runs.


| Package | `revision:` | why |
|---|---|---|
| [dbt-utils](https://github.com/dingxin-tech/dbt-utils) | `a8f1c6f612da282aa05655d6d3a70beccf516700` | the `1.3.0-mc.1` tag points at `3463ce1e4…`; this cell is the sha that `main` pointed at on 2026-11-05 |
| [dbt-date](https://github.com/dingxin-tech/dbt-date) | `0.10.1-mc.1` | tag, and `main` pointed at it on 2026-11-07 |
| [dbt-expectations](https://github.com/dingxin-tech/dbt-expectations) | `5882c035c43d4487ca99732a40fcf31b9605cd7b` | the `0.10.4-mc.1` tag points at `2c896488f…`; this cell is the sha that `main` pointed at on 2026-11-05 |
| [dbt-project-evaluator](https://github.com/dingxin-tech/dbt-project-evaluator) | `d603d32b2c25e02fc965cd31ba1f8cf7c8c81103` | the `1.0.0-mc.1` tag points at `d0a400e7a…`; this cell is the sha that `main` pointed at on 2026-11-07 |
| [elementary](https://github.com/dingxin-tech/elementary) | `0.16.4-mc.1` | tag, and `main` pointed at it on 2026-11-07 |
| [dbt-data-reliability](https://github.com/dingxin-tech/dbt-data-reliability) | `9ec0685e6f47ba78b3c1aa574f6ab34c657a904f` | no release tag exists in this repository, so a sha is the only immutable ref (the sha that `master` pointed at on 2026-11-07) |

If you need code that is newer than a package's tag, pin the full commit sha of the branch you
tested rather than the branch name, and say so in your project's `packages.yml` comment: a named
branch silently changes underneath every install. The dates in the table say when that ref was
read, not what it points at today - re-check a branch tip with
`git ls-remote --heads --tags https://github.com/dingxin-tech/<package>.git` before changing a pin.

To upgrade a dependency: change the ref, `rm -rf dbt_packages package-lock.yml && dbt deps`,
re-run `dbt build` against a three-tier project, and commit `packages.yml` together with the new
`package-lock.yml` so the pair can be reverted as one unit.

## Optional semantic package export

Publish dbt metric definitions, time dimensions, and entity relationships as a
MaxCompute semantic package. MaxAgent analysis sessions with read access can
reuse the published definitions.

The preview uses dbt Core 1.12, `dbt-maxcompute[semantic]`, and `maxc-cli`.
Run `dbt run-operation dbt_maxcompute.export_semantic_package` with the export
settings to generate a local proposal. Use `maxc` to review the proposal, apply it
to a draft, and publish the package.

- [Agent tutorial with a runnable example (Chinese)](docs/agent-semantic-package-tutorial.zh-CN.md)
- [Installation and export reference (Chinese)](docs/semantic-export.zh-CN.md)

## Known Limitations

Due to MaxCompute engine characteristics, the following limitations apply:

| Limitation | Description |
|------------|-------------|
| **No rowcount support** | MaxCompute does not return the number of affected rows after DML operations. The `rows_affected` field in adapter responses will not be available. |
| **No dbt-wide transaction** | dbt-maxcompute does not open or commit a transaction across the staging, target write, and hook jobs. Check the warehouse job and target state before retrying a failed run. |
| **No index DDL** | MaxCompute has no `CREATE INDEX`. dbt accepts an `indexes:` config but the adapter never applies it, so models that rely on it get no index and no warning. |
| **Incremental full refresh is not atomic** | `dbt run --full-refresh` on an incremental SQL model, including `truncate_insert`, drops the existing table and rebuilds it in place, instead of building a scratch relation and renaming. A build that fails midway leaves the previous version gone. Configure `full_refresh=false` to keep a `truncate_insert` target even during `--full-refresh`. |
| **Declared-width columns are widened before an incremental write** | MaxCompute truncates an over-long value on insert without failing the job, so dbt-core's column-widening pass has to run *before* the merge, and it now does: `adapter.expand_target_column_types` submits `alter table ... change column` and the target keeps the incoming value. Two kinds of column are left alone because MaxCompute refuses to re-type them at all -- primary key and partition columns -- and a column that keeps a declared width against an unbounded `string` source; both are reported in the run log instead of losing characters quietly. Set `expand_column_types` on a model to choose: `bounded` (default) never drops a declared width, `widen` also turns such a column into unbounded `string` so no value can be lost, `off` restores the previous behaviour of never touching the target schema. Widening cannot be undone: MaxCompute rejects `string -> varchar(n)`. |
| **Snapshots need a transactional, keyless target** | Expiring a snapshot version is a `MERGE INTO`, which MaxCompute runs only on transactional tables, and a key's expired version must coexist with its current version. A pre-existing plain table or a primary-key (PK Delta) table is rejected before the merge; see [Snapshot support](docs/snapshot-support.md). |


## Developers Guide

If you want to contribute or develop the adapter, use the following command to set up your environment:

```bash
pip install -r dev-requirements.txt
```

Adapter behaviour that only a live MaxCompute project can decide (materialization
SQL, incremental output, persisted docs, error propagation) is covered by the
[SQL integration regression](docs/integration-tests.md). It runs on push and on
demand, and reports a missing credential as blocked instead of as a pass.

## Reporting Bugs and Contributing

Your feedback helps improve the project:

- To report bugs or request features, please open a
  new [issue](https://github.com/aliyun/dbt-maxcompute/issues/new) on GitHub.

## Code of Conduct

We are committed to fostering a welcoming and inclusive environment. All community members are expected to adhere to
the [dbt Code of Conduct](https://community.getdbt.com/code-of-conduct).
