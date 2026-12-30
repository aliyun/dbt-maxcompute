from unittest.mock import patch

import pytest
from odps import ODPS
from odps.config import option_context

from dbt.adapters.maxcompute.credentials import MaxComputeCredentials


def _client(**overrides):
    return MaxComputeCredentials.from_dict(
        {
            "project": "test_project",
            "schema": "default",
            "endpoint": "https://odps.example/api",
            "access_key_id": "test",
            "access_key_secret": "test",
            **overrides,
        }
    ).odps()


@pytest.fixture
def sdk_options():
    with option_context() as options:
        # Keep client initialization offline (Logview, Job Insight and tenant lookups).
        options.logview_host = "https://logview.example"
        options.use_legacy_logview = True
        options.enable_schema = True
        options.catalog.endpoint = None
        yield options


def test_catalog_endpoint_is_scoped_to_target(monkeypatch, sdk_options):
    monkeypatch.setenv("ODPS_CATALOG_ENDPOINT", "https://env.example")
    sdk_options.catalog.endpoint = "https://global.example"
    explicit = _client(catalog_endpoint="https://target.example")
    inherited = _client()

    assert explicit.catalog_rest.endpoint == "https://target.example"
    assert explicit.endpoint == "https://odps.example/api"
    assert inherited.catalog_rest.endpoint == "https://global.example"
    assert sdk_options.catalog.endpoint == "https://global.example"


def test_omitted_catalog_endpoint_preserves_environment_and_discovery(monkeypatch, sdk_options):
    with patch.object(
        ODPS, "get_catalog_host", return_value="https://discovered.example"
    ) as discover:
        monkeypatch.setenv("ODPS_CATALOG_ENDPOINT", "https://env.example")
        assert _client().catalog_rest.endpoint == "https://env.example"
        discover.assert_not_called()

        monkeypatch.delenv("ODPS_CATALOG_ENDPOINT")
        assert _client().catalog_rest.endpoint == "https://discovered.example"
        discover.assert_called_once()
