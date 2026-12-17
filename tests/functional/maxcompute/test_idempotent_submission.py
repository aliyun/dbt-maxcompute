"""Live regression. Run only on a test project supporting Job Guid deduplication."""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
from xml.etree import ElementTree

import pytest
from odps.errors import ODPSError
from odps.models import Instance
from odps.rest import RestClient
from requests.exceptions import ConnectionError

from dbt.adapters.maxcompute import wrapper
from dbt.adapters.maxcompute.context import GLOBAL_SQL_HINTS
from dbt.adapters.maxcompute.wrapper import ConnectionWrapper
from maxcompute_gating import odps_client

pytestmark = pytest.mark.skipif(
    os.getenv("DBT_TEST_IDEMPOTENT_SUBMISSION") != "1",
    reason="requires a test project with Job Guid deduplication",
)


@pytest.fixture
def append_table(dbt_profile_target):
    client = odps_client(dbt_profile_target)
    name = "dbt_retry_" + uuid4().hex[:16]
    client.execute_sql(f"create table {name} (n bigint) lifecycle 1")
    try:
        yield client, name
    finally:
        client.delete_table(name, if_exists=True)
        assert not client.exist_table(name)


def test_concurrent_same_guid(dbt_profile_target, append_table, monkeypatch):
    client, name = append_table
    key = uuid4()
    start = Barrier(4, timeout=45)

    def submit(_):
        connection = ConnectionWrapper(
            odps=odps_client(dbt_profile_target),
            hints=GLOBAL_SQL_HINTS,
        )
        cursor = connection.cursor()
        start.wait()
        cursor.execute(f"insert into table {name} select 41 as n")
        return cursor.instance.id

    with monkeypatch.context() as scoped:
        scoped.setattr(wrapper, "uuid4", lambda: key)
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(submit, range(4)))
    assert len(set(ids)) == 1
    assert client.get_instance(ids[0]).get_unique_identifier_id() == key.hex
    with client.execute_sql(f"select n from {name}").open_reader() as rows:
        assert [row[0] for row in rows] == [41]


@pytest.mark.parametrize("exhaust", [False, True])
def test_lost_submission_response(append_table, monkeypatch, exhaust):
    client, name = append_table
    cursor = ConnectionWrapper(odps=client, hints=GLOBAL_SQL_HINTS).cursor()
    sql = f"insert into table {name} select 37 as n"
    post = RestClient.post
    wait = Instance.wait_for_success
    submissions = []
    duplicate_flags = []
    waits = []

    def lose_response(rest, url, data=None, **kwargs):
        response = post(rest, url, data, **kwargs)
        if url.endswith("/instances"):
            guid = ElementTree.fromstring(data).findtext(".//Guid")
            instance_id = response.headers["Location"].rsplit("/", 1)[1]
            submissions.append((guid, instance_id))
            duplicate_flags.append(response.headers.get("x-odps-idempotent-duplicate"))
            if exhaust or len(submissions) == 1:
                # The real server accepted the append. Hide the response from PyODPS.
                raise ConnectionError("injected lost POST response")
        return response

    def interrupt_wait(instance, *args, **kwargs):
        waits.append(instance.id)
        if len(waits) == 1:
            raise ConnectionResetError("injected wait interruption")
        return wait(instance, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(RestClient, "post", lose_response)
        scoped.setattr(Instance, "wait_for_success", interrupt_wait)
        if exhaust:
            with pytest.raises(ConnectionError, match="injected lost POST response"):
                cursor.execute(sql)
            assert not waits
        else:
            cursor.execute(sql)
            assert waits == [cursor.instance.id] * 2
            assert cursor.instance.id == submissions[0][1]

    assert len(submissions) == (5 if exhaust else 2)
    assert all(flag == "true" for flag in duplicate_flags[1:])
    assert submissions[0][0] and len(set(submissions)) == 1
    job = client.get_instance(submissions[0][1])
    job.wait_for_success(timeout=120)
    assert job.get_unique_identifier_id() == submissions[0][0]
    with client.execute_sql(f"select n from {name}").open_reader() as rows:
        assert [row[0] for row in rows] == [37]


@pytest.mark.parametrize("failure", ["syntax", "missing_table", "duplicate_table"])
def test_sql_error_submits_once(append_table, monkeypatch, failure):
    client, name = append_table
    cursor = ConnectionWrapper(odps=client, hints=GLOBAL_SQL_HINTS).cursor()
    sql = {
        "syntax": "select 1 from",
        "missing_table": f"select * from {name}_missing",
        "duplicate_table": f"create table {name} (n bigint) lifecycle 1",
    }[failure]
    attempts = []
    post = RestClient.post

    def observe(rest, url, data=None, **kwargs):
        if url.endswith("/instances"):
            attempts.append(ElementTree.fromstring(data).findtext(".//Guid"))
        return post(rest, url, data, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(RestClient, "post", observe)
        with pytest.raises(ODPSError) as error:
            cursor.execute(sql)
    assert len(attempts) == 1 and attempts[0]
    assert error.value.code
    print(f"{failure} code={error.value.code} submit_count={len(attempts)}")
