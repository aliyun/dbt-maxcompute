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
from dbt.adapters.maxcompute.credentials import MaxComputeCredentials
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
    conn = wrapper.ConnectionWrapper(odps=client, hints={"k": "default", "keep": "yes"})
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
    assert method.call_count == (5 if phase == "submit" else 2)
    assert client.run_sql.call_count == (5 if phase == "submit" else 1)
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


@pytest.mark.parametrize(
    "code",
    [
        "ODPS-0130201",
        "ODPS-0130211",
        "ODPS-0110061",
        "ODPS-0130131",
        "ODPS-0420111",
        "ODPS-0130071",
        "ODPS-0130161",
        "ODPS-0130013",
    ],
)
@pytest.mark.parametrize("route", ["default", "unkeyed", "maxqa"])
def test_sql_failure_never_replayed_even_when_terminal(client, cursor, code, route):
    job = Mock(id="failed")
    error = ODPSError("SQL failed", code=code, instance_id=job.id)
    job.wait_for_success.side_effect = error
    client.get_instance.return_value.get_task_statuses.return_value = {
        "sql": Mock(status=Instance.Task.TaskStatus.FAILED)
    }
    sql = SQL
    if route == "default":
        submit = client.run_sql
        submit.return_value = job
    elif route == "unkeyed":
        cursor = wrapper.ConnectionWrapper(odps=client, idempotent_submission=False).cursor()
        submit = client.execute_sql
        submit.side_effect = error
    else:
        sql = "SET dbt.execution_mode=maxqa; " + SQL
        submit = client.execute_sql_interactive
        submit.side_effect = error
    with pytest.raises(ODPSError) as caught:
        cursor.execute(sql)
    assert caught.value is error
    submit.assert_called_once()
    client.get_instance.assert_not_called()
    wrapper.time.sleep.assert_not_called()
    network.time.sleep.assert_not_called()


def test_profile_default_and_explicit_opt_out(client):
    target = dict(database="p", schema="s", endpoint="https://example.invalid")
    assert MaxComputeCredentials.from_dict(target).idempotent_submission is True
    disabled = MaxComputeCredentials.from_dict(dict(target, idempotent_submission=False))
    assert disabled.idempotent_submission is False
    cursor = wrapper.ConnectionWrapper(odps=client, idempotent_submission=False).cursor()
    client.execute_sql.side_effect = reset()
    with pytest.raises(http.ConnectionError):
        cursor.execute(SQL)
    client.execute_sql.assert_called_once()
    client.run_sql.assert_not_called()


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


def test_submit_schedule_and_stable_guid(client, cursor, monkeypatch):
    monkeypatch.setattr(network, "random", Mock(uniform=Mock(return_value=0.125)))
    client.run_sql.side_effect = [reset(), reset(), reset(), reset(), Mock(id="original")]
    cursor.execute(SQL)
    assert [call.args[0] for call in network.time.sleep.call_args_list] == [
        1.125,
        2.125,
        4.125,
        8.125,
    ]
    assert len(keys(client)) == 5 and len(set(keys(client))) == 1


def test_retry_after_is_a_minimum_not_an_extra_delay(client, cursor, monkeypatch):
    monkeypatch.setattr(network, "random", Mock(uniform=Mock(return_value=0)))
    pending = ODPSError("pending", code="ODPS-0424140")
    pending.response_headers = {"Retry-After": "3"}
    client.run_sql.side_effect = [pending] * 4 + [Mock(id="original")]
    cursor.execute(SQL)
    assert [call.args[0] for call in network.time.sleep.call_args_list] == [3, 3, 4, 8]


def test_process_resume_after_deadline_cannot_replay(client, cursor):
    network.time.monotonic.side_effect = [0, 0, 61]
    client.run_sql.side_effect = reset()
    with pytest.raises(http.ConnectionError):
        cursor.execute(SQL)
    client.run_sql.assert_called_once()
    network.time.sleep.assert_called_once()
