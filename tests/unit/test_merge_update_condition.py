from pathlib import Path
from types import SimpleNamespace

import pytest
from dbt.clients.jinja import MacroGenerator
from dbt_common.exceptions import CompilationError, MacroReturn


INCREMENTAL_MACROS = (
    Path(__file__).resolve().parents[2]
    / "dbt/include/maxcompute/macros/materializations/incremental"
)


def load_macro(path, name, context):
    node = SimpleNamespace(
        name=name,
        macro_sql=path.read_text(),
        original_file_path=str(path),
        unique_id=f"macro.dbt_maxcompute.{name}",
    )
    return MacroGenerator(node, context)


def return_from_macro(value):
    raise MacroReturn(value)


def raise_compiler_error(message):
    raise CompilationError(message)


def render_merge(config):
    context = {
        "config": config,
        "adapter": SimpleNamespace(parse_partition_by=lambda config: config),
        "get_quoted_list": lambda names: [f"`{name}`" for name in names],
        "get_quoted_csv": lambda names: ", ".join(f"`{name}`" for name in names),
        "get_merge_update_columns": lambda *_: ["`amount`", "`status`"],
        "return": return_from_macro,
    }
    macro = load_macro(INCREMENTAL_MACROS / "merge.sql", "maxcompute__get_merge_sql", context)
    columns = [SimpleNamespace(name=name) for name in ("id", "amount", "status")]
    sql = macro("target", "stage", ["id"], columns, ["DBT_INTERNAL_DEST.id > 0"])
    return " ".join(sql.split())


def test_merge_condition_only_changes_matched_update():
    default = render_merge({})
    assert default == render_merge({"merge_update_condition": None})
    assert "when matched then update set" in default

    condition = (
        "NOT (DBT_INTERNAL_SOURCE.amount <=> DBT_INTERNAL_DEST.amount)\n"
        "OR NOT (DBT_INTERNAL_SOURCE.status <=> DBT_INTERNAL_DEST.status)"
    )
    guarded = render_merge({"merge_update_condition": condition})
    matched_branch = f"when matched and ( {' '.join(condition.split())} ) then update set"
    assert guarded.replace(matched_branch, "when matched then update set") == default


@pytest.mark.parametrize(
    "config,external,message",
    [
        ({"merge_update_condition": ""}, False, "non-empty SQL expression"),
        ({"merge_update_condition": "  \n"}, False, "non-empty SQL expression"),
        ({"merge_update_condition": False}, False, "non-empty SQL expression"),
        ({"merge_update_condition": "true"}, False, "unique_key"),
        (
            {
                "merge_update_condition": "true",
                "unique_key": "id",
                "incremental_strategy": "append",
            },
            False,
            "merge strategy",
        ),
        ({"merge_update_condition": "true", "unique_key": "id"}, True, "native MaxCompute"),
    ],
)
def test_invalid_merge_condition_config_fails_before_build(config, external, message):
    context = {
        "config": config,
        "adapter": SimpleNamespace(is_external_catalog_project=lambda _: external),
        "this": SimpleNamespace(database="project"),
        "exceptions": SimpleNamespace(raise_compiler_error=raise_compiler_error),
    }
    materialization = load_macro(
        INCREMENTAL_MACROS / "incremental.sql", "materialization_incremental_maxcompute", context
    )
    with pytest.raises(CompilationError, match=message):
        materialization()


def test_merge_reuses_existing_staging_relation_without_sending_empty_sql():
    statements = []
    context = {
        "adapter": SimpleNamespace(
            get_incremental_strategy_macro=lambda *_: lambda _: "merge SQL"
        ),
        "context": {},
        "statement": lambda name, caller: statements.append((name, caller())) or "",
        "mc_expand_target_column_types": lambda *_: None,
        "return": return_from_macro,
    }
    build = load_macro(
        INCREMENTAL_MACROS / "incremental.sql", "mc_generate_incremental_build_sql", context
    )

    assert build(
        "merge", "stage", "target", "select 1", "id", None, None, [], True, None, None
    ) == ("merge SQL")
    assert statements == []
