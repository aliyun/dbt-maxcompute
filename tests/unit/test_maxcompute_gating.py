"""Gating rules for the real-SQL integration entry.

These run in CI on every pull request, in an environment with no MaxCompute
credentials - which is precisely the state they assert on: a run that cannot
reach a server must be explained, never reported as a passing integration.
"""

import pytest

import maxcompute_gating
from maxcompute_gating import blocked_reason, preflight_reason, summary

PROFILE_BODY = """
type: maxcompute
project: dbt_integration_project
endpoint: http://service.example.com/api
schema: dbt_integration
"""


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    """No inherited profile, no inherited credentials, no cached decisions."""
    for id_key, secret_key in maxcompute_gating.CREDENTIAL_ENV_PAIRS:
        monkeypatch.delenv(id_key, raising=False)
        monkeypatch.delenv(secret_key, raising=False)
    monkeypatch.delenv(maxcompute_gating.PROFILE_PATH_ENV, raising=False)
    maxcompute_gating.clear_caches()
    yield
    maxcompute_gating.clear_caches()


def write_profile(tmp_path, monkeypatch, body):
    path = tmp_path / "dbt_profile.yml"
    path.write_text(body)
    monkeypatch.setenv(maxcompute_gating.PROFILE_PATH_ENV, str(path))
    return path


