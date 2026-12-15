from types import MethodType, SimpleNamespace
from unittest.mock import Mock

import pytest
from dbt_common.exceptions import DbtRuntimeError

from dbt.adapters.maxcompute.impl import MaxComputeAdapter
from dbt.adapters.maxcompute.relation import MaxComputeRelation
from odps.types import PartitionSpec


@pytest.fixture
def target():
    relation = MaxComputeRelation.create(database="sales", schema="core", identifier="header")
    adapter = Mock()
    adapter._compact_relation_name = MaxComputeAdapter._compact_relation_name
    adapter._execute_compaction = MethodType(MaxComputeAdapter._execute_compaction, adapter)
    table = adapter.get_odps_table_by_relation.return_value
    table.is_transactional = True
    table.table_schema.partitions = [SimpleNamespace(name="sale_day")]
    table.exist_partition.return_value = True
    instance = adapter.get_odps_client.return_value.execute_sql.return_value
    instance.id = "test-instance"
    instance.get_task_results.return_value = {"compact_task": ""}
    return adapter, relation, table, instance


@pytest.mark.parametrize("partition_column", ["_pt_col_0_", "_pt_col_1_", "sale_day"])
def test_compacts_only_the_partition_from_metadata(target, partition_column):
    adapter, relation, table, _ = target
    table.table_schema.partitions[0].name = partition_column

    MaxComputeAdapter.compact_partition(adapter, relation, "2026-01-01")

    table.exist_partition.assert_called_once_with(PartitionSpec({partition_column: "2026-01-01"}))
    adapter.get_odps_client.return_value.execute_sql.assert_called_once_with(
        f"ALTER TABLE sales.core.header PARTITION ({partition_column}='2026-01-01') COMPACT MAJOR",
        hints={"odps.merge.task.mode": "service"},
        default_schema="core",
    )


@pytest.mark.parametrize("partition_value", ["", 20260101, "2026-01-01') COMPACT MAJOR"])
def test_invalid_values_fail_before_metadata_lookup(target, partition_value):
    adapter, relation, _, _ = target

    with pytest.raises(
        DbtRuntimeError, match="expects an existing time partition value as a string"
    ):
        MaxComputeAdapter.compact_partition(adapter, relation, partition_value)

    adapter.get_odps_table_by_relation.assert_not_called()


def test_missing_partition_is_not_submitted(target):
    adapter, relation, table, _ = target
    table.exist_partition.return_value = False

    with pytest.raises(DbtRuntimeError, match="does not exist"):
        MaxComputeAdapter.compact_partition(adapter, relation, "2026-01-01")

    adapter.get_odps_client.assert_not_called()


@pytest.mark.parametrize(
    ("task_results", "message"),
    [
        ({"compact_task": "ODPS-0123456 failed"}, "ODPS-0123456"),
        ({}, "missing compaction task result"),
    ],
)
def test_compaction_task_errors_fail_the_hook(target, task_results, message):
    adapter, relation, _, instance = target
    instance.get_task_results.return_value = task_results

    with pytest.raises(DbtRuntimeError, match=f"test-instance: {message}"):
        MaxComputeAdapter.compact_partition(adapter, relation, "2026-01-01")


@pytest.mark.parametrize("max_partition_count", [None, 200])
def test_whole_table_compaction_passes_the_optional_job_setting(target, max_partition_count):
    adapter, relation, table, _ = target
    hints = {"odps.merge.task.mode": "service"}
    if max_partition_count is not None:
        hints["odps.merge.max.partition.count"] = str(max_partition_count)

    MaxComputeAdapter.compact_table(adapter, relation, max_partition_count)

    table.exist_partition.assert_not_called()
    adapter.get_odps_client.return_value.execute_sql.assert_called_once_with(
        "ALTER TABLE sales.core.header COMPACT MAJOR", hints=hints, default_schema="core"
    )


@pytest.mark.parametrize("max_partition_count", [0, -1, True, "200", 1.5])
def test_invalid_partition_limit_is_not_submitted(target, max_partition_count):
    adapter, relation, _, _ = target
    with pytest.raises(DbtRuntimeError, match="max_partition_count to be a positive integer"):
        MaxComputeAdapter.compact_table(adapter, relation, max_partition_count)
    adapter.get_odps_table_by_relation.assert_not_called()
