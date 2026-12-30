"""Run the private dbt executable with the matching MaxCompute driver."""

import os
from pathlib import Path
import subprocess
import sys


def main():
    base = Path(__file__).resolve().parent
    exe = base / "bin" / ("dbt-oss.exe" if os.name == "nt" else "dbt-oss")
    libs = str(base / "lib")
    search = {"darwin": "DYLD_LIBRARY_PATH", "win32": "PATH"}.get(sys.platform, "LD_LIBRARY_PATH")
    env = os.environ.copy()
    env[search] = os.pathsep.join(filter(None, (libs, env.get(search))))
    env.update(
        ADBC_REPOSITORY=libs,
        DBT_ALLOW_EXPERIMENTAL_ADAPTERS="true",
        DISABLE_AUTO_DRIVER_REBUILD="true",
        DBT_DISABLE_VERSION_CHECK="true",
        DBT_SEND_ANONYMOUS_USAGE_STATS="false",
    )
    args = [str(exe), *sys.argv[1:]]
    if os.name == "nt":
        return subprocess.call(args, env=env)
    os.execve(exe, args, env)
