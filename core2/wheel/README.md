# MaxCompute for dbt Core 2.0.15 (alpha)

This preview installs the standalone dbt CLI and its matching MaxCompute ADBC driver.
Use a **new virtual environment**. The CLI owns the `dbt` command and cannot share
an environment with dbt Core 1.x, dbt-oss, or another provider of that command.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install dbt-maxcompute==2.0.0a1
dbt --version
```

On Windows, activate with `.venv\Scripts\Activate.ps1` in PowerShell.
Python 3.10 or newer is required. No Rust or Go compiler is needed.
The package version is 2.0.0a1. The bundled CLI reports dbt-oss 2.0.15.
Wheels support Linux (glibc 2.28+ on x86_64 and ARM64), macOS 13+ (Intel and Apple Silicon), and Windows x64.

Use `type: maxcompute` and configure the endpoint, project and optional schema.
Supply credentials through your environment. Start with an isolated test project.
See the [DLF/Paimon example and preview limitations](https://github.com/aliyun/dbt-maxcompute/tree/master/core2).
The wheel already provides the CLI and driver. Skip the source build instructions.

This release targets CLI workflows and omits the embedded web UI. It does not provide the Python adapter API or
dbtRunner from dbt 1.x. For the stable Python adapter use `dbt-maxcompute<2` in
a separate environment. Static analysis for MaxCompute is disabled in this preview.
