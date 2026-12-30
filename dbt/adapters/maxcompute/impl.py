import re
import time
from dataclasses import dataclass
from datetime import datetime
from multiprocessing.context import SpawnContext
from typing import Optional, List, Dict, Any, Set, FrozenSet, Tuple, Type

import agate
import numpy as np
import odps.models
import pandas as pd
import pytz
from agate import Table
from dbt.adapters.base import ConstraintSupport, PythonJobHelper, available
from dbt.adapters.base.impl import FreshnessResponse
from dbt.adapters.base.relation import InformationSchema
from dbt.adapters.capability import (
    CapabilityDict,
    Capability,
    CapabilitySupport,
    Support,
)
from dbt.adapters.contracts.connection import AdapterResponse
from dbt.adapters.contracts.macros import MacroResolverProtocol
from dbt.adapters.contracts.relation import RelationType
from dbt.adapters.protocol import AdapterConfig
from dbt.adapters.sql import SQLAdapter
from dbt_common.contracts.constraints import ConstraintType
from dbt_common.exceptions import DbtRuntimeError, MacroArgTypeError
from odps import ODPS
from odps.errors import ODPSError, NoSuchObject
from odps.types import Char, PartitionSpec, validate_value
from odps.utils import escape_odps_string

from dbt.adapters.maxcompute import MaxComputeConnectionManager
from dbt.adapters.maxcompute.catalog_comments import persist_table_comments
from dbt.adapters.maxcompute.column import (
    CHAR_MAX_SIZE,
    VARCHAR_MAX_SIZE,
    MaxComputeColumn,
)
from dbt.adapters.maxcompute.external_catalog import ExternalCatalogMetadata
from dbt.adapters.maxcompute.network import retry_network
from dbt.adapters.maxcompute.relation import MaxComputeRelation
from dbt.adapters.events.logging import AdapterLogger
from dbt.adapters.maxcompute.python_submissions import (
    MaxFramePythonJobHelper,
    MaxFrameSubmissionResult,
)
from dbt.adapters.maxcompute.python_udfs import (
    MaxComputePythonUDFManager,
    MaxComputePythonUDFSpec,
)

from dbt.adapters.maxcompute.relation_configs._partition import PartitionConfig
from dbt.adapters.maxcompute.relation_configs._materialized_view import (
    MaxComputeMaterializedViewConfig,
)
from dbt.adapters.maxcompute.utils import (
    is_schema_not_found,
    quote_string,
    quote_ref,
    retry_on_transport_error,
    table_comment_text,
)

logger = AdapterLogger("MaxCompute")

# How far the incremental/snapshot column-widening pass is allowed to go. `bounded` is the
# default: a widening keeps the column's family and its declared bound. `widen` additionally
# turns a bounded column into unbounded `string` when the incoming column has no bound --
# the only way to keep such a value, and one MaxCompute cannot undo. `off` restores the
# pre-fix behaviour of never touching the target schema.
EXPAND_COLUMN_TYPES_BOUNDED = "bounded"
EXPAND_COLUMN_TYPES_WIDEN = "widen"
EXPAND_COLUMN_TYPES_OFF = "off"
EXPAND_COLUMN_TYPES_MODES = {
    EXPAND_COLUMN_TYPES_BOUNDED,
    EXPAND_COLUMN_TYPES_WIDEN,
    EXPAND_COLUMN_TYPES_OFF,
}


@dataclass
class MaxComputeConfig(AdapterConfig):
    partitionColumns: Optional[List[Dict[str, str]]] = None
    partitions: Optional[List[str]] = None
    partition_values: Optional[Dict[str, str | int]] = None
    merge_update_condition: Optional[str] = None

    primaryKeys: Optional[List[Dict[str, str]]] = None
    sqlHints: Optional[Dict[str, str]] = None
    tblProperties: Optional[Dict[str, str]] = None

    submission_method: Optional[str] = None
    timeout: Optional[int] = None
    maxframe_quota_name: Optional[str] = None
    maxframe_retries: Optional[int] = None


