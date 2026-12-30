"""Run under a fresh venv containing only the installed wheel and pip."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
from urllib.parse import urlsplit

RESPONSES = {
    "/api/projects/wheel_test": b"<Project><Name>wheel_test</Name></Project>",
    "/api/projects/wheel_test/schemas": b"<Schemas><Schema><Name>analytics</Name></Schema></Schemas>",
    "/api/projects/wheel_test/tables": (
        b"<Tables><Table><Name>orders</Name><Type>MANAGED_TABLE</Type></Table></Tables>"
    ),
    "/api/projects/wheel_test/tables/orders": (
        b"<Table><Name>orders</Name><Type>MANAGED_TABLE</Type><Schema>"
        b'{"columns":[{"name":"id","type":"bigint","isNullable":false}]}'
        b"</Schema></Table>"
    ),
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/projects/wheel_test/tunnel":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(self.headers["Host"].encode())
            return
        if path not in RESPONSES:
            self.send_error(404)
            return
        self.server.seen.add(path)
        self.send_response(200)
        self.send_header("Content-Length", str(len(RESPONSES[path])))
        self.end_headers()
        self.wfile.write(RESPONSES[path])


def smoke(root, server):
    dbt = Path(sys.executable).parent / ("dbt.exe" if os.name == "nt" else "dbt")
    env = {
        k: os.environ[k]
        for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "COMSPEC", "PATHEXT")
        if k in os.environ
    }
    env.update(
        HOME=str(root),
        USERPROFILE=str(root),
        ALIBABA_CLOUD_ACCESS_KEY_ID="local-test-id",
        ALIBABA_CLOUD_ACCESS_KEY_SECRET="local-test-secret",
    )
    (root / "dbt_project.yml").write_text(
        'name: wheel_test\nversion: "1.0.0"\nconfig-version: 2\nprofile: local\n'
    )
    (root / "profiles.yml").write_text(
        "local:\n  target: test\n  outputs:\n    test:\n      type: maxcompute\n"
        f"      endpoint: http://127.0.0.1:{server.server_port}/api\n"
        "      project: wheel_test\n      schema: analytics\n      threads: 1\n"
    )
    (root / "macros").mkdir()
    (root / "macros/probe.sql").write_text(
        """{% macro probe() %}
        {% set tbl = api.Relation.create(database='wheel_test', schema='analytics', identifier='orders') %}
        {% set names = adapter.get_columns_in_relation(tbl) | map(attribute='name') | list %}
        {% if names != ['id'] %}
          {{ exceptions.raise_compiler_error('Unexpected ADBC columns') }}
        {% endif %}
        {{ log('MaxCompute columns verified', info=true) }}
        {% endmacro %}"""
    )

    def run(*args):
        result = subprocess.run(
            [str(dbt), *args], cwd=root, env=env, capture_output=True, text=True, timeout=90
        )
        output = result.stdout + result.stderr
        if result.returncode:
            raise RuntimeError(output[-1800:])
        return output

    if version("dbt-maxcompute") != "2.0.0a1" or "2.0.15" not in run("--version"):
        raise RuntimeError("Wrong package or CLI version")
    run("parse", "--profiles-dir", ".")
    run("run-operation", "probe", "--profiles-dir", ".")
    if "/api/projects/wheel_test/tables/orders" not in server.seen:
        raise RuntimeError("The packaged driver did not fetch the table")
    print("PASS dbt-maxcompute 2.0.0a1, CLI 2.0.15, parse, driver and BIGINT metadata")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="dbt wheel ") as tmp:
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.seen = set()
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                smoke(Path(tmp), server)
            finally:
                server.shutdown()
