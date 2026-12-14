from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
from odps.errors import NoSuchObject, ODPSError, WaitTimeoutError
from odps.models import Instance
from requests import exceptions as http
from urllib3.exceptions import ProtocolError

from dbt.adapters.maxcompute import network, wrapper
from dbt.adapters.maxcompute.connections import MaxComputeConnectionManager
from dbt.adapters.maxcompute.impl import MaxComputeAdapter

SQL = "insert into t select 1"


def reset():
    return http.ConnectionError(
        ProtocolError("Connection aborted.", ConnectionResetError(104, "Connection reset by peer"))
    )


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(network, "time", Mock(monotonic=Mock(return_value=0)))
    monkeypatch.setattr(wrapper, "time", Mock())
    return Mock()


@pytest.fixture
def cursor(client):
    conn = wrapper.ConnectionWrapper(
        odps=client, hints={"k": "default", "keep": "yes"}, idempotent_submission=True
    )
    return conn.cursor(quota_name="offline_quota")


def keys(client):
    return [c.kwargs["unique_identifier_id"] for c in client.run_sql.call_args_list]


def test_lost_ack_and_pending_guid_reuse_one_submission(client, cursor):
    pending = ODPSError("not complete", code="ODPS-0424140")
    jobs = {}
    attempts = []

    def submit(sql, **kwargs):
        attempts.append(sql)
        job = jobs.setdefault(kwargs["unique_identifier_id"], Mock(id="first"))
        if len(attempts) == 1:
            raise reset()
        if len(attempts) == 2:
            raise pending
        return job

    client.run_sql.side_effect = submit
    cursor.execute("SET k=override; " + SQL)
    assert len(jobs) == 1 and cursor.instance is next(iter(jobs.values()))
    assert UUID(keys(client)[0]).version == 4
    a, b, c = client.run_sql.call_args_list
    assert a == b == c
    assert a.args[0].strip() == SQL
    assert a.kwargs["hints"] == {"k": "override", "keep": "yes"}
    assert a.kwargs["quota_name"] == "offline_quota"
    cursor.instance.wait_for_success.assert_called_once()
    cursor._download_session = Mock()
    cursor.execute(SQL)
    assert len(jobs) == 2 and cursor._download_session is None


def test_wait_failure_resumes_only_known_instance(client, cursor):
    job = client.run_sql.return_value
    job.wait_for_success.side_effect = [reset(), None]
    cursor.execute(SQL)
    client.run_sql.assert_called_once()
    assert job.wait_for_success.call_count == 2
    assert cursor.instance is job


@pytest.mark.parametrize("phase", ["submit", "wait"])
def test_exhaustion_preserves_failure(client, cursor, phase):
    error = http.ReadTimeout("injected")
    job = client.run_sql.return_value
    method = client.run_sql if phase == "submit" else job.wait_for_success
    method.side_effect = error
    with pytest.raises(http.ReadTimeout) as caught:
        cursor.execute(SQL)
    assert caught.value is error
    assert method.call_count == (3 if phase == "submit" else 2)
    assert client.run_sql.call_count == (3 if phase == "submit" else 1)
    assert len(set(keys(client))) == 1


@pytest.mark.parametrize(
    "error",
    [
        http.SSLError(),
        http.ProxyError(),
        ValueError(),
        WaitTimeoutError("running"),
        ODPSError("invalid", code="ODPS-0130071"),
        ODPSError("unconfirmed", code="ODPS-0110061"),
    ],
)
def test_no_retry_on_permanent_or_unconfirmed_errors(client, cursor, error):
    client.run_sql.side_effect = error
    with pytest.raises(type(error)) as caught:
        cursor.execute(SQL)
    assert caught.value is error
    client.run_sql.assert_called_once()


def test_confirmed_failed_job_gets_a_new_key(client, cursor):
    failed = Mock(id="failed")
    failed.wait_for_success.side_effect = ODPSError(
        "DDL failure", code="ODPS-0110061", instance_id=failed.id
    )
    client.run_sql.side_effect = [failed, Mock(id="ok")]
    client.get_instance.return_value.get_task_statuses.return_value = {
        "sql": Mock(status=Instance.Task.TaskStatus.FAILED)
    }
    cursor.execute(SQL)
    client.get_instance.assert_called_once_with(failed.id)
    assert cursor.instance.id == "ok"
    assert len(set(keys(client))) == 2


