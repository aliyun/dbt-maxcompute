#!/usr/bin/env bash
# Compile in an isolated directory without sending any query.
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
bin="$(cd "${1:?Usage: check.sh BUILD_DIRECTORY}" && pwd)/bin/dbt"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
cp -R "$root/example" "$work/project"
cd "$work/project"
vars='{"source_project":"lake_example","source_schema":"analytics","source_table":"orders","value_column":"id","partition_column":"ds","partition_value":"2026-01-01","expected_rows":3,"probe_prefix":"mc_probe"}'
env -i PATH="$PATH" HOME="$work" MAXCOMPUTE_ENDPOINT=https://127.0.0.1:1/api \
    MAXCOMPUTE_PROJECT=compute_example MAXCOMPUTE_SCHEMA=default \
    "$bin" compile --no-introspect --profiles-dir . --vars "$vars"
python3 - <<'PY'
import json
from pathlib import Path

nodes = json.loads(Path("target/manifest.json").read_text())["nodes"]
model = nodes["model.maxcompute_external_live.external_counts"]
test = nodes["test.maxcompute_external_live.check_external_counts"]
if "source.maxcompute_external_live.raw.sample" not in model["depends_on"]["nodes"]:
    raise SystemExit("Missing external source")
if model["unique_id"] not in test["depends_on"]["nodes"]:
    raise SystemExit("Missing data test dependency")
sql = next(Path("target/compiled").rglob("external_counts.sql")).read_text()
sql = " ".join(sql.lower().replace("`", "").split())
if "from lake_example.analytics.orders where id is not null and ds = '2026-01-01'" not in sql:
    raise SystemExit("Unexpected source or partition filter")
print("PASS external source, partition predicate and test dependencies")
PY
