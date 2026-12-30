# MaxCompute for dbt Core 2.0.15

This experimental source distribution builds a separate Rust CLI and Go ADBC library. Keep existing dbt 1.x virtual environments, profiles and project copies in place. Use the wrapper by absolute path for Core 2. PyPI installation instructions in the parent directory apply to 1.x.

## Build and check

Use a new directory on a development machine with Git, Bash, a C/C++ toolchain, Rust 1.96 with Cargo, Go 1.27, protoc and Python 3. The build needs network access to GitHub, Go modules and crates.io. Allow ample disk space for a Rust development build. Run from this directory.

```sh
export BUILD="$HOME/dbt-mc-core2-preview"
./build.sh "$BUILD"
./check.sh "$BUILD"
```

The build fetches the exact commits below and applies the included Apache-2.0 patches. To inspect the modified trees without compiling, use `./build.sh NEW_DIRECTORY --prepare-only` and review the staged diffs under `src/`.

| Component | Base | Changes |
| --- | --- | --- |
| [dbt Core](https://github.com/dbt-labs/dbt/commit/7315d40b86169f6439d7a7f5dc65027ae27cdc9b) | 2.0.15 | MaxCompute registration, profiles, quoting, metadata and materializations |
| [MaxCompute Go SDK](https://github.com/aliyun/aliyun-odps-go-sdk/commit/e4734e27fd69890a0a3dac92e0e5bbc646f3a780) | e4734e2 | ADBC catalog lookup, external schema discovery, error diagnostics and tests |

The launcher loads the matching driver from the sibling lib directory, enables experimental adapters, and disables automatic driver rebuild, telemetry and version checks. Keep the CLI and driver together. Static analysis is disabled for MaxCompute. This development build uses debug tracing. Use isolated test credentials and keep logs private.

The offline check compiles a source with a partition predicate and verifies the model and test dependencies. It does not contact a warehouse.

## Read an existing external source

The commands below use an ephemeral model. The data test executes its SQL without creating a persistent relation. You can use the external project and schema as the target for this check. Use a stable test table with a scalar column in a readable external project. Bind the DLF catalog and grant access beforehand. See [Paimon DLF external projects](https://help.aliyun.com/zh/maxcompute/paimon-dlf-external-project).

Provide MAXCOMPUTE_ENDPOINT, MAXCOMPUTE_PROJECT and MAXCOMPUTE_SCHEMA for the compute target. Inject ALIBABA_CLOUD_ACCESS_KEY_ID and ALIBABA_CLOUD_ACCESS_KEY_SECRET through your credential provider and include ALIBABA_CLOUD_SECURITY_TOKEN when using STS. Keep credentials out of project files and command arguments.

Copy the example first. Replace the sample identifiers and partition value with trusted test inputs. Omit partition_column and partition_value for an unpartitioned source. Set expected_rows to the independently verified count of non-null values capped at three. A limit does not bound bytes scanned. Keep read_only set to true for this example.

```sh
cp -R example "$BUILD/probe"
cd "$BUILD/probe"
vars='{"source_project":"lake_example","source_schema":"analytics","source_table":"orders","value_column":"id","partition_column":"ds","partition_value":"2026-01-01","expected_rows":3,"read_only":true,"probe_prefix":"mc_probe"}'
"$BUILD/bin/dbt" run-operation check_external_metadata --profiles-dir . --vars "$vars"
"$BUILD/bin/dbt" build --profiles-dir . --vars "$vars"
```

Check both counts against a direct source query. For a persistent result, use a separate native MaxCompute target with create and drop permissions in the same region. Use an unused probe_prefix and check that the target name is free before setting read_only to false. This mode creates a managed table named mc_probe_external_orders with the example prefix and can replace an existing relation. Remove only the table created by your run. Switching back to the 1.x environment does not undo warehouse changes.

## Preview scope

Use this preview for SQL models in isolated test projects. The example reads an existing table. The validation covers a nonempty DLF/Paimon partition with an ephemeral model and a separate native table test with an empty external source. Cross-project view queries failed on a test catalog. BLOB columns are unsupported. External writes, DLF lifecycle management and concurrent partition updates are outside this preview. Check your individual catalog, data access, platform and dbt version before adopting the preview. No production compatibility guarantee is made.
