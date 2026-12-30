import json
import socket
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from dbt_common.exceptions import DbtRuntimeError
from odps.config import option_context
from odps.errors import ConnectTimeout, InvalidArgument, ODPSError
from odps.rest import RestClient
from requests import exceptions as http

from dbt.adapters.maxcompute import catalog_comments
from dbt.adapters.maxcompute.catalog_comments import persist_table_comments
from dbt.adapters.maxcompute.credentials import MaxComputeCredentials
from dbt.adapters.maxcompute.impl import MaxComputeAdapter
from dbt.adapters.maxcompute.relation import MaxComputeRelation


TABLE = MaxComputeRelation.create(
    database="test_project", schema="target_schema", identifier="model", type="table"
)
URL = (
    "https://catalog.example/api/catalog/v1alpha/projects/test_project"
    "/schemas/target_schema/tables/model"
)


@pytest.fixture
def metadata():
    return {
        "type": "TABLE",
        "projectId": "test_project",
        "schemaName": "target_schema",
        "tableName": "model",
        "etag": "initial",
        "description": "old table",
        "labels": {"keep": "label"},
        "expirationOptions": {"lifecycleDays": 1},
        "tableSchema": {
            "fields": [
                {
                    "fieldName": "id",
                    "description": "old id",
                    "typeCategory": "BIGINT",
                    "mode": "REQUIRED",
                    "policyTags": {"names": ["keep_tag"]},
                },
                {"fieldName": "payload", "description": "keep", "typeCategory": "STRING"},
                {"fieldName": "ds", "description": "partition", "typeCategory": "STRING"},
            ]
        },
        "partitionDefinition": {"partitionedColumns": [{"field": "ds"}]},
    }


def response(table):
    return Mock(**{"json.return_value": table})


@pytest.fixture
def no_retry():
    client = Mock()
    client.put.side_effect = lambda url, *, data, headers: response(json.loads(data))
    return client


@pytest.fixture
def catalog(metadata, no_retry):
    client = Mock(endpoint="https://catalog.example")
    client.get.return_value = response(metadata)
    no_retry.get.return_value = response(metadata)
    client.with_retry_enabled.return_value = no_retry
    return client


def persist(catalog, description=None, columns=None):
    return persist_table_comments(
        SimpleNamespace(catalog_rest=catalog), TABLE, description, columns or {}, set()
    )


def test_updates_only_descriptions_in_one_put(catalog, no_retry, metadata):
    description = '客户的 "表"\nC:\\temp\\'
    assert persist(catalog, description, {"id": {"description": ""}})

    no_retry.get.assert_called_once_with(URL, timeout=(3, 5))
    catalog.with_retry_enabled.assert_called_once_with(False)
    catalog.put.assert_not_called()
    no_retry.put.assert_called_once()
    write = no_retry.put.call_args
    assert write.args == (URL,)
    assert write.kwargs["headers"] == {"Content-Type": "application/json"}
    expected = deepcopy(metadata)
    expected["description"] = description
    expected["tableSchema"]["fields"][0]["description"] = ""
    assert json.loads(write.kwargs["data"]) == expected


def test_unchanged_comments_skip_put(catalog, no_retry):
    assert persist(catalog, "old table", {"ds": {"description": "partition"}})
    no_retry.get.assert_called_once_with(URL, timeout=(3, 5))
    no_retry.put.assert_not_called()


def test_partition_column_changes_use_sql_before_any_put(catalog, no_retry):
    assert not persist(
        catalog, "new table", {"id": {"description": "new id"}, "ds": {"description": "new ds"}}
    )
    no_retry.put.assert_not_called()


@pytest.mark.parametrize(
    "unsupported",
    [
        {"type": "EXTERNAL"},
        {"maxLakeConfiguration": {"managed": True}},
        {"externalCatalogTableOptions": {"catalog": "external"}},
        {"tableConstraints": {"primaryKey": {"fields": ["id"]}}},
        {"etag": None},
        {"tableSchema": {}},
    ],
)
def test_unsupported_metadata_keeps_sql_path(catalog, no_retry, metadata, unsupported):
    metadata.update(unsupported)
    assert not persist(catalog, "new table")
    no_retry.put.assert_not_called()


def test_missing_documented_column_keeps_existing_lookup(catalog, no_retry):
    assert not persist(catalog, "new table", {"missing": {"description": "not visible yet"}})
    no_retry.put.assert_not_called()


def test_older_pyodps_keeps_sql_path():
    assert not persist_table_comments(SimpleNamespace(), TABLE, "new table", {}, set())


