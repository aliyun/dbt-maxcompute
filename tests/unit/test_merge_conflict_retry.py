from unittest.mock import Mock, call

import pytest
from odps.errors import ODPSError, WaitTimeoutError, parse_instance_error
from odps.models import Instance

from dbt.adapters.maxcompute import network, wrapper

MERGE_SQL = """-- model query comment
SET odps.sql.type.system.odps2=true;
MERGE /* optimizer comment */ INTO accounts AS t USING accounts_stage AS s
ON t.id = s.id WHEN MATCHED THEN UPDATE SET t.name = concat(s.name, ';');"""
ABORT = "ODPS-0429311:Transaction aborted - BeginTs is less than lastCommitTs."
WRAPPED_ABORT = "103:ODPS-0110061: Failed to run ddltask - " + ABORT


def conflict_error(message=WRAPPED_ABORT, instance_id="aborted"):
    error = parse_instance_error(message)
    error.instance_id = instance_id
    return error


@pytest.fixture
def execution(monkeypatch):
    odps = Mock()
    cursor = wrapper.ConnectionWrapper(
        odps=odps, hints={"odps.sql.submit.mode": "script"}, idempotent_submission=False
    ).cursor()
    sleep = Mock()
    jitter = Mock(side_effect=lambda lower, upper: upper)
    monkeypatch.setattr(wrapper, "time", Mock(sleep=sleep))
    monkeypatch.setattr(wrapper, "random", Mock(uniform=jitter))
    instance = odps.get_instance.return_value
    instance.is_terminated.return_value = True
    instance.get_task_statuses.return_value = {"sql": Mock(status=Instance.Task.TaskStatus.FAILED)}
    return cursor, odps, sleep, jitter


@pytest.mark.parametrize(
    "message", [ABORT, WRAPPED_ABORT, WRAPPED_ABORT.replace(":Transaction", ": Transaction")]
)
def test_retries_only_the_same_merge_after_confirmed_conflict(execution, message):
    cursor, odps, sleep, jitter = execution
    recovered = Mock(id="recovered")
    odps.execute_sql.side_effect = [conflict_error(message), recovered]

    cursor.execute(MERGE_SQL)

    odps.get_instance.assert_called_once_with("aborted")
    assert odps.execute_sql.call_count == 2
    assert odps.execute_sql.call_args_list[0] == odps.execute_sql.call_args_list[1]
    assert cursor.instance is recovered
    jitter.assert_called_once_with(15, 30)
    sleep.assert_called_once_with(30)


def test_backoff_caps_the_delay_and_submission_count(execution):
    cursor, odps, sleep, jitter = execution
    conflicts = [conflict_error(instance_id=f"aborted-{i}") for i in range(10)]
    odps.execute_sql.side_effect = conflicts

    with pytest.raises(ODPSError) as caught:
        cursor.execute(MERGE_SQL)

    assert caught.value is conflicts[-1]
    assert odps.execute_sql.call_count == 10
    assert (
        jitter.call_args_list == [call(15, 30), call(30, 60), call(60, 120)] + [call(120, 240)] * 6
    )
    assert sleep.call_args_list == [call(delay) for delay in [30, 60, 120, *([240] * 6)]]


def test_epv2_write_opt_out_prevents_resubmission_of_failed_statement(execution):
    cursor, odps, sleep, _ = execution
    error = ODPSError("ODPS-0110061: failed to overwrite", code="ODPS-0110061")
    odps.execute_sql.side_effect = error
    sql = "SET dbt.retry=false;\nINSERT OVERWRITE TABLE t PARTITION(ds='2026-11-23') SELECT 1;"
    with pytest.raises(ODPSError) as caught:
        cursor.execute(sql)
    assert caught.value is error
    odps.execute_sql.assert_called_once()
    assert "dbt.retry" not in odps.execute_sql.call_args.kwargs["hints"]
    sleep.assert_not_called()


@pytest.mark.parametrize("status", ["missing_id", "running", "succeeded", "lookup_failed"])
def test_does_not_replay_an_unconfirmed_abort(execution, status):
    cursor, odps, sleep, jitter = execution
    error = conflict_error()
    instance = odps.get_instance.return_value
    if status == "missing_id":
        error.instance_id = None
    elif status == "running":
        instance.is_terminated.return_value = False
    elif status == "succeeded":
        instance.get_task_statuses.return_value["sql"].status = Instance.Task.TaskStatus.SUCCESS
    else:
        instance.is_terminated.side_effect = ODPSError("Cannot fetch instance")
    odps.execute_sql.side_effect = error

    with pytest.raises(ODPSError) as caught:
        cursor.execute(MERGE_SQL)

    assert caught.value is error
    assert odps.execute_sql.call_count == 1
    sleep.assert_not_called()
    jitter.assert_not_called()


@pytest.mark.parametrize(
    "sql,error",
    [
        (MERGE_SQL + "\nINSERT INTO audit VALUES (1);", conflict_error()),
        ("SELECT 1;\n" + MERGE_SQL, conflict_error()),
        (MERGE_SQL, WaitTimeoutError("Still waiting", instance_id="running")),
        ("UPDATE accounts SET name = 'a' WHERE id = 1;", conflict_error(ABORT)),
    ],
)
def test_does_not_replay_other_sql_or_timeouts(execution, sql, error):
    cursor, odps, sleep, jitter = execution
    odps.execute_sql.side_effect = error

    with pytest.raises(ODPSError) as caught:
        cursor.execute(sql)

    assert caught.value is error
    assert odps.execute_sql.call_count == 1
    odps.get_instance.assert_not_called()
    sleep.assert_not_called()
    jitter.assert_not_called()


def test_keyed_merge_separates_lost_ack_from_confirmed_abort(execution, monkeypatch):
    _, odps, sleep, _ = execution
    cursor = wrapper.ConnectionWrapper(odps=odps).cursor()
    monkeypatch.setattr(network, "time", Mock(monotonic=Mock(return_value=0)))
    aborted = Mock(id="aborted")
    aborted.wait_for_success.side_effect = conflict_error()
    odps.run_sql.side_effect = [ConnectionResetError(), aborted, Mock(id="recovered")]
    cursor.execute(MERGE_SQL)
    first, retry, fresh = [c.kwargs["unique_identifier_id"] for c in odps.run_sql.call_args_list]
    assert first == retry and fresh != first
    assert cursor.instance.id == "recovered"
    odps.get_instance.assert_called_once_with("aborted")
    sleep.assert_called_once_with(30)


def test_keyed_merge_limits_confirmed_aborts(execution):
    _, odps, sleep, _ = execution
    cursor = wrapper.ConnectionWrapper(odps=odps).cursor()
    jobs = [Mock(id=f"aborted-{i}") for i in range(10)]
    for job in jobs:
        job.wait_for_success.side_effect = conflict_error(instance_id=job.id)
    odps.run_sql.side_effect = jobs
    with pytest.raises(ODPSError) as caught:
        cursor.execute(MERGE_SQL)
    assert caught.value.instance_id == jobs[-1].id
    assert len({c.kwargs["unique_identifier_id"] for c in odps.run_sql.call_args_list}) == 10
    assert sleep.call_count == 9
