# Incremental strategy costs

Choose a strategy based on what the model returns on each run and which records
the target should keep. Replaying a batch can add rows, rewrite records, or
replace partitions. Compare the cost of staging and writing the batch with the
cost of reading the result downstream.

This guide covers the built-in strategies for native MaxCompute targets. For
external DLF Paimon targets, see the [EP v2 preview guide](epv2-dlf-paimon.zh-CN.md).

## Choose a strategy

An incremental run uses the rows returned by the model. A `ref()` points to an
upstream relation, which can still contain its full history even when that
model is built incrementally. Apply a source filter with `is_incremental()`
when the strategy expects changes. Use a reliable change time, an ingestion
sequence, or an explicit batch ID that also covers updates to older records.
Choose a replay window based on the source's late-arrival behavior. Verify
that the filter prunes the intended inputs. For overwrite strategies, use
the change signal to identify partitions, then read their complete contents.

| Strategy | What to return | Cost or risk to check |
| --- | --- | --- |
| [`merge`](#merge) | One current row per changed or new key | Matching can scan a broad range of the target. Replaying unchanged keys can grow transactional files while the row count stays flat. |
| [`append`](#append) | Rows that have yet to be delivered | A repeated batch appends more rows. Frequent small writes can also increase file counts. |
| [`delete+insert`](#deleteinsert) | The complete replacement row set for every key in the batch | Replacing the same keys again can scan and write their data again, even when the final row count stays flat. |
| [`insert_overwrite`](#insert_overwrite) | The complete result for every partition to replace | A small change can require rebuilding a whole partition. A partial result can remove other rows in that partition. |
| [`microbatch`](#microbatch) | The complete result for each partition covered by a batch window | Replays rewrite partitions. Missing upstream event-time filters can repeat full scans per batch. |
| [`truncate_insert`](#truncate_insert) | The complete desired contents of a non-partitioned table | Every run stages and replaces the whole result. An empty result clears the target. |

## merge

Use `unique_key` for key-based inserts and updates. Test that it is non-null
and that the source returns at most one row per key in the batch. If the source
keeps multiple changes for a key, select the latest one using a deterministic
ordering. With no key, the built-in `merge` falls back to inserting all rows.
A target row whose key is absent from the batch remains in the table.

By default, the adapter updates every matched row, including rows whose
values are unchanged. Row updates create additional files in a MaxCompute
transactional table. Replaying a wide batch can increase the file count,
storage footprint, and downstream scan bytes even when the logical row count
stays the same. [MaxCompute row updates and file compaction](https://www.alibabacloud.com/help/en/maxcompute/update-and-delete)

Reduce the input to genuine changes when the source provides a reliable
change signal. For intentional replays, use
[`merge_update_condition`](../README.md#update-matched-rows-conditionally)
(available since `1.12.2b4`) to skip writes for unchanged rows. Compare all
business fields whose changes should trigger a write. Use NULL-safe
comparisons and account for audit columns that change on every run.
`merge_update_columns` and `merge_exclude_columns` control the columns written
when an update runs. The warehouse still needs to read the inputs and match
the keys before it can evaluate the update condition.

Use `incremental_predicates` for target scoping only when every existing
match is in scope. The adapter adds those predicates to `ON`. If a predicate
filters out the existing target row, the incoming row can enter the insert
branch. Put value-change tests in `merge_update_condition` and source filters
in the model query.

## append

Every run inserts all rows returned by the model. The adapter's native
`append` strategy expects a model without `unique_key`. Use a stable batch ID
or a source checkpoint and track which batches were successfully delivered.
A date filter with an overlapping window can append the same rows on every
run. After a timeout or connection error, confirm the write status before
replaying the batch. If replay is routine, consider keyed `merge` or complete
partition replacement.

## delete+insert

With `unique_key`, the adapter generates a `DELETE` for matching target keys
followed by an `INSERT INTO` of the staged rows. Keys absent from the stage
remain. Without a key, all staged rows are inserted. Use complete replacement
rows per key and filter the model input to the keys you intend to replace.

The delete can read the target and leave deletion files while the insert
writes replacement rows. Repeated replacements can increase the read and
write costs even if the same logical rows survive. If you use
`incremental_predicates`, they restrict the delete. The insert still writes
the staged rows, so scope both sides consistently to avoid duplicates.
Inspect the warehouse job and target state before retrying a failed model.
The adapter submits staging and hooks separately from the replacement
statements. [MaxCompute SQL script modes](https://www.alibabacloud.com/help/en/maxcompute/sql-in-script-mode)

## insert_overwrite

Configure `partition_by` and return complete partition contents. With dynamic
overwrite, the partition values in the result identify the partitions to
replace. A partition absent from the result keeps its previous rows. To
refresh an affected day, identify the day from the changes and read the
complete result for that day. Sending just the changed rows can remove other
rows when the partition is replaced.

With an explicit `partitions` list, the native adapter submits a separate
`DELETE` for the listed values before inserting the replacement data with
`INSERT OVERWRITE`. If the second step fails, inspect the listed partitions
and resume from the complete replacement data. A listed partition with an
empty replacement can be cleared. Keep the selected set narrow and verify
it before a backfill. [MaxCompute dynamic partition overwrite](https://www.alibabacloud.com/help/en/maxcompute/insert-or-overwrite-data-into-dynamic-partitions)

## microbatch

With dynamic overwrite, each batch stages its result and overwrites the
partitions represented by its rows. Leave `partitions` unset to let each
batch scope its own writes. A single late row can cause a full partition
rewrite when a window is replayed. An empty window leaves the target
unchanged. The model must handle deduplication within each batch.

Match `batch_size` to the time partition granularity. For SQL models, declare
`event_time` on the upstream refs and sources that dbt should filter. An
upstream relation without that config can be scanned in full every batch.
Set `begin` and `lookback` to cover the required history and late arrivals.
Inspect a small bounded backfill before expanding the date range, and verify
that adjacent windows write disjoint partitions with your profile timezone.
SQL batches reject ambiguous daylight-saving boundaries. If the host cannot
resolve the session timezone, the original filter is retained and overlapping
writes can still remove rows. For Python models, the MaxFrame window applies to the returned
DataFrame. Check whether the underlying computation also benefits from
filtering. [Microbatch behavior on MaxCompute](microbatch-support.md) ·
[dbt batch filtering](https://docs.getdbt.com/docs/build/incremental-microbatch)

## truncate_insert

Use this strategy when a non-partitioned target needs a complete refresh on
ordinary runs and its table object must be retained. The adapter stages the
full result, then replaces the target in one `INSERT OVERWRITE`. Return the
complete snapshot every time. Filtering the model to changes can remove
other rows, and an empty result clears the previous contents. Account for
both the staging write and the replacement write. For deliberate full
refreshes and object retention, see
[Replace a non-partitioned table](truncate-insert.md).

## Recognize costs outside the final write

- **Staging and retries.** Incremental runs normally stage the model
  result before writing the target. MaxFrame Python models can add a
  MaxFrame execution and intermediate storage. A run can fail after it has
  staged data or committed a write. Look up the job status and inspect the
  affected keys or partitions before retrying. Serialize overlapping writers
  and maintenance on the same data. [MaxFrame runtime and observability](maxframe-python-models.md#runtime-and-observability-settings)
- **Full refresh.** A full refresh can scan and rewrite the complete model.
  The native SQL incremental path drops the old table before rebuilding, so a
  failed rebuild can leave the target unavailable. Use `full_refresh=false`
  on models that must preserve an existing table during a project-wide
  refresh. Native Python incremental full refresh builds an intermediate
  table before replacing the target, which requires room for both.
  [dbt full refresh configuration](https://docs.getdbt.com/reference/resource-configs/full_refresh)
- **Snapshots.** Both `timestamp` and `check` retain versions as rows.
  Use a reliable `updated_at` for `timestamp` or limit `check_cols` to the
  attributes whose history matters. A timestamp regenerated on every run
  or a volatile column in `check_cols` can generate unnecessary history.
  A filtered current-state query can also make rows outside its scope look
  deleted when hard delete detection is enabled. Monitor current and
  expired row counts separately. [Snapshot strategies and hard deletes](snapshot-support.md)
- **Table, view, and ephemeral models.** A native `table` model normally
  rebuilds its full result and can briefly hold the old and new tables.
  A `view` stores the definition and can move computation into each
  downstream query. An `ephemeral` model is inlined, so several consumers
  can repeat the same upstream work. Budget for the combined reads and
  writes when choosing between them. [dbt materializations](https://docs.getdbt.com/docs/build/materializations)
- **Materialized views.** A materialized view stores query results and
  consumes compute when it rebuilds. A join can expand the stored result,
  and a query that falls back to base tables can still incur the source
  scan. Compare rebuild and storage costs with the savings from downstream
  queries that use the view. [Materialized view billing](https://www.alibabacloud.com/help/en/maxcompute/materialized-view-operation)
- **Seeds, clones, and raw SQL.** Keep seeds small because dbt loads the
  CSV into the runtime and uploads it to MaxCompute. A table clone has its
  own storage costs. The adapter's table clone replacement path drops the
  destination before cloning. Review the statements inside `raw`
  materializations and hooks for their individual read and write costs.
  [MaxCompute table cloning](https://www.alibabacloud.com/help/en/maxcompute/clone-table-1)

## Check a representative run

1. **Set the baseline.** In a test environment, capture row counts, distinct
   business keys, and the partitions you expect to change. Use
   `DESC EXTENDED` for table metadata and inspect individual partitions
   if relevant. Record `Size`, `PhysicalSize`, and `FileNum` where
   available. Exercise a normal batch, a replay, and an empty or late
   batch that your pipeline can receive. Use equally scoped reads before
   and after the write.
2. **Inspect actual jobs.** Find the staging, target write, and downstream
   job IDs in the dbt run logs and warehouse job history. In LogView, check
   the input bytes and confirm partition pruning in the plan. The adapter
   enables full scans by default, so a successful run can still read all
   partitions. For pay-as-you-go SQL, use the billable input and SQL
   complexity for the job. Use `COST SQL` to estimate a large read
   before scheduling it. Compare table metadata separately from billed
   storage. MaxFrame and external scans have their own billing rules.
   [LogView](https://www.alibabacloud.com/help/en/maxcompute/use-logview-to-view-job-information) ·
   [Compute pricing](https://www.alibabacloud.com/help/en/maxcompute/computing-pricing-pay-as-you-go) ·
   [Storage pricing](https://www.alibabacloud.com/help/en/maxcompute/storage-fee)
3. **Address the cause of growth.** If row counts rise after a replay, check
   duplicate keys and append semantics. If row counts stay flat but files
   and scan bytes grow, check repeated updates or deletes. First reduce
   unnecessary writes. Then consider compaction for the affected
   transactional partitions. If staging or the downstream model dominates
   the scan, narrow its input and verify partition pruning in the job plan.

## Compact affected partitions

Check the target's actual table format and partition key before running
maintenance. A DATE-based automatic partition and an Append Delta Table
format are separate settings. Incremental writes keep the format of an
existing target. [Delta Table configuration](delta-tables.md)

Compaction reads and rewrites data and uses compute resources. An immediate
drop in query scan bytes can precede physical reclamation because old files
can remain in backup or retention storage after new files are written.
Measure how much downstream scanning the operation saves and check storage
trends after the retention window. On large tables, schedule compaction
separately for partitions with observed growth. This lets you retry
compaction without replaying the model.
[MaxCompute compaction](https://www.alibabacloud.com/help/en/maxcompute/compaction) ·
[Backup and file recovery](https://www.alibabacloud.com/help/en/maxcompute/user-guide/backup-and-restoration)

Starting with `1.12.2b5`, the
[`compact_partition` post-hook](../README.md#compact-an-automatic-partition-on-demand)
can compact one explicitly selected partition of a supported transactional
table. Omitting the partition skips it. If a post-hook fails, inspect the
compaction job separately. Earlier model writes can already have committed.