def test_opt_out_and_interactive_do_not_replay(client, cursor):
    client.execute_sql.side_effect = reset()
    with pytest.raises(http.ConnectionError):
        cursor.execute("SET dbt.retry=false; " + SQL)
    client.execute_sql.assert_called_once()
    client.execute_sql_interactive.side_effect = reset()
    with pytest.raises(http.ConnectionError):
        cursor.execute("SET dbt.execution_mode=maxqa; SELECT 1")
    client.execute_sql_interactive.assert_called_once()
    client.run_sql.assert_not_called()


def test_profile_and_metadata(client):
    creds = SimpleNamespace(
        odps=lambda: client, execution_mode="offline", idempotent_submission=True
    )
    connection = SimpleNamespace(state="init", credentials=creds)
    client.get_project.return_value.reload.side_effect = [reset(), None]
    MaxComputeConnectionManager.open(connection)
    connection.handle.cursor().execute(SQL)
    client.run_sql.assert_called_once()
    assert client.get_project.return_value.reload.call_count == 2

    adapter = Mock()
    adapter.get_odps_client.return_value = client
    adapter._external_catalog.is_bound.return_value = False
    table = client.get_table.return_value
    table.reload.side_effect = [reset(), NoSuchObject("absent"), reset(), None]
    assert MaxComputeAdapter.get_relation(adapter, "p", "s", "t") is None
    assert MaxComputeAdapter.get_odps_table_by_relation(adapter, Mock()) is table
    assert table.reload.call_count == 4


def test_open_reader_retries_without_rewinding_results(client, cursor):
    job = client.run_sql.return_value
    reader = iter([Mock(values=[1]), Mock(values=[2])])
    job.open_reader.side_effect = [reset(), reader]
    cursor.execute("SELECT 1 UNION ALL SELECT 2")
    assert cursor.fetchone() == [1]
    assert cursor.fetchall() == [[2]]
    assert job.open_reader.call_count == 2
    client.run_sql.assert_called_once()


def test_deadline_prevents_late_replay(client, cursor):
    network.time.monotonic.side_effect = [0, 61]
    client.run_sql.side_effect = reset()
    with pytest.raises(http.ConnectionError):
        cursor.execute(SQL)
    client.run_sql.assert_called_once()


def test_wait_cannot_replay_on_mismatched_error_id(client, cursor):
    job = client.run_sql.return_value
    job.id = "first"
    job.wait_for_success.side_effect = ODPSError(
        "wrong instance", code="ODPS-0110061", instance_id="different"
    )
    with pytest.raises(ODPSError):
        cursor.execute(SQL)
    client.run_sql.assert_called_once()
    client.get_instance.assert_not_called()


def test_relation_cache_retry(client):
    adapter = Mock()
    adapter.get_odps_client.return_value = client
    adapter._external_catalog.is_bound.return_value = False
    table = Mock(is_virtual_view=False, is_materialized_view=False)
    table.get_schema.return_value = None
    table.name = "t"
    table.project.name = "p"
    table.reload.side_effect = [reset(), None]
    client.list_tables.return_value = [table]
    result = MaxComputeAdapter.list_relations_without_caching(adapter, Mock())
    assert [relation.identifier for relation in result] == ["t"]
    assert table.reload.call_count == 2


def test_real_pending_response_honors_retry_after(client, cursor):
    pending = ODPSError(
        "StatusInvalid ODPS-0424140: Instance idempotency check is not complete, retry later",
        code="StatusInvalid",
        status_code=409,
    )
    pending.response_headers = {"Retry-After": "10"}
    client.run_sql.side_effect = [pending, Mock(id="original")]
    cursor.execute(SQL)
    assert 10 <= network.time.sleep.call_args.args[0] <= 10.5
    assert len(keys(client)) == 2 and len(set(keys(client))) == 1


@pytest.mark.parametrize("phase", ["other conflict", "pending during wait", "long delay"])
def test_conflict_retries_are_narrow(client, cursor, phase):
    message = "other conflict" if phase == "other conflict" else "ODPS-0424140: pending"
    error = ODPSError(message, code="StatusInvalid", status_code=409)
    error.response_headers = {"Retry-After": "90" if phase == "long delay" else "1"}
    if phase == "pending during wait":
        client.run_sql.return_value.wait_for_success.side_effect = error
    else:
        client.run_sql.side_effect = error
    with pytest.raises(ODPSError) as caught:
        cursor.execute(SQL)
    assert caught.value is error
    client.run_sql.assert_called_once()
    network.time.sleep.assert_not_called()