def test_catalog_without_per_client_retry_control_keeps_sql_path():
    client = SimpleNamespace(endpoint="https://catalog.example", get=Mock(), put=Mock())

    assert not persist(client, "new table")
    client.get.assert_not_called()
    client.put.assert_not_called()


@pytest.mark.parametrize(
    ("profile_options", "external", "use_catalog"),
    [({}, True, False), ({"catalog_comments": False}, False, False), ({}, False, True)],
)
def test_comment_routing_respects_profile_and_catalog_type(
    profile_options, external, use_catalog, catalog, no_retry
):
    adapter = object.__new__(MaxComputeAdapter)
    adapter._unavailable_comment_endpoints = set()
    adapter.config = SimpleNamespace(
        credentials=MaxComputeCredentials.from_dict(
            {
                "endpoint": "https://odps.example",
                "project": TABLE.database,
                "schema": TABLE.schema,
                **profile_options,
            }
        )
    )
    adapter.is_external_catalog_project = Mock(return_value=external)
    adapter.get_odps_client = Mock(return_value=SimpleNamespace(catalog_rest=catalog))

    assert adapter.persist_table_comments_via_catalog(TABLE, "old table", {}) is use_catalog
    assert adapter.get_odps_client.called is use_catalog
    assert no_retry.get.called is use_catalog
    if profile_options:
        adapter.is_external_catalog_project.assert_not_called()


@pytest.mark.parametrize("error", [ODPSError("denied", status_code=403), ValueError("bad JSON")])
def test_table_specific_errors_do_not_disable_endpoint(catalog, no_retry, metadata, error):
    no_retry.get.side_effect = [error, response(metadata)]
    unavailable = set()
    client = SimpleNamespace(catalog_rest=catalog)
    assert not persist_table_comments(client, TABLE, "new table", {}, unavailable)
    assert persist_table_comments(client, TABLE, "old table", {}, unavailable)
    assert no_retry.get.call_count == 2
    no_retry.put.assert_not_called()


def test_dns_failure_logs_only_host_and_reason(monkeypatch, catalog, no_retry):
    debug = Mock()
    monkeypatch.setattr(catalog_comments.logger, "debug", debug)
    catalog.endpoint = "https://user@catalog.example/private"

    def fail(*args, **kwargs):
        raise http.ConnectionError("sensitive URL") from socket.gaierror("details")

    no_retry.get.side_effect = fail
    assert not persist(catalog, "new table")
    message = debug.call_args.args[0]
    assert "host=catalog.example" in message and "DNS resolution failed" in message
    assert all(value not in message for value in ("user", "private", "sensitive", "details"))


@pytest.mark.parametrize("status", [405, 429, 501])
def test_rejected_catalog_put_keeps_sql_path(catalog, no_retry, status):
    no_retry.put.side_effect = ODPSError("update not accepted", status_code=status)
    assert not persist(catalog, "new table")
    no_retry.get.assert_called_once_with(URL, timeout=(3, 5))
    no_retry.put.assert_called_once()


def test_etag_conflict_merges_over_fresh_metadata(catalog, no_retry, metadata):
    fresh = deepcopy(metadata)
    fresh["etag"] = "changed by another writer"
    fresh["tableSchema"]["fields"][1]["description"] = "new unrelated description"
    catalog.get.return_value = response(fresh)
    conflict = InvalidArgument("Conflict with other alter table operation", status_code=400)

    def update(url, *, data, headers):
        body = json.loads(data)
        if body["etag"] == "initial":
            raise conflict
        return response(body)

    no_retry.put.side_effect = update
    assert persist(catalog, "new table", {"id": {"description": "new id"}})
    catalog.get.assert_called_once_with(URL)
    assert no_retry.put.call_count == 2
    sent = json.loads(no_retry.put.call_args.kwargs["data"])
    assert sent["etag"] == fresh["etag"]
    assert sent["tableSchema"]["fields"][1]["description"] == "new unrelated description"


def test_etag_conflict_retries_at_most_once(catalog, no_retry):
    no_retry.put.side_effect = InvalidArgument(
        "Conflict with other alter table operation", status_code=400
    )
    with pytest.raises(InvalidArgument):
        persist(catalog, "new table")
    catalog.get.assert_called_once_with(URL)
    assert no_retry.put.call_count == 2


