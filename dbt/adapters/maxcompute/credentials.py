import inspect
from dataclasses import dataclass
from typing import Optional

from alibabacloud_credentials.client import Client
from alibabacloud_credentials.models import Config
from dbt.adapters.contracts.connection import Credentials
from odps import ODPS
from odps import options
from odps.accounts import CredentialProviderAccount


# Upstream PyODPS recovers a failed get_credential() by calling
# get_credentials() with no arguments.  That is the API of
# alibabacloud-credentials < 1.0; newer versions keep the same name as a static
# factory that requires a config, so the recovery call raises TypeError and,
# because the except block keeps no reference to the original error, the caller
# sees a signature mismatch instead of the credential problem.
# Stopgap until every supported PyODPS carries the upstream fix: keep the
# legacy path for providers that really have it, otherwise let the original
# error propagate.
def _legacy_provider_credential(provider):
    """Return a credential from a legacy no-argument ``get_credentials()``.

    ``None`` means the provider does not offer that API, in which case the
    caller must keep the error raised by ``get_credential()``.
    """
    get_credentials = getattr(provider, "get_credentials", None)
    if get_credentials is None:
        return None
    try:
        parameters = inspect.signature(get_credentials).parameters.values()
    except (TypeError, ValueError):
        return None
    if any(
        parameter.default is parameter.empty
        and parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD)
        for parameter in parameters
    ):
        return None
    return get_credentials()


class _CopySafeCredentialProviderAccount(CredentialProviderAccount):
    """Share the thread-safe credential provider across copied ODPS options."""

    def __deepcopy__(self, memo):
        # PyODPS option_context deep-copies the configured account. Dynamic
        # providers (notably the default provider chain) own refresh locks and
        # executors that cannot be pickled or safely duplicated. The account
        # already serializes refresh and signing with its own lock, so sharing
        # it between nested MaxFrame option contexts is the correct behavior.
        memo[id(self)] = self
        return self

    def _refresh_credential(self):
        """Refresh without letting the legacy fallback hide the real error."""
        try:
            credential = self.provider.get_credential()
        except Exception:
            credential = _legacy_provider_credential(self.provider)
            if credential is None:
                raise

        access_id = credential.get_access_key_id()
        secret_access_key = credential.get_access_key_secret()
        sts_token = credential.get_security_token()

        with self._refresh_lock:
            if self.access_id and access_id == self.access_id:
                return

            # invalidate signature date only when token changed
            self._last_signature_date = None

            self.access_id = access_id
            self.secret_access_key = secret_access_key
            self.sts_token = sts_token


@dataclass
class MaxComputeCredentials(Credentials):
    endpoint: str
    tunnel_endpoint: Optional[str] = None
    timezone: Optional[str] = None

    # Disable on services that do not deduplicate by Job Guid.
    idempotent_submission: bool = True

    # MaxQA (MCQA V2)
    execution_mode: str = "offline"
    quota_name: Optional[str] = None
    maxqa_fallback: bool = True
    maxqa_fallback_quota: Optional[str] = None

    # Python model submission
    submission_method: Optional[str] = None
    maxframe_quota_name: Optional[str] = None
    maxframe_retries: Optional[int] = None
    maxframe_python_version_check: str = "warn"
    maxframe_pythonpack_production: bool = True

    # docs generate catalog completeness: when true, relations that are listed but
    # stay unreadable after the metadata retries fail the catalog instead of being
    # skipped with a warning.
    catalog_strict_metadata: bool = False
    catalog_comments: bool = True

    # auth config: All configuration items supported by alibabacloud_credentials
    # It should be noted that in order to avoid ambiguity,
    # `type` becomes `auth_type`, `policy` becomes `auth_policy`, `host` becomes `auth_host`,
    # `timeout` becomes `auth_timeout`, `connect_timeout` becomes `auth_connect_timeout`, `proxy` becomes `auth_proxy`
    auth_type: str = "access_key"
    access_key_id: Optional[str] = None
    access_key_secret: Optional[str] = None
    security_token: Optional[str] = None
    bearer_token: Optional[str] = None
    duration_seconds: Optional[int] = None
    role_arn: Optional[str] = None
    oidc_provider_arn: Optional[str] = None
    oidc_token_file_path: Optional[str] = None
    auth_policy: Optional[str] = None
    role_session_expiration: Optional[int] = None
    role_session_name: Optional[str] = None
    public_key_id: Optional[str] = None
    private_key_file: Optional[str] = None
    role_name: Optional[str] = None
    auth_host: Optional[str] = None
    auth_timeout: Optional[int] = 1000
    auth_connect_timeout: Optional[int] = 1000
    auth_proxy: Optional[str] = None
    credentials_uri: Optional[str] = None
    disable_imds_v1: Optional[bool] = False
    enable_imds_v2: Optional[bool] = False
    metadata_token_duration: Optional[int] = 21600
    sts_endpoint: Optional[str] = None
    catalog_endpoint: Optional[str] = None

    _ALIASES = {
        "project": "database",
        "ak": "access_key_id",
        "sk": "access_key_secret",
        "sts": "security_token",
        "accessId": "access_key_id",
        "accessKey": "access_key_secret",
    }

    @property
    def type(self):
        return "maxcompute"

    @property
    def unique_field(self):
        return self.endpoint + "_" + self.database

    def _connection_keys(self):
        return "project", "database", "schema", "endpoint", "execution_mode"

    def odps(self):
        if self.auth_type == "chain":
            cred = Client()
        else:
            config = Config(
                type=self.auth_type,
                access_key_id=self.access_key_id,
                access_key_secret=self.access_key_secret,
                security_token=self.security_token,
                bearer_token=self.bearer_token,
                duration_seconds=self.duration_seconds,
                role_arn=self.role_arn,
                oidc_provider_arn=self.oidc_provider_arn,
                oidc_token_file_path=self.oidc_token_file_path,
                policy=self.auth_policy,
                role_session_expiration=self.role_session_expiration,
                role_session_name=self.role_session_name,
                public_key_id=self.public_key_id,
                private_key_file=self.private_key_file,
                role_name=self.role_name,
                host=self.auth_host,
                timeout=self.auth_timeout,
                connect_timeout=self.auth_connect_timeout,
                proxy=self.auth_proxy,
                credentials_uri=self.credentials_uri,
                disable_imds_v1=self.disable_imds_v1,
                enable_imds_v2=self.enable_imds_v2,
                metadata_token_duration=self.metadata_token_duration,
                sts_endpoint=self.sts_endpoint,
            )
            cred = Client(config)
        account = _CopySafeCredentialProviderAccount(cred)
        o = ODPS(
            account=account,
            project=self.database,
            endpoint=self.endpoint,
            catalog_endpoint=self.catalog_endpoint,
        )
        o.schema = self.schema

        if self.timezone:
            options.local_timezone = self.timezone
        else:
            #  use UTC timezone if timezone is not set
            options.local_timezone = False

        if self.tunnel_endpoint:
            options.tunnel.endpoint = self.tunnel_endpoint
        return o
