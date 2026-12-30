# Packaging the Core 2 preview

Use the **Core 2 native payloads** workflow with the pinned source trees in
`core2/build.sh`. The workflow has read-only permissions. It builds an optimized
Rust CLI without the web UI and a Go shared driver on each selected target.
The native artifacts are build inputs. Never publish the raw inputs to PyPI.

For each target, download the matching artifact into its own directory and check
the build commit, source verification step and dependency versions. Prepare a
reviewed UTF-8 notices file for the binaries. Include the SDK and ADBC LICENSE
and NOTICE files, Rust runtime licenses, and copyright, license and notice
texts for the transitive Go and Cargo dependencies on all selected targets.
Use the resolved module and Cargo lock versions, including platform dependencies.
Review the final files for local paths and credentials.

From the repository root, with Python 3.10+ and Twine available, run for example

```sh
python core2/wheel/pack.py manylinux_2_28_x86_64 payload THIRD-PARTY-NOTICES dist
python -m twine check --strict dist/*.whl
python -m venv check
check/bin/python -m pip install --no-index --find-links dist dbt-maxcompute==2.0.0a1
check/bin/python -m pip check
check/bin/python core2/wheel/smoke.py
core2/check.sh check
```

Use `check\Scripts\python.exe` on Windows. The smoke test runs the installed CLI
against a loopback fixture. It checks project parsing and reads columns using
the bundled driver with dummy credentials. The POSIX check compiles the example
and verifies its source, model, partition predicate and test dependencies.

Build and test every wheel before publishing the reviewed files together.
Use a clean output directory. Never use the root Python build, the 1.x tag
workflow or a source distribution for this preview. Check the published SHA-256
values and repeat the install tests from PyPI in new environments.