class TestBlockedReason:
    def test_missing_profile_is_blocked_with_an_action(self, monkeypatch, tmp_path):
        monkeypatch.setenv(maxcompute_gating.PROFILE_PATH_ENV, str(tmp_path / "absent.yml"))
        reason = blocked_reason()
        assert reason is not None
        assert "DBT_PROFILE_PATH" in reason
        assert maxcompute_gating.DOC_URL in reason

    def test_chain_without_exported_keys_is_resolved_at_preflight(self, tmp_path, monkeypatch):
        write_profile(tmp_path, monkeypatch, PROFILE_BODY + "auth_type: chain\n")
        assert blocked_reason() is None

    def test_access_key_profile_without_keys_is_blocked(self, tmp_path, monkeypatch):
        write_profile(tmp_path, monkeypatch, PROFILE_BODY)
        reason = blocked_reason()
        assert reason is not None
        assert "access_key_id" in reason

    def test_profile_missing_required_field_is_blocked(self, tmp_path, monkeypatch):
        write_profile(
            tmp_path,
            monkeypatch,
            "type: maxcompute\nproject: p\nauth_type: access_key\n"
            "access_key_id: id\naccess_key_secret: secret\n",
        )
        reason = blocked_reason()
        assert reason is not None
        assert "endpoint" in reason

    def test_credentials_present_in_the_environment_unblocks_the_chain(
        self, tmp_path, monkeypatch
    ):
        write_profile(tmp_path, monkeypatch, PROFILE_BODY + "auth_type: chain\n")
        monkeypatch.setenv("ALIBABA_CLOUD_ACCESS_KEY_ID", "id-value")
        monkeypatch.setenv("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "secret-value")
        assert blocked_reason() is None

    def test_static_keys_in_the_profile_unblock_access_key_auth(self, tmp_path, monkeypatch):
        write_profile(
            tmp_path,
            monkeypatch,
            PROFILE_BODY
            + "auth_type: access_key\naccess_key_id: id-value\naccess_key_secret: secret-value\n",
        )
        assert blocked_reason() is None

    def test_summary_never_contains_credential_material(self, tmp_path, monkeypatch):
        write_profile(
            tmp_path,
            monkeypatch,
            PROFILE_BODY
            + "auth_type: access_key\naccess_key_id: id-value\naccess_key_secret: secret-value\n",
        )
        assert blocked_reason() is None
        rendered = summary()
        assert "secret-value" not in rendered
        assert "id-value" not in rendered
        assert "service.example.com" in rendered


class FakeClient:
    def __init__(self, error):
        self.error = error

    def list_schemas(self, project=None):
        raise self.error


class TestPreflightReason:
    def test_two_tier_project_is_blocked_as_an_environment_problem(self, tmp_path, monkeypatch):
        write_profile(
            tmp_path,
            monkeypatch,
            PROFILE_BODY + "auth_type: access_key\naccess_key_id: id\naccess_key_secret: s\n",
        )
        monkeypatch.setattr(
            maxcompute_gating,
            "odps_client",
            lambda *args, **kwargs: FakeClient(
                Exception(
                    "ODPS-0110061: Failed to run ddltask - Invalid database operations on two-tier model"
                )
            ),
        )
        reason = preflight_reason()
        assert reason is not None
        assert "three-tier" in reason

    def test_unreachable_project_is_blocked_rather_than_passing(self, tmp_path, monkeypatch):
        write_profile(
            tmp_path,
            monkeypatch,
            PROFILE_BODY + "auth_type: access_key\naccess_key_id: id\naccess_key_secret: s\n",
        )
        monkeypatch.setattr(
            maxcompute_gating,
            "odps_client",
            lambda *args, **kwargs: FakeClient(Exception("Connection refused")),
        )
        reason = preflight_reason()
        assert reason is not None
        assert "not reachable" in reason

    def test_usable_project_reports_no_blocker(self, tmp_path, monkeypatch):
        write_profile(
            tmp_path,
            monkeypatch,
            PROFILE_BODY + "auth_type: access_key\naccess_key_id: id\naccess_key_secret: s\n",
        )

        class OkClient:
            def list_schemas(self, project=None):
                return iter([type("S", (), {"name": "default"})()])

        monkeypatch.setattr(maxcompute_gating, "odps_client", lambda *a, **k: OkClient())
        assert preflight_reason() is None


class TestSchemaManifest:
    """Cleanup has to be attributed to this run, not to the whole project."""

    def test_recording_is_a_noop_without_a_manifest(self, monkeypatch):
        monkeypatch.delenv(maxcompute_gating.SCHEMA_MANIFEST_ENV, raising=False)
        maxcompute_gating.record_schema("test_whatever")
        assert maxcompute_gating.recorded_schemas() == []

    def test_recording_appends_incrementally(self, tmp_path, monkeypatch):
        manifest = tmp_path / "schemas.txt"
        monkeypatch.setenv(maxcompute_gating.SCHEMA_MANIFEST_ENV, str(manifest))
        maxcompute_gating.record_schema("test_run_a")
        maxcompute_gating.record_schema("test_run_b")
        assert maxcompute_gating.recorded_schemas() == ["test_run_a", "test_run_b"]

    def test_recording_is_idempotent(self, tmp_path, monkeypatch):
        """The suite and the observer fixture see the same schema once."""
        manifest = tmp_path / "schemas.txt"
        monkeypatch.setenv(maxcompute_gating.SCHEMA_MANIFEST_ENV, str(manifest))
        maxcompute_gating.record_schema("test_run_a")
        maxcompute_gating.record_schema("test_run_a")
        assert maxcompute_gating.recorded_schemas() == ["test_run_a"]

    def test_only_this_runs_schemas_count_as_leftovers(self, tmp_path, monkeypatch):
        manifest = tmp_path / "schemas.txt"
        monkeypatch.setenv(maxcompute_gating.SCHEMA_MANIFEST_ENV, str(manifest))
        maxcompute_gating.record_schema("test_run_mine")
        maxcompute_gating.record_schema("test_run_dropped")
        # someone else's schema appears while this run works; one of ours survived
        monkeypatch.setattr(
            maxcompute_gating,
            "existing_schemas",
            lambda: ["test_run_mine", "test_someone_elses_run", "default"],
        )
        assert maxcompute_gating.leftover_schemas() == ["test_run_mine"]

    def test_a_foreign_schema_never_fails_the_run(self, tmp_path, monkeypatch):
        manifest = tmp_path / "schemas.txt"
        monkeypatch.setenv(maxcompute_gating.SCHEMA_MANIFEST_ENV, str(manifest))
        maxcompute_gating.record_schema("test_run_mine")
        monkeypatch.setattr(
            maxcompute_gating,
            "existing_schemas",
            lambda: ["default", "test_run_dropped", "test_concurrent_other"],
        )
        assert maxcompute_gating.leftover_schemas() == []

    def test_nothing_recorded_means_unknown_not_clean(self, tmp_path, monkeypatch):
        monkeypatch.setenv(maxcompute_gating.SCHEMA_MANIFEST_ENV, str(tmp_path / "absent.txt"))
        monkeypatch.setattr(maxcompute_gating, "existing_schemas", lambda: ["test_foreign"])
        assert maxcompute_gating.leftover_schemas() == []
        assert maxcompute_gating.recorded_schemas() == []


@pytest.mark.parametrize(
    "auth_config",
    [
        {
            "auth_type": "sts",
            "access_key_id": "test-id",
            "access_key_secret": "test-secret",
            "security_token": "test-token",
        },
        {
            "auth_type": "oidc_role_arn",
            "role_arn": "test-role",
            "oidc_provider_arn": "test-provider",
            "oidc_token_file_path": "/tmp/test-token",
        },
        {"auth_type": "ecs_ram_role", "role_name": "test-role"},
        {"auth_type": "chain"},
    ],
)
def test_preflight_uses_the_same_credentials_as_the_adapter(monkeypatch, auth_config):
    from dbt.adapters.maxcompute.credentials import MaxComputeCredentials

    captured = []
    expected_client = object()

    def adapter_client(credentials):
        captured.append(credentials)
        return expected_client

    monkeypatch.setattr(MaxComputeCredentials, "odps", adapter_client)
    profile = {
        "type": "maxcompute",
        "project": "p",
        "schema": "s",
        "endpoint": "https://example.invalid",
        **auth_config,
    }
    assert maxcompute_gating.odps_client(profile) is expected_client
    for key, value in auth_config.items():
        assert getattr(captured[0], key) == value


class TestPreflightVerdict:
    """A blocked preflight has to name the right problem, in one line."""

    @staticmethod
    def _chain_profile_with_env_keys(tmp_path, monkeypatch):
        write_profile(tmp_path, monkeypatch, PROFILE_BODY + "auth_type: chain\n")
        monkeypatch.setenv("ALIBABA_CLOUD_ACCESS_KEY_ID", "id-value")
        monkeypatch.setenv("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "secret-value")

    @staticmethod
    def _probe_raises(monkeypatch, error):
        def boom(*args, **kwargs):
            raise error

        monkeypatch.setattr(maxcompute_gating, "odps_client", boom)

    def test_unresolved_credential_is_called_a_credential_problem(self, tmp_path, monkeypatch):
        """What pyodps surfaces when the chain finds nothing: a TypeError from its own
        ``get_credentials()`` fallback, not a network error."""
        self._chain_profile_with_env_keys(tmp_path, monkeypatch)
        self._probe_raises(
            monkeypatch,
            TypeError("Client.get_credentials() missing 1 required positional argument: 'config'"),
        )
        reason = maxcompute_gating.preflight_reason()
        assert reason is not None
        assert "did not resolve a credential" in reason
        assert "not reachable" not in reason

    def test_provider_refresh_failure_is_called_a_credential_problem(self, tmp_path, monkeypatch):
        """The provider sentence #54 made reachable, also as a credential problem.

        #54 stops pyodps' legacy recovery from hiding a dynamic provider that
        cannot be reached, so its own sentence becomes a text the preflight has
        to classify.  Measured on master ``505c8a6b`` with a credential-less
        ``auth_type: chain`` profile: the arity ``TypeError`` is still what
        surfaces there (see the test above, which pins it) while this sentence
        arrives as provider retry output - so both texts have to be called
        credential problems, not one instead of the other.
        """
        self._chain_profile_with_env_keys(tmp_path, monkeypatch)
        self._probe_raises(
            monkeypatch,
            Exception(
                "Refresh credentials failed, cached value is None, error: "
                "HTTPConnectionPool(host='100.100.100.200', port=80): Max retries "
                "exceeded with url: /latest/meta-data/ram/security-credentials/ "
                "(Caused by ConnectTimeoutError(..., 'Connection to 100.100.100.200 "
                "timed out. (connect timeout=1.0)'))"
            ),
        )
        reason = maxcompute_gating.preflight_reason()
        assert reason is not None
        assert "did not resolve a credential" in reason
        assert "not reachable" not in reason

    def test_classify_before_truncating_and_do_not_echo_provider_details(
        self, tmp_path, monkeypatch
    ):
        self._chain_profile_with_env_keys(tmp_path, monkeypatch)
        self._probe_raises(
            monkeypatch, RuntimeError("Refresh credentials failed " + "x" * 300 + " private-value")
        )
        reason = preflight_reason()
        assert "did not resolve a credential" in reason
        assert "private-value" not in reason

    @pytest.mark.parametrize("code", ["SignatureNotMatch", "InvalidAccessKeyId.NotFound"])
    def test_server_rejection_is_not_missing_credentials(self, tmp_path, monkeypatch, code):
        from unittest.mock import Mock
        from odps.errors import ODPSError

        self._chain_profile_with_env_keys(tmp_path, monkeypatch)
        client = Mock()
        client.list_schemas.side_effect = ODPSError(
            "sensitive details", code=code, request_id="test"
        )
        monkeypatch.setattr(maxcompute_gating, "odps_client", lambda profile: client)
        reason = preflight_reason()
        assert "authentication rejected" in reason and code in reason
        assert "did not resolve" not in reason and "sensitive details" not in reason
        client.list_schemas.assert_called_once()

    def test_wrapped_signature_failure(self, tmp_path, monkeypatch):
        self._chain_profile_with_env_keys(tmp_path, monkeypatch)
        self._probe_raises(monkeypatch, RuntimeError("SignatureDoesNotMatch: invalid signature"))
        assert "authentication rejected" in preflight_reason()

    def test_unreachable_project_is_not_called_a_credential_problem(self, tmp_path, monkeypatch):
        self._chain_profile_with_env_keys(tmp_path, monkeypatch)
        self._probe_raises(monkeypatch, OSError("[Errno 111] Connection refused"))
        reason = maxcompute_gating.preflight_reason()
        assert "not reachable" in reason
        assert "did not resolve a credential" not in reason

    def test_two_tier_project_keeps_its_own_verdict(self, tmp_path, monkeypatch):
        self._chain_profile_with_env_keys(tmp_path, monkeypatch)
        self._probe_raises(
            monkeypatch,
            Exception(
                "ODPS-0110061: Failed to run ddltask - Invalid database operations on two-tier model"
            ),
        )
        reason = maxcompute_gating.preflight_reason()
        assert "three-tier" in reason
        assert "credential" not in reason

    def test_verdict_is_one_bounded_line_even_for_a_traceback_like_message(
        self, tmp_path, monkeypatch
    ):
        self._chain_profile_with_env_keys(tmp_path, monkeypatch)
        noisy = "\n".join(
            ["Traceback (most recent call last):"]
            + [f"  frame {i}" for i in range(800)]
            + ["RuntimeError: credentials provider failed"]
        )
        self._probe_raises(monkeypatch, Exception(noisy))
        reason = maxcompute_gating.preflight_reason()
        assert "\n" not in reason
        assert len(reason) < 480
        assert "credentials" in reason

    def test_credential_logging_is_quieted_only_for_the_probe(self, tmp_path, monkeypatch):
        import logging

        self._chain_profile_with_env_keys(tmp_path, monkeypatch)
        logger = logging.getLogger("alibabacloud_credentials")
        previous = logger.level
        seen = {}

        def probe(*args, **kwargs):
            seen["during"] = logger.level
            return type("C", (), {"list_schemas": lambda self, project="p": iter([])})()

        monkeypatch.setattr(maxcompute_gating, "odps_client", probe)
        assert maxcompute_gating.preflight_reason() is None
        assert seen["during"] == logging.CRITICAL
        assert logging.getLogger("alibabacloud_credentials").level == previous

    def test_marker_classification_is_narrow(self):
        for message in [
            "Refresh credentials failed, cached value is None",
            "Client.get_credentials() missing 1 required positional argument",
        ]:
            assert maxcompute_gating.is_credential_failure(message), message
        for message in [
            "[Errno 111] Connection refused",
            "ODPS-0110061: Invalid database operations on two-tier model",
            "Name or service not known",
        ]:
            assert not maxcompute_gating.is_credential_failure(message), message


class TestDependencyVerdict:
    """A missing python package is an environment problem, not a dead project."""

    @staticmethod
    def _profile(tmp_path, monkeypatch):
        write_profile(
            tmp_path,
            monkeypatch,
            PROFILE_BODY + "auth_type: access_key\naccess_key_id: id\naccess_key_secret: s\n",
        )

    @staticmethod
    def _probe_raises(monkeypatch, error):
        def boom(*args, **kwargs):
            raise error

        monkeypatch.setattr(maxcompute_gating, "odps_client", boom)

    def test_import_failure_is_named_as_a_dependency_problem(self, tmp_path, monkeypatch):
        self._profile(tmp_path, monkeypatch)
        self._probe_raises(monkeypatch, ModuleNotFoundError("No module named 'dbt'"))
        reason = maxcompute_gating.preflight_reason()
        assert "cannot run before contacting" in reason
        assert "dev-requirements.txt" in reason
        assert "not reachable" not in reason

    def test_missing_interpreter_is_named_as_a_dependency_problem(self, tmp_path, monkeypatch):
        self._profile(tmp_path, monkeypatch)
        self._probe_raises(monkeypatch, RuntimeError("bash: line 1: python: command not found"))
        assert "cannot run before contacting" in maxcompute_gating.preflight_reason()

    def test_network_failure_still_says_not_reachable(self, tmp_path, monkeypatch):
        """负对照：新分支不能把真的连不上也吞成依赖问题。"""
        self._profile(tmp_path, monkeypatch)
        self._probe_raises(monkeypatch, OSError("[Errno 101] Network is unreachable"))
        reason = maxcompute_gating.preflight_reason()
        assert "not reachable" in reason
        assert "dev-requirements" not in reason

    def test_credential_failure_keeps_its_own_verdict(self, tmp_path, monkeypatch):
        self._profile(tmp_path, monkeypatch)
        self._probe_raises(
            monkeypatch,
            TypeError("Client.get_credentials() missing 1 required positional argument: 'config'"),
        )
        reason = maxcompute_gating.preflight_reason()
        assert "did not resolve a credential" in reason
        assert "cannot run before contacting" not in reason

    def test_marker_classification_is_narrow(self):
        for message in [
            "ModuleNotFoundError: No module named 'dbt'",
            "ImportError: cannot import name x",
        ]:
            assert maxcompute_gating.is_dependency_failure(message), message
        for message in [
            "[Errno 111] Connection refused",
            "ODPS-0110061: Invalid database operations on two-tier model",
            "Client.get_credentials() missing 1 required positional argument",
            # 服务端也会说 "not found"，不能被当成缺依赖
            "ODPS-0420111: Project not found - nope",
            "ODPS-0130131:[5,16] Table not found - this_relation_does_not_exist",
        ]:
            assert not maxcompute_gating.is_dependency_failure(message), message

    def test_server_side_not_found_is_not_called_a_dependency_problem(self, tmp_path, monkeypatch):
        """负对照：服务端报 Project not found 时，判据仍走"连不上/配置不对"那条。"""
        self._profile(tmp_path, monkeypatch)
        self._probe_raises(monkeypatch, Exception("ODPS-0420111: Project not found - nope"))
        reason = maxcompute_gating.preflight_reason()
        assert "cannot run before contacting" not in reason
        assert "not reachable" in reason