class MaxComputeAdapter(SQLAdapter):
    RELATION_TYPES = {
        "TABLE": RelationType.Table,
        "VIEW": RelationType.View,
        "MATERIALIZED_VIEW": RelationType.MaterializedView,
        "EXTERNAL": RelationType.External,
    }

    ConnectionManager = MaxComputeConnectionManager
    Relation = MaxComputeRelation
    Column = MaxComputeColumn
    AdapterSpecificConfigs = MaxComputeConfig

    CONSTRAINT_SUPPORT = {
        ConstraintType.check: ConstraintSupport.NOT_SUPPORTED,
        ConstraintType.not_null: ConstraintSupport.ENFORCED,
        ConstraintType.unique: ConstraintSupport.NOT_SUPPORTED,
        ConstraintType.primary_key: ConstraintSupport.NOT_SUPPORTED,
        ConstraintType.foreign_key: ConstraintSupport.NOT_SUPPORTED,
    }

    _capabilities: CapabilityDict = CapabilityDict(
        {
            Capability.TableLastModifiedMetadata: CapabilitySupport(support=Support.Full),
            Capability.SchemaMetadataByRelations: CapabilitySupport(support=Support.Full),
        }
    )

    def __init__(self, config, mp_context: SpawnContext) -> None:
        super().__init__(config, mp_context)
        self.connections: MaxComputeConnectionManager = self.connections
        self._external_catalog = ExternalCatalogMetadata()
        self._unavailable_comment_endpoints: set[tuple[str, str]] = set()

    @available.parse_none
    def export_semantic_package(
        self,
        name,
        timezone,
        join_type,
        manifest=None,
        output=None,
        maxc="maxc",
        config=None,
        namespace=None,
        user_agent=None,
        overwrite=False,
        replace_sections=False,
    ):
        """Prepare a local semantic proposal from the current dbt project's artifacts."""
        from pathlib import Path
        from dbt.adapters.maxcompute.semantic.export import MaxcClient, export_semantic
        from dbt.adapters.maxcompute.semantic.files import ValidationError

        root = Path(self.config.project_root)
        target = root / self.config.target_path

        def project_path(value, default):
            candidate = Path(value) if value is not None else default
            return str(candidate if candidate.is_absolute() else root / candidate)

        try:
            return export_semantic(
                MaxcClient(
                    maxc, project_path(config, root) if config else None, user_agent, namespace
                ),
                name,
                manifest=project_path(manifest, target / "semantic_manifest.json"),
                output=project_path(output, target / "maxagent-semantic-proposal.json"),
                timezone=timezone,
                join_type=join_type,
                overwrite=overwrite,
                replace_sections=replace_sections,
            )
        except (ValidationError, OSError) as exc:
            raise DbtRuntimeError(str(exc)) from exc

    @available.parse_none
    def import_semantic_package(
        self,
        name,
        revision,
        output,
        table_prefix,
        time_spine_start,
        time_spine_end,
        project_name="semantic_import",
        maxc="maxc",
        config=None,
        namespace=None,
        user_agent=None,
        entity_names=None,
        time_mapping=None,
        primary_keys=None,
        totals_only=None,
        unkeyed_models=None,
    ):
        """Generate a new dbt project from a fixed Published semantic package."""
        from pathlib import Path
        from dbt.adapters.maxcompute.semantic.export import MaxcClient
        from dbt.adapters.maxcompute.semantic.files import ValidationError

        try:
            from dbt.adapters.maxcompute.semantic.import_project import import_semantic
        except ImportError as exc:
            raise DbtRuntimeError(
                'Install converter dependencies with pip install "dbt-maxcompute[semantic]".'
            ) from exc

        root = Path(self.config.project_root)
        try:
            return import_semantic(
                MaxcClient(
                    maxc,
                    root / Path(config).expanduser() if config else None,
                    user_agent,
                    namespace,
                ),
                name,
                revision=revision,
                output=str(root / Path(output).expanduser()),
                project_name=project_name,
                table_prefix=table_prefix,
                time_spine_start=time_spine_start,
                time_spine_end=time_spine_end,
                entity_names=entity_names,
                time_mapping=time_mapping,
                primary_keys=primary_keys,
                totals_only=totals_only,
                unkeyed_models=unkeyed_models,
            )
        except (ValidationError, OSError, TypeError) as exc:
            raise DbtRuntimeError(str(exc)) from exc

    def get_odps_client(self) -> ODPS:
        conn = self.acquire_connection()
        return conn.handle.odps

    @available.parse_none
    def is_external_catalog_project(self, database: str) -> bool:
        return self._external_catalog.is_bound(self.get_odps_client(), database)

    @available
    def epv2_partition_values(
        self, partition_by: Optional[PartitionConfig], partition_values: Any
    ) -> Dict[str, str]:
        if partition_by is None or not partition_by.fields or partition_by.auto_partition():
            raise DbtRuntimeError("EP v2 incremental models require static partition_by columns.")
        if not isinstance(partition_values, dict) or not all(
            isinstance(key, str) for key in partition_values
        ):
            raise DbtRuntimeError("EP v2 incremental models require a partition_values mapping.")
        values = {key.lower(): value for key, value in partition_values.items()}
        fields = partition_by.fields
        if len(values) != len(partition_values) or sorted(values) != sorted(
            field.lower() for field in fields
        ):
            raise DbtRuntimeError("partition_values must specify every partition_by column once.")
        if any(type(value) not in (str, int) or value == "" for value in values.values()):
            raise DbtRuntimeError("partition_values must contain nonempty strings or integers.")
        return {field.lower(): str(values[field.lower()]) for field in fields}

    @available
    def epv2_new_partition_write(
        self, relation: MaxComputeRelation, partition_values: Dict[str, str]
    ) -> Tuple[List[str], List[str]]:
        columns = self.get_columns_in_relation(relation)
        partition_columns = [column for column in columns if column.is_partition]
        if not partition_columns or [column.name.lower() for column in partition_columns] != list(
            partition_values
        ):
            raise DbtRuntimeError(
                f"EP v2 partition_by must match the partition columns of {relation} in order."
            )
        values = {}
        fixed_char_fields = set()
        assignments = []
        for column in partition_columns:
            key = column.name.lower()
            if not (column.is_integer() or column.is_string()):
                raise DbtRuntimeError(
                    f"EP v2 does not support static partition column {key} of type {column.data_type}."
                )
            data_type = column.table_column.type
            try:
                value = str(validate_value(partition_values[key], data_type))
            except (TypeError, ValueError) as exc:
                raise DbtRuntimeError(
                    f"Invalid partition_values entry for {key} of type {column.data_type}."
                ) from exc
            if isinstance(data_type, Char):
                fixed_char_fields.add(key)
                value = value.rstrip(" ")
            values[key] = value
            literal = value if column.is_integer() else f"'{escape_odps_string(value)}'"
            assignments.append(f"{quote_ref(key)}={literal}")
        self._external_catalog.require_new_partition(
            self.get_odps_client(),
            relation.project,
            relation.schema or "default",
            relation.identifier,
            values,
            fixed_char_fields,
        )
        return [column.name for column in columns if not column.is_partition], assignments

    @staticmethod
    def _python_udf_config_values(value: Any, field_name: str) -> Tuple[str, ...]:
        if value is None:
            return ()
        if not isinstance(value, (list, tuple)):
            raise DbtRuntimeError(f"MaxCompute Python UDF config {field_name!r} must be a list")
        return tuple(str(item) for item in value)

    @available
    def create_or_update_python_udf(
        self,
        relation: MaxComputeRelation,
        compiled_code: str,
        argument_types: List[str],
        return_type: str,
        entry_point: str,
        runtime_version: str,
        function_type: str,
        packages: Optional[List[str]] = None,
        resources: Optional[List[str]] = None,
        python_libraries: Optional[List[str]] = None,
    ) -> Dict[str, str]:
        spec = MaxComputePythonUDFSpec(
            function_name=relation.identifier,
            project=relation.database,
            schema=relation.schema,
            compiled_code=compiled_code,
            argument_types=self._python_udf_config_values(argument_types, "argument_types"),
            return_type=return_type,
            entry_point=entry_point,
            runtime_version=runtime_version,
            function_type=function_type,
            packages=self._python_udf_config_values(packages, "packages"),
            resources=self._python_udf_config_values(resources, "resources"),
            python_libraries=self._python_udf_config_values(python_libraries, "python_libraries"),
        )
        result = MaxComputePythonUDFManager(self.get_odps_client(), logger=logger).deploy(spec)
        if result["runtime_version"] == "cp37":
            logger.warning(
                "MaxCompute Python UDF was declared for legacy cp37. Function "
                "runtime selection is session-scoped, so SQL that calls it must "
                "override odps.sql.python.version=cp37."
            )
        logger.info(
            f"MaxCompute Python UDF {relation.render()} {result['action']} "
            f"with signature {result['signature']} on {result['runtime_version']}"
        )
        return result

    @property
    def default_python_submission_method(self) -> str:
        configured_method = getattr(
            self.connections.profile.credentials, "submission_method", None
        )
        return configured_method or "maxframe"

    @property
    def python_submission_helpers(self) -> Dict[str, Type[PythonJobHelper]]:
        return {"maxframe": MaxFramePythonJobHelper}

    def generate_python_submission_response(self, submission_result: Any) -> AdapterResponse:
        if isinstance(submission_result, MaxFrameSubmissionResult):
            # LogView URLs contain temporary access tokens, so expose the
            # stable session identifier without serializing the URL into dbt
            # artifacts or event logs. The session remains useful even when
            # LogView address generation is unavailable.
            message = f"OK (MaxFrame session: {submission_result.run_id})"
            return AdapterResponse(
                _message=message,
                code=submission_result.compiled_code,
                query_id=submission_result.run_id,
            )
        return AdapterResponse(_message="OK")

    @available.parse_none
    def valid_snapshot_target(
        self, relation: MaxComputeRelation, column_names: Optional[Dict[str, str]] = None
    ) -> None:
        """dbt calls this when the snapshot table already exists.

        MaxCompute closes out an expired snapshot version with a ``merge into``,
        and ``merge into`` only runs on a transactional table.  Checking the
        table's own metadata here stops the run before the staging table is
        built and names the property to change, instead of leaving the user
        with a server error in the middle of the materialization.  See
        ``docs/snapshot-support.md``.
        """
        super().valid_snapshot_target(relation, column_names)
        table = self.get_odps_table_by_relation(relation)
        # None means "this table's shape is not something we can read"
        # (external table, view, older pyodps).  Unknown is not a reason to
        # reject a target the user may well be able to snapshot.
        transactional = getattr(table, "is_transactional", None) if table else None
        if transactional is False:
            raise DbtRuntimeError(
                f"Snapshot target {relation.render()} is a non-transactional "
                "MaxCompute table. dbt keeps snapshot history by merging "
                "expired versions, and MERGE INTO only runs on transactional "
                "tables, so this target cannot hold snapshot history. Drop it "
                "and let dbt create the snapshot table (dbt creates it "
                "transactional), or recreate it with "
                'TBLPROPERTIES("transactional"="true").'
            )
        # A primary key on the *data* collides with snapshot history: the
        # expired version and the new current version of one unique key have to
        # coexist, and an upsert-by-key merge replaces the row instead of adding
        # the second version, which leaves the record with no current version at
        # all (measured on a live project).  A key on the snapshot's own version
        # id is harmless - that column is already unique per version - so only
        # the data-column case is refused.
        # Leftover staging helper columns: the pre-fix materialization could add
        # dbt_change_type / dbt_unique_key_1/2 to the snapshot table itself, and
        # such a table can never be snapshotted again - the staging query aliases
        # those same names over `select *` and MaxCompute refuses it as ambiguous.
        # Refuse it with the one-line remedy instead of that error storm.
        # One metadata read: the table object we already fetched carries the
        # columns, so the leftover check does not need a second query.
        table_columns = getattr(getattr(table, "table_schema", None), "columns", None) or []
        leftover = [
            str(column.name)
            for column in table_columns
            if str(column.name).lower() == "dbt_change_type"
            or str(column.name).lower().startswith("dbt_unique_key")
        ]
        if leftover:
            raise DbtRuntimeError(
                f"Snapshot target {relation.render()} contains staging columns "
                f"({', '.join(leftover)}), which an older version of this adapter "
                "could add to a snapshot table. They make every later run fail with "
                '"column ... is ambiguous" inside MaxCompute. Drop those columns '
                "(`alter table ... drop columns`) or move the snapshot to a new "
                "target; current versions no longer add them."
            )
        primary_key = getattr(table, "primary_key", None) if table else None
        scd_id = (column_names or {}).get("dbt_scd_id", "dbt_scd_id").lower()
        key_columns = [str(column).lower() for column in (primary_key or [])]
        # A composite key containing the version id also distinguishes every
        # historical version; additional data columns do not undo uniqueness.
        if key_columns and scd_id not in key_columns:
            raise DbtRuntimeError(
                f"Snapshot target {relation.render()} has a primary key "
                f"({', '.join(key_columns)}). A snapshot keeps the expired version "
                "and the current version of one unique key side by side, which "
                "that key forbids: MaxCompute merges by key and the record ends "
                "up with no current version. Let dbt create the snapshot table "
                "(it creates one without a primary key), or point the snapshot "
                "at a different target with the 'to' config."
            )

    @available.parse_none
    def get_odps_table_by_relation(
        self, relation: MaxComputeRelation, retry_times=1
    ) -> Optional[odps.models.Table]:
        # Sometimes the newly created table will be judged as not existing, so add retry to obtain it.
        for i in range(retry_times):
            try:
                table = self.get_odps_client().get_table(
                    relation.identifier, relation.project, relation.schema
                )
                retry_network(table.reload, "column metadata")
                return table
            except NoSuchObject:
                logger.info(f"Table {relation.render()} does not exist, retrying...")
                time.sleep(10)
                continue
        logger.warning(f"Table {relation.render()} does not exist.")
        return None

    @available.parse_none
    def materialized_view_config_changes(
        self, existing_relation: MaxComputeRelation, relation_config
    ) -> Optional[Dict[str, Any]]:
        """Compare the new model config against the existing MV's persisted
        metadata. Return None when they match (so dbt-core takes the refresh
        path), or a non-empty dict describing what changed (so dbt-core takes
        the apply/replace path).

        We only diff fields that MaxCompute reliably reports back via
        PyODPS — lifecycle, comment, disable_rewrite, partition fields.
        Fields the user did not set (None in the new config) are ignored
        so an unset value never drifts against the ODPS default.
        """
        table = self.get_odps_table_by_relation(existing_relation, 3)
        if table is None:
            # Existing relation vanished between cache build and check.
            # Force the replace path so the MV gets re-created.
            return {"missing": True}

        new_config = MaxComputeMaterializedViewConfig.from_relation_config(relation_config)
        existing_config = MaxComputeMaterializedViewConfig.from_dict(
            MaxComputeMaterializedViewConfig.parse_mc_table(table)
        )

        changes: Dict[str, Any] = {}
        if new_config.lifecycle is not None and new_config.lifecycle != existing_config.lifecycle:
            changes["lifecycle"] = (existing_config.lifecycle, new_config.lifecycle)
        if (
            new_config.table_comment is not None
            and new_config.table_comment != existing_config.table_comment
        ):
            changes["table_comment"] = (existing_config.table_comment, new_config.table_comment)
        if new_config.disable_rewrite != existing_config.disable_rewrite:
            changes["disable_rewrite"] = (
                existing_config.disable_rewrite,
                new_config.disable_rewrite,
            )

        new_pfields = tuple(new_config.partition_by.fields) if new_config.partition_by else ()
        existing_pfields = (
            tuple(existing_config.partition_by.fields) if existing_config.partition_by else ()
        )
        if new_pfields != existing_pfields:
            changes["partition_by"] = (existing_pfields, new_pfields)

        return changes or None

    ###
    # Implementations of abstract methods
    ###
    def get_relation(
        self, database: str, schema: str, identifier: str
    ) -> Optional[MaxComputeRelation]:
        client = self.get_odps_client()
        if self._external_catalog.is_bound(client, database):
            schema = schema or "default"
            metadata = self._external_catalog.describe_table(client, database, schema, identifier)
            if metadata is None:
                return None
            return self.Relation.create(
                database=database, schema=schema, identifier=identifier, type=RelationType.Table
            )
        odpsTable = client.get_table(identifier, database, schema)
        try:
            retry_network(odpsTable.reload, "relation metadata")
        except NoSuchObject:
            return None
        return MaxComputeRelation.from_odps_table(odpsTable)

    @classmethod
    def date_function(cls) -> str:
        return "current_timestamp()"

    @classmethod
    def is_cancelable(cls) -> bool:
        return True

    def drop_relation(self, relation: MaxComputeRelation) -> None:
        is_cached = self._schema_is_cached(relation.database, relation.schema)
        if is_cached:
            self.cache_dropped(relation)
        if relation.table is None:
            return
        logger.debug(f"Dropping relation {relation.render()}")
        if relation.is_function:
            MaxComputePythonUDFManager(self.get_odps_client(), logger=logger).drop(
                relation.identifier, relation.project, relation.schema
            )
        elif relation.is_view or relation.is_materialized_view:
            self.get_odps_client().delete_view(
                relation.identifier, relation.project, True, relation.schema
            )
        else:
            self.get_odps_client().delete_table(
                relation.identifier, relation.project, True, relation.schema
            )

    def get_columns_in_relation(self, relation: MaxComputeRelation):
        logger.debug(f"get_columns_in_relation: {relation.render()}")
        client = self.get_odps_client()
        if self._external_catalog.is_bound(client, relation.project):
            metadata = self._external_catalog.describe_table(
                client, relation.project, relation.schema or "default", relation.identifier
            )
            return self._external_catalog.columns(metadata) if metadata is not None else []
        odps_table = self.get_odps_table_by_relation(relation, 3)
        if not odps_table:
            return []
        # A primary key or a partition column cannot be re-typed on MaxCompute, so the
        # columns carrying those roles are recorded: the widening pass must leave them
        # alone instead of submitting a DDL the server rejects.
        primary_keys = {
            str(name).lower() for name in (getattr(odps_table, "primary_key", None) or [])
        }
        columns = [
            MaxComputeColumn.from_odps_column(
                column, is_primary_key=column.name.lower() in primary_keys
            )
            for column in odps_table.table_schema.simple_columns
        ]
        # Include non-auto partition columns so callers that build INSERT/MERGE
        # column lists (e.g. maxcompute__get_merge_sql) emit the partition field.
        # Auto-partition columns (those with a generateExpression, e.g.
        # trunc_time(...)) are derived by MaxCompute and must NOT appear in
        # INSERT column lists.
        for partition_column in odps_table.table_schema._partitions or []:
            if getattr(partition_column, "_generate_expression", None):
                continue
            columns.append(MaxComputeColumn.from_odps_column(partition_column, is_partition=True))
        return columns

    @classmethod
    def _widened_string_type(
        cls, target: MaxComputeColumn, source: MaxComputeColumn, mode: str
    ) -> Optional[str]:
        # (mode constants and what they mean are declared next to `logger`, above)
        """The type to widen `target` to so `source` fits, or None to keep it as declared.

        `can_expand_to` already decided that a widening is needed and allowed; this picks
        how far the model's `expand_column_types` mode lets it go.
        """
        if not target.can_expand_to(source):
            return None
        source_size = source.declared_size()
        if source_size is None:
            # Unbounded incoming column. The only widening that can hold an unknown
            # length is dropping the declared bound, and MaxCompute cannot put that
            # bound back (`string -> varchar(n)` is rejected) -- so it is opt-in, not the
            # default, and the caller reports the truncation when the model declines.
            return "string" if mode == EXPAND_COLUMN_TYPES_WIDEN else None
        # Stay inside the declared family while that family can still hold the width:
        # `char(n)` and `varchar(n)` are not interchangeable for the values a column
        # already contains.
        if target.dtype.lower().startswith("char") and source_size <= CHAR_MAX_SIZE:
            return f"char({source_size})"
        if source_size > VARCHAR_MAX_SIZE:
            return "string" if mode == EXPAND_COLUMN_TYPES_WIDEN else None
        return f"varchar({source_size})"

    @classmethod
    def _widening_decline_reason(
        cls, target: MaxComputeColumn, source: MaxComputeColumn, mode: str
    ) -> Optional[str]:
        """Why a column that will truncate was left alone, phrased for a log line."""
        blocked = target.widening_blocked_because()
        if blocked is not None:
            return f"MaxCompute will not re-type it because {blocked}"
        source_size = source.declared_size()
        if mode == EXPAND_COLUMN_TYPES_BOUNDED and (
            source_size is None or source_size > VARCHAR_MAX_SIZE
        ):
            return (
                "the model keeps its declared width (expand_column_types='bounded' is the "
                "default; set it to 'widen' to give the column up instead of the value)"
            )
        return None

    @available.parse_none
    def expand_target_column_types(
        self, from_relation, to_relation, mode: str = EXPAND_COLUMN_TYPES_BOUNDED
    ) -> None:
        """Widen `to_relation`'s string columns so merging `from_relation` in fits.

        dbt-core runs this pass before an incremental append, a merge, and a snapshot
        upsert. On MaxCompute it is the only place a guard can still work: an over-long
        value inserted into a `varchar(n)` column *succeeds* and keeps n characters, so
        once the insert has run, the data is gone. Narrowing is not a risk to guard
        against here -- the server rejects a `change column` that could lose characters
        -- which is why a widening can be submitted without asking first.

        `expand_column_types` on the model chooses how far to go:

        * `bounded` (default) -- widen inside the declared family, and keep the bound;
        * `widen` -- also give the bound up to unbounded `string` when the incoming
          column has no bound, which is the only way to keep such a value;
        * `off` -- leave the target schema alone (the pre-fix behaviour).

        A declined widening is not a silent one: the column is named in a warning, with
        the value length it cannot hold.

        Columns the server will not re-type (primary key, partition) are skipped, not
        attempted: a rejected DDL would fail a run that is green today. They are reported
        instead, because the alternative is losing characters without a word.
        """
        if mode not in EXPAND_COLUMN_TYPES_MODES:
            raise DbtRuntimeError(
                "`expand_column_types` must be one of: {}".format(
                    ", ".join(sorted(EXPAND_COLUMN_TYPES_MODES))
                )
            )
        if mode == EXPAND_COLUMN_TYPES_OFF:
            return
        for relation_name, relation in (
            ("from_relation", from_relation),
            ("to_relation", to_relation),
        ):
            if not isinstance(relation, self.Relation):
                raise MacroArgTypeError(
                    method_name="expand_target_column_types",
                    arg_name=relation_name,
                    got_value=relation,
                    expected_type=self.Relation,
                )
        incoming = {c.name.lower(): c for c in self.get_columns_in_relation(from_relation)}
        targets = {c.name.lower(): c for c in self.get_columns_in_relation(to_relation)}
        for name, source_column in incoming.items():
            target_column = targets.get(name)
            if target_column is None:
                continue  # a new column: `on_schema_change` is the one that adds it
            new_type = self._widened_string_type(target_column, source_column, mode)
            if new_type:
                logger.info(
                    f"Widening {to_relation.render()} column {target_column.name} "
                    f"from {target_column.dtype} to {new_type}"
                )
                self.alter_column_type(to_relation, target_column.name, new_type)
                continue
            if not target_column.will_truncate(source_column):
                continue  # it fits, so there is nothing to report
            reason = self._widening_decline_reason(target_column, source_column, mode)
            if reason:
                logger.warning(
                    f"{to_relation.render()}: "
                    f"{target_column.widening_notice(source_column, reason)}"
                )

    def create_schema(self, relation: MaxComputeRelation) -> None:
        logger.debug(f"create_schema: '{relation.project}.{relation.schema}'")

        # Although the odps client has a check schema exist method, it will have a considerable delay,
        # so that it is impossible to judge how many seconds it should wait.
        # The same purpose is achieved by directly deleting and capturing the schema does not exist exception.

        try:
            self.get_odps_client().create_schema(relation.schema, relation.database)
        except ODPSError as e:
            if is_schema_not_found(e):
                return
            else:
                raise e

    def drop_schema(self, relation: MaxComputeRelation) -> None:
        logger.debug(f"drop_schema: '{relation.database}.{relation.schema}'")

        # Although the odps client has a check schema exist method, it will have a considerable delay,
        # so that it is impossible to judge how many seconds it should wait.
        # The same purpose is achieved by directly deleting and capturing the schema does not exist exception.

        try:
            self.cache.drop_schema(relation.database, relation.schema)
            functions = list(
                self.get_odps_client().list_functions(
                    project=relation.database, schema=relation.schema
                )
            )
            function_manager = MaxComputePythonUDFManager(self.get_odps_client(), logger=logger)
            for function in functions:
                retry_on_transport_error(
                    lambda function=function: function_manager.drop(
                        function.name, relation.database, relation.schema
                    )
                )
            for child_relation in self.list_relations_without_caching(relation):
                retry_on_transport_error(
                    lambda child_relation=child_relation: self.drop_relation(child_relation)
                )
            retry_on_transport_error(
                lambda: self.get_odps_client().delete_schema(relation.schema, relation.database)
            )
        except ODPSError as e:
            if is_schema_not_found(e):
                return
            else:
                raise e

    def list_relations_without_caching(
        self,
        schema_relation: MaxComputeRelation,
    ) -> List[MaxComputeRelation]:
        logger.debug(f"list_relations_without_caching: {schema_relation}")
        client = self.get_odps_client()
        database = schema_relation.database
        schema = schema_relation.schema
        if self._external_catalog.is_bound(client, database):
            schema = schema or "default"
            return [
                self.Relation.create(
                    database=database, schema=schema, identifier=name, type=RelationType.Table
                )
                for name in self._external_catalog.list_tables(client, database, schema)
            ]
        try:
            relations = []
            results = client.list_tables(project=database, schema=schema)
            for table in results:
                for i in range(3):
                    try:
                        retry_network(table.reload, "relation cache")
                        relations.append(MaxComputeRelation.from_odps_table(table))
                        break
                    except NoSuchObject:
                        if i == 2:
                            logger.debug(f"Table {table.name} does not exist, skip it.")
                        else:
                            time.sleep(5)
            return relations
        except ODPSError as e:
            if is_schema_not_found(e):
                return []
            else:
                logger.error(f"Error in list_relations_without_caching: {str(e)}")
                raise e

    @classmethod
    def quote(cls, identifier):
        return "`{}`".format(identifier)

    def list_schemas(self, database: str) -> List[str]:
        database = database.split(".")[0]
        database = database.strip("`")
        client = self.get_odps_client()
        if self._external_catalog.is_bound(client, database):
            res = self._external_catalog.list_schemas(client, database)
        else:
            res = [schema.name for schema in client.list_schemas(database)]

        logger.debug(f"list_schemas: {res}")
        return res

    def check_schema_exists(self, database: str, schema: str) -> bool:
        database = database.strip("`")
        schema = schema.strip("`")
        client = self.get_odps_client()
        if self._external_catalog.is_bound(client, database):
            schema_exist = schema in self._external_catalog.list_schemas(client, database)
        else:
            time.sleep(10)
            schema_exist = client.exist_schema(schema, database)
        logger.debug(f"check_schema_exists: {database}.{schema}, answer is {schema_exist}")
        return schema_exist

    def _get_one_catalog(
        self,
        information_schema: InformationSchema,
        schemas: Set[str],
        used_schemas: FrozenSet[Tuple[str, str]],
    ) -> "agate.Table":
        relations = []
        client = self.get_odps_client()
        schema_names = {schema.casefold() for schema in schemas}
        # MaxCompute groups catalog requests under SYSTEM_CATALOG.INFORMATION_SCHEMA.
        # The used schemas retain the project for each source and model.
        for database, schema in used_schemas:
            if database is None or schema is None or schema.casefold() not in schema_names:
                continue
            if self._external_catalog.is_bound(client, database):
                schema_relation = self.Relation.create(database=database, schema=schema)
                relations.extend(self.list_relations_without_caching(schema_relation))
            else:
                for odps_table in client.list_tables(project=database, schema=schema):
                    relations.append(MaxComputeRelation.from_odps_table(odps_table))
        return self._get_one_catalog_by_relations(information_schema, relations, used_schemas)

    def _get_one_catalog_by_relations(
        self,
        information_schema: InformationSchema,
        relations: List[MaxComputeRelation],
        used_schemas: FrozenSet[Tuple[str, str]],
    ) -> "agate.Table":
        sql_column_names = [
            "table_database",
            "table_schema",
            "table_name",
            "table_type",
            "table_comment",
            "column_name",
            "column_type",
            "column_index",
            "column_comment",
            "table_owner",
        ]

        sql_rows = []
        dropped_relations: List[str] = []

        for relation in relations:
            table_database = relation.project
            table_schema = relation.schema
            table_name = relation.table

            client = self.get_odps_client()
            if self._external_catalog.is_bound(client, table_database):
                metadata = self._external_catalog.describe_table(
                    client, table_database, table_schema or "default", table_name
                )
                if metadata is None:
                    dropped_relations.append(relation.render())
                    continue
                table_type = "TABLE"
                table_comment = metadata.get("TableComment")
                table_owner = metadata.get("Owner")
                columns = [
                    (column.name, column.table_column.type.name, column.comment)
                    for column in self._external_catalog.columns(metadata)
                    if not column.is_partition
                ]
            else:
                odps_table = self.get_odps_table_by_relation(relation, 10)
                if not odps_table:
                    dropped_relations.append(relation.render())
                    continue
                if odps_table.is_virtual_view:
                    table_type = "VIEW"
                elif odps_table.is_materialized_view:
                    table_type = "MATERIALIZED_VIEW"
                else:
                    table_type = "TABLE"
                table_comment = table_comment_text(odps_table.comment)
                table_owner = odps_table.owner
                columns = [
                    (column.name, column.type.name, column.comment)
                    for column in odps_table.table_schema.simple_columns
                ]
            for column_index, (column_name, column_type, column_comment) in enumerate(columns, 1):
                sql_rows.append(
                    (
                        table_database,
                        table_schema,
                        table_name,
                        table_type,
                        table_comment,
                        column_name,
                        column_type,
                        column_index,
                        column_comment,
                        table_owner,
                    )
                )

        if dropped_relations:
            self._report_catalog_dropped_relations(dropped_relations)

        table_instance = Table(sql_rows, column_names=sql_column_names)
        results = self._catalog_filter_table(table_instance, used_schemas)
        return results

    def _report_catalog_dropped_relations(self, dropped_relations: List[str]) -> None:
        """Surface relations scheduled for the catalog whose metadata stayed unreadable.

        By default the catalog build still succeeds (unchanged exit semantics) but
        names every skipped relation in a warning. With `catalog_strict_metadata:
        true` in the profile the build fails instead, and the exception is collected
        by dbt-core into catalog.json `errors`, making the gap visible in the docs.
        """
        detail = ", ".join(dropped_relations)
        if self._catalog_strict_metadata_enabled():
            raise DbtRuntimeError(
                f"catalog_strict_metadata is enabled and {len(dropped_relations)} "
                f"relation(s) were listed for the catalog but stayed unreadable after "
                f"retries: {detail}. Fix access to their metadata, or disable "
                f"catalog_strict_metadata to skip them with a warning."
            )
        logger.warning(
            f"Catalog skipped {len(dropped_relations)} relation(s) whose metadata "
            f"stayed unreadable after retries: {detail}. They are missing from "
            f"catalog.json; set catalog_strict_metadata: true in the profile to fail "
            f"the catalog instead of skipping them."
        )

    def _catalog_strict_metadata_enabled(self) -> bool:
        credentials = getattr(getattr(self, "config", None), "credentials", None)
        return bool(getattr(credentials, "catalog_strict_metadata", False))

    # MaxCompute does not support transactions
    def clear_transaction(self) -> None:
        pass

    @classmethod
    def convert_text_type(cls, agate_table: "agate.Table", col_idx: int) -> str:
        return "string"

    @classmethod
    def convert_number_type(cls, agate_table: "agate.Table", col_idx: int) -> str:
        decimals = agate_table.aggregate(agate.MaxPrecision(col_idx))
        return "decimal" if decimals else "bigint"

    @classmethod
    def convert_integer_type(cls, agate_table: "agate.Table", col_idx: int) -> str:
        return "bigint"

    @classmethod
    def convert_datetime_type(cls, agate_table: "agate.Table", col_idx: int) -> str:
        # use timestamp but not timestamp_ntz because there is a problem with HashJoin for TIMESTAMP_NTZ type.
        return "timestamp"

    @classmethod
    def convert_time_type(cls, agate_table: "agate.Table", col_idx: int) -> str:
        # use timestamp but not timestamp_ntz because there is a problem with HashJoin for TIMESTAMP_NTZ type.
        return "timestamp"

    @available.parse(lambda *a, **k: [])
    def get_column_schema_from_query(self, sql: str) -> List[MaxComputeColumn]:
        """Get a list of the Columns with names and data types from the given sql."""
        _, cursor = self.connections.add_select_query(sql)
        columns = [
            self.Column.create(column_name, column_type_code)
            # https://peps.python.org/pep-0249/#description
            for column_name, column_type_code, *_ in cursor.description
        ]
        return columns

    @available.parse(lambda *a, **k: [])
    def get_view_column_definitions_for_docs(
        self, sql: str, column_dict: Dict[str, Dict[str, Any]]
    ) -> List[str]:
        """Probe and render view columns for optional inline documentation."""
        try:
            columns = self.get_column_schema_from_query(sql)
        except (DbtRuntimeError, ODPSError, OSError):
            logger.debug("Could not inspect view columns. Using post-create comments.")
            return []

        if len(columns) == 1 and columns[0].name == "_c0" and columns[0].dtype.lower() == "string":
            # PyODPS uses this placeholder when the result has no column schema.
            return []

        definitions = []
        has_comment = False
        for column in columns:
            definition = quote_ref(column.name)
            comment = column_dict.get(column.name, {}).get("description")
            if comment:
                definition += f" COMMENT {self.quote_string_literal(comment)}"
                has_comment = True
            definitions.append(definition)
        return definitions if has_comment else []

    def timestamp_add_sql(self, add_to: str, number: int = 1, interval: str = "hour") -> str:
        return f"dateadd({add_to}, {number}, '{interval}')"

    def string_add_sql(
        self,
        add_to: str,
        value: str,
        location="append",
    ) -> str:
        if location == "append":
            return f"concat({add_to},'{value}')"
        elif location == "prepend":
            return f"concat('{value}',{add_to})"
        else:
            raise DbtRuntimeError(f'Got an unexpected location value of "{location}"')

    def validate_sql(self, sql: str) -> AdapterResponse:
        validate_sql = "explain " + sql
        res = self.connections.execute(validate_sql)
        return res[0]

    def valid_incremental_strategies(self):
        """The set of standard builtin strategies which this adapter supports out-of-the-box.
        Not used to validate custom strategies defined by end users.
        """
        return [
            "append",
            "merge",
            "delete+insert",
            "insert_overwrite",
            "microbatch",
            "truncate_insert",
        ]

    def calculate_freshness_from_metadata(
        self,
        source: MaxComputeRelation,
        macro_resolver: Optional[MacroResolverProtocol] = None,
    ) -> Tuple[Optional[AdapterResponse], FreshnessResponse]:

        table = self.get_odps_table_by_relation(source)
        max_loaded_at = table.last_data_modified_time
        max_loaded_at = max_loaded_at.replace(tzinfo=pytz.UTC)
        snapshot = datetime.now(tz=pytz.UTC)
        freshness = FreshnessResponse(
            max_loaded_at=max_loaded_at,
            snapshotted_at=snapshot,
            age=(snapshot - max_loaded_at).total_seconds(),
        )
        return None, freshness

    @available.parse_none
    def load_dataframe(
        self,
        database: str,
        schema: str,
        table_name: str,
        agate_table: "agate.Table",
        column_override: Dict[str, str],
        field_delimiter: str,
    ) -> None:
        file_path = agate_table.original_abspath

        timestamp_columns = [key for key, value in column_override.items() if value == "timestamp"]

        for i, column_type in enumerate(agate_table.column_types):
            if isinstance(column_type, agate.data_types.date_time.DateTime):
                timestamp_columns.append(agate_table.column_names[i])

        pd_dataframe = pd.read_csv(
            file_path,
            delimiter=field_delimiter,
            parse_dates=timestamp_columns,
            dtype=np.dtype(object),
        )
        logger.debug(f"Load csv to table {database}.{schema}.{table_name}")
        # make sure target table exist
        for i in range(10):
            try:
                self.get_odps_client().write_table(
                    table_name,
                    pd_dataframe,
                    project=database,
                    schema=schema,
                    create_table=False,
                    create_partition=False,
                )
                break
            except ODPSError:
                logger.info(f"Table {database}.{schema}.{table_name} does not exist, retrying...")
                time.sleep(10)
                continue

    ###
    # Methods about grants
    ###
    @available
    def standardize_grants_dict(self, grants_table: "agate.Table") -> dict:
        """Translate the result of `show grants` (or equivalent) to match the
        grants which a user would configure in their project.

        Ideally, the SQL to show grants should also be filtering:
        filter OUT any grants TO the current user/role (e.g. OWNERSHIP).
        If that's not possible in SQL, it can be done in this method instead.

        :param grants_table: An agate table containing the query result of
            the SQL returned by get_show_grant_sql
        :return: A standardized dictionary matching the `grants` config
        :rtype: dict
        """
        grants_dict: Dict[str, List[str]] = {}
        for row in grants_table:
            grantee = row["grantee"]
            privilege = row["privilege_type"]
            if privilege in grants_dict.keys():
                grants_dict[privilege].append(grantee)
            else:
                grants_dict.update({privilege: [grantee]})
        return grants_dict

    @available.parse_none
    def run_security_sql(
        self,
        sql: str,
    ) -> dict:
        logger.info(f"Run security sql: {sql}")
        o = self.get_odps_client()
        data_dict = o.execute_security_query(sql)

        normalized_dict: Dict[str, List[str]] = {}
        if "ACL" in data_dict and data_dict["ACL"]:
            for entry in data_dict["ACL"][""]:
                if "Action" in entry and "Principal" in entry:
                    for action in entry["Action"]:
                        for principal in entry["Principal"]:
                            # 从 Principal 中提取需要的部分
                            principal_user = principal.split("/")[1].split("(")[
                                0
                            ]  # 获取 user/后的部分
                            principal_user = principal_user.strip()  # 去掉空格
                            normalized_dict[action.lower()] = normalized_dict.get(
                                action.lower(), []
                            ) + [principal_user]

        logger.debug(f"Normalized dict: {normalized_dict}")
        return normalized_dict

    @available
    def parse_partition_by(self, raw_partition_by: Any) -> Optional[PartitionConfig]:
        return PartitionConfig.parse(raw_partition_by)

    @available.parse_none
    def compact_partition(self, relation: MaxComputeRelation, partition_value: str) -> None:
        if not isinstance(partition_value, str) or not re.fullmatch(
            r"[0-9][0-9TtZz:+. -]*", partition_value
        ):
            raise DbtRuntimeError(
                "compact_partition expects an existing time partition value as a string"
            )

        table = self.get_odps_table_by_relation(relation)
        if table is None or not table.is_transactional or len(table.table_schema.partitions) != 1:
            raise DbtRuntimeError(
                f"compact_partition requires a transactional table with one partition column: {relation}"
            )

        partition_column = table.table_schema.partitions[0].name
        table_name = self._compact_relation_name(relation)
        if not re.fullmatch(r"[^\W\d]\w*", partition_column):
            raise DbtRuntimeError(
                "compact_partition requires unquoted project, schema, table, and partition identifiers"
            )
        partition = PartitionSpec({partition_column: partition_value})
        if not table.exist_partition(partition):
            raise DbtRuntimeError(f"Partition {partition} does not exist on {relation}")
        self._execute_compaction(relation, f"{table_name} PARTITION ({partition})")

    @available.parse_none
    def compact_table(
        self, relation: MaxComputeRelation, max_partition_count: Optional[int] = None
    ) -> None:
        if max_partition_count is not None and (
            type(max_partition_count) is not int or max_partition_count <= 0
        ):
            raise DbtRuntimeError(
                "compact_table expects max_partition_count to be a positive integer"
            )
        table_name = self._compact_relation_name(relation)
        table = self.get_odps_table_by_relation(relation)
        if table is None or not table.is_transactional:
            raise DbtRuntimeError(f"compact_table requires a transactional table: {relation}")
        self._execute_compaction(relation, table_name, max_partition_count)

    @staticmethod
    def _compact_relation_name(relation: MaxComputeRelation) -> str:
        parts = (relation.project or "", relation.schema or "", relation.identifier or "")
        if any(not re.fullmatch(r"[^\W\d]\w*", part) for part in parts):
            raise DbtRuntimeError(
                "Compaction requires unquoted project, schema, and table identifiers"
            )
        return ".".join(parts)

    def _execute_compaction(
        self, relation: MaxComputeRelation, target: str, max_partition_count: Optional[int] = None
    ) -> None:
        hints = {"odps.merge.task.mode": "service"}
        if max_partition_count is not None:
            hints["odps.merge.max.partition.count"] = str(max_partition_count)
        # PyODPS recognizes this command only when ALTER starts the statement,
        # so submit it directly without a dbt query comment.
        instance = self.get_odps_client().execute_sql(
            f"ALTER TABLE {target} COMPACT MAJOR", hints=hints, default_schema=relation.schema
        )
        results = instance.get_task_results()
        # The outer instance can succeed while its service task reports an error.
        errors = sorted(set(re.findall(r"\bODPS-\d+\b", "\n".join(map(str, results.values())))))
        if errors or not results:
            detail = ", ".join(errors) if errors else "missing compaction task result"
            raise DbtRuntimeError(
                f"COMPACT MAJOR failed for {target}, instance {instance.id}: {detail}"
            )
        logger.info(f"Compacted {target}, instance {instance.id}")

    @available
    @classmethod
    def mc_render_raw_columns_constraints(
        cls,
        raw_columns: Dict[str, Dict[str, Any]],
        partition_config: Optional[PartitionConfig],
        persist_column_docs: bool = False,
    ) -> List:
        rendered_column_constraints = []
        partition_column = []
        if partition_config and not partition_config.auto_partition():
            partition_column = partition_config.fields

        for v in raw_columns.values():
            if v["name"] in partition_column:
                continue
            col_name = cls.quote(v["name"]) if v.get("quote") else v["name"]
            rendered_column_constraint = [f"{col_name} {v['data_type']}"]
            for con in v.get("constraints", None):
                constraint = cls._parse_column_constraint(con)
                c = cls.process_parsed_constraint(constraint, cls.render_column_constraint)
                if c is not None:
                    rendered_column_constraint.append(c)
            if persist_column_docs and v.get("description"):
                rendered_column_constraint.append(
                    f"COMMENT {cls.quote_string_literal(v['description'])}"
                )
            rendered_column_constraints.append(" ".join(rendered_column_constraint))

        return rendered_column_constraints

    @available
    def run_raw_sql(self, sql: str, configs: Any) -> None:
        hints = {}
        default_schema = None
        if configs is not None:
            default_schema = configs.get("schema")
            if default_schema is not None:
                client_schema = self.get_odps_client().schema
                default_schema = f"{client_schema}_{default_schema.strip()}"
            sql_hints = configs.get("sql_hints")
            if sql_hints:
                hints.update(sql_hints)

        o = self.get_odps_client()
        credentials = self.connections.get_thread_connection().credentials
        model_mode = hints.pop("dbt.execution_mode", None)
        model_quota = hints.pop("dbt.quota_name", None)
        use_maxqa = (model_mode == "maxqa") or (
            model_mode is None and credentials.execution_mode == "maxqa"
        )

        if model_mode == "offline":
            use_maxqa = False

        if use_maxqa:
            quota = model_quota or credentials.quota_name
            fallback = credentials.maxqa_fallback
            offline_quota = credentials.maxqa_fallback_quota
            inst = o.execute_sql_interactive(
                sql=sql,
                hints=hints,
                default_schema=default_schema,
                use_mcqa_v2=True,
                quota_name=quota,
                fallback=fallback,
                offline_quota_name=offline_quota,
            )
        else:
            inst = o.execute_sql(sql=sql, hints=hints, default_schema=default_schema)
        logger.debug(f"Run raw sql: {sql}, instanceId: {inst.id}")

    @available
    @staticmethod
    def quote_string_literal(value: str) -> str:
        return quote_string(value)

    @available
    def view_comment_matches(self, relation: MaxComputeRelation, comment: str) -> bool:
        view = self.get_odps_table_by_relation(relation)
        # GetTable escapes view-level comments, leaving apostrophes unescaped.
        return view is not None and table_comment_text(view.comment) == (comment or None)

    @available.parse(lambda *a, **k: False)
    def persist_table_comments_via_catalog(
        self,
        relation: MaxComputeRelation,
        description: Optional[str],
        column_dict: Dict[str, Dict[str, Any]],
    ) -> bool:
        if not self.config.credentials.catalog_comments:
            return False
        project = relation.database
        try:
            if not project or self.is_external_catalog_project(project):
                return False
        except (ODPSError, OSError, ValueError):
            logger.debug("Could not classify the target catalog before comment update. Using SQL.")
            return False
        return persist_table_comments(
            self.get_odps_client(),
            relation,
            description,
            column_dict,
            self._unavailable_comment_endpoints,
        )

    @available
    def add_comment(self, relation: MaxComputeRelation, comment: str) -> str:
        """
        Add comment to a relation.
        """
        if comment is None:
            return ""
        if relation.is_table:
            sql = f"ALTER TABLE {relation.database}.{relation.schema}.{relation.identifier} SET COMMENT {quote_string(comment)};"
            return sql
        if relation.is_view:
            view_text = self.get_odps_table_by_relation(relation).view_text

            sql = f"CREATE OR REPLACE VIEW {relation.database}.{relation.schema}.{relation.identifier} COMMENT {quote_string(comment)} AS {view_text};"
            return sql
        if relation.is_materialized_view:
            raise DbtRuntimeError("Unsupported set comment to materialized view. ")
        return ""

    @available
    def add_comment_to_column(
        self, relation: MaxComputeRelation, column_name: str, comment: str
    ) -> str:
        """Add a comment to an existing column."""
        if comment is None:
            return ""
        table = self.get_odps_table_by_relation(relation)
        if table is not None:
            for column in table.table_schema.columns:
                if column.name == column_name and column.comment != comment:
                    if relation.is_table or relation.is_view:
                        self._change_column_comment(relation, column_name, quote_string(comment))
                    if relation.is_materialized_view:
                        raise DbtRuntimeError("Unsupported set comment to materialized view. ")
                else:
                    logger.debug(
                        f"The comments for column {column_name} do not need to be modified because the same comments already exist."
                    )
        return ""

    @available
    def add_comments_to_columns(
        self, relation: MaxComputeRelation, column_dict: Dict[str, Dict[str, Any]]
    ) -> None:
        """Reconcile native table or view comments from one metadata read."""
        current_comments = {
            column.name: column.comment for column in self.get_columns_in_relation(relation)
        }
        for column_name, docs in column_dict.items():
            comment = docs.get("description") or ""
            if (
                column_name in current_comments
                and (current_comments[column_name] or "") != comment
            ):
                self._change_column_comment(
                    relation, column_name, self.quote_string_literal(comment)
                )

    def _change_column_comment(
        self, relation: MaxComputeRelation, column_name: str, comment_literal: str
    ) -> None:
        relation_type = "TABLE" if relation.is_table else "VIEW"
        relation_name = f"{relation.database}.{relation.schema}.{relation.identifier}"
        sql = f"ALTER {relation_type} {relation_name} CHANGE COLUMN {quote_ref(column_name)} COMMENT {comment_literal};"
        self.run_raw_sql(sql, None)

    @available
    def get_relations_by_pattern(
        self, schema_pattern: str, table_pattern: str, exclude: str, database: str
    ) -> List[MaxComputeRelation]:
        o = self.get_odps_client()
        results = []

        # 转换模式为正则表达式
        schema_regex = self.sql_like_to_regex(schema_pattern)
        table_regex = self.sql_like_to_regex(table_pattern)
        exclude_regex = self.sql_like_to_regex(exclude)

        # 获取 schemas
        schemas = []
        for schema in o.list_schemas(database):
            if re.fullmatch(schema_regex, schema.name):
                schemas.append(schema)
        logger.debug(f"Found {len(schemas)} schemas matching {schema_regex}")

        # 获取 tables
        for schema in schemas:
            for table in o.list_tables(project=database, schema=schema.name):
                if re.fullmatch(table_regex, table.name):
                    if exclude and re.fullmatch(exclude_regex, table.name):
                        continue
                    table = self.get_relation(database, schema.name, table.name)
                    if table:
                        results.append(table)
        logger.debug(f"Found {len(results)} tables matching {schema_regex}.{table_regex}")

        return results

    @available
    def get_relations_by_prefix(
        self, schema: str, prefix: str, exclude: str, database: str
    ) -> List[MaxComputeRelation]:
        o = self.get_odps_client()
        exclude_regex = self.sql_like_to_regex(exclude)
        results = []
        for table in o.list_tables(project=database, schema=schema, prefix=prefix):
            if exclude and re.fullmatch(exclude_regex, table.name):
                continue
            table = self.get_relation(database, schema, table.name)
            if table:
                results.append(table)
        logger.debug(f"Get tables by pattern({schema}.{prefix}) : {results}")
        return results

    def sql_like_to_regex(self, pattern: str) -> str:
        if not pattern:
            return "^$"
        regex = re.escape(pattern)
        regex = regex.replace("%", ".*").replace("_", ".")
        return f"^{regex}$"