@pytest.mark.parametrize("committed", [False, True])
def test_ambiguous_timeout_reads_back_and_never_falls_through_to_sql(
    catalog, no_retry, metadata, committed
):
    after = deepcopy(metadata)
    if committed:
        after["description"] = "new table"
    catalog.get.return_value = response(after)
    no_retry.put.side_effect = TimeoutError("write response timed out")
    if committed:
        assert persist(catalog, "new table")
    else:
        with pytest.raises(TimeoutError):
            persist(catalog, "new table")
    catalog.get.assert_called_once_with(URL)
    no_retry.put.assert_called_once()


@pytest.mark.skipif(
    not hasattr(RestClient, "with_retry_enabled"), reason="PyODPS lacks per-client retry controls"
)
@pytest.mark.parametrize("concurrent_update", [False, True])
def test_lost_put_response_uses_readback_without_transport_replay(
    monkeypatch, metadata, concurrent_update
):
    client = RestClient(Mock(), "https://catalog.example", "test_project", "target_schema")
    stored = deepcopy(metadata)
    methods = []

    def send_request(self, url, method, **kwargs):
        assert url == URL
        methods.append(method)
        if method == "get":
            return response(deepcopy(stored))

        payload = json.loads(kwargs["data"])
        if payload["etag"] != stored["etag"]:
            raise InvalidArgument("Conflict with other alter table operation", status_code=400)

        first_put = stored["etag"] == metadata["etag"]
        stored.update(payload, etag="updated")
        if first_put:
            if concurrent_update:
                stored.update(description="other writer", etag="concurrent")
            raise http.ReadTimeout("response lost after commit")
        return response(deepcopy(stored))

    monkeypatch.setattr(RestClient, "_request", send_request)
    with option_context({"retry_times": 1}):
        if concurrent_update:
            with pytest.raises(http.ReadTimeout, match="response lost after commit"):
                persist(client, "new table")
        else:
            assert persist(client, "new table")

    assert methods == ["get", "put", "get"]
    assert stored["description"] == ("other writer" if concurrent_update else "new table")
    assert client.retry_enabled


def test_success_that_did_not_apply_update_is_reported(catalog, no_retry, metadata):
    no_retry.put.side_effect = None
    no_retry.put.return_value = response(metadata)
    with pytest.raises(DbtRuntimeError, match="did not persist"):
        persist(catalog, "new table")
    catalog.get.assert_called_once_with(URL)
    no_retry.put.assert_called_once()


@pytest.mark.skipif(
    not hasattr(RestClient, "with_retry_enabled"), reason="PyODPS lacks per-client retry controls"
)
@pytest.mark.parametrize("error", [http.ReadTimeout, http.ConnectionError, ConnectTimeout])
def test_unreachable_catalog_skips_next_table_in_same_run(monkeypatch, error, metadata):
    client = RestClient(Mock(), "https://catalog.example", "test_project", "target_schema")
    adapter = object.__new__(MaxComputeAdapter)
    adapter.config = SimpleNamespace(credentials=SimpleNamespace(catalog_comments=True))
    adapter._unavailable_comment_endpoints = set()
    adapter.is_external_catalog_project = Mock(return_value=False)
    adapter.get_odps_client = Mock(return_value=SimpleNamespace(catalog_rest=client))
    calls = []
    debug = Mock()
    monkeypatch.setattr(catalog_comments.logger, "debug", debug)

    def send_request(self, url, method, **kwargs):
        calls.append((method, url, kwargs.get("timeout")))
        if len(calls) == 1:
            raise error("private request details")
        return response(metadata)

    monkeypatch.setattr(RestClient, "_request", send_request)
    persist_comment = adapter.persist_table_comments_via_catalog
    other_table = TABLE.incorporate(path={"identifier": "another"})
    with option_context({"retry_times": 2}):
        assert not persist_comment(TABLE, "old table", {})
        assert not persist_comment(other_table, "old table", {})
    assert calls == [("get", URL, (3, 5))]
    assert client.retry_enabled
    log = str(debug.call_args_list)
    assert "catalog.example" in log and error.__name__ in log and "elapsed" in log
    assert "private request details" not in log

    other = RestClient(Mock(), "https://other.example", "test_project", "target_schema")
    adapter.get_odps_client.return_value = SimpleNamespace(catalog_rest=other)
    with option_context({"connect_timeout": 1, "read_timeout": 2}):
        assert persist_comment(TABLE, "old table", {})
    assert calls[-1] == ("get", URL.replace("catalog.example", "other.example"), (1, 2))
    adapter.get_odps_client.return_value = SimpleNamespace(catalog_rest=client)
    monkeypatch.setattr(catalog_comments, "get_invocation_id", lambda: "next-run")
    assert persist_comment(TABLE, "old table", {})
    assert len(calls) == 3
