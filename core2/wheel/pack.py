"""Build a platform wheel from a verified Core 2 executable and ADBC driver."""

import argparse
from base64 import urlsafe_b64encode
import hashlib
from pathlib import Path
import re
import struct
import zipfile

HERE = Path(__file__).resolve().parent
VERSION = "2.0.0a1"
PROJECT = "dbt_maxcompute"
PACKAGE = "dbt_maxcompute_cli"
INFO = f"{PROJECT}-{VERSION}.dist-info"
TARGETS = {
    "manylinux_2_28_x86_64": ("dbt-oss", "libadbc_driver_maxcompute.so", 62),
    "manylinux_2_28_aarch64": ("dbt-oss", "libadbc_driver_maxcompute.so", 183),
    "macosx_13_0_x86_64": ("dbt-oss", "libadbc_driver_maxcompute.dylib", 0x1000007),
    "macosx_13_0_arm64": ("dbt-oss", "libadbc_driver_maxcompute.dylib", 0x100000C),
    "win_amd64": ("dbt-oss.exe", "adbc_driver_maxcompute.dll", 0x8664),
}


def check_image(data, platform, cpu):
    if platform.startswith("manylinux"):
        if not data.startswith(b"\x7fELF\x02\x01") or struct.unpack_from("<H", data, 18)[0] != cpu:
            raise ValueError("ELF architecture mismatch")
        versions = re.findall(rb"\bGLIBC_(\d+)\.(\d+)\x00", data)
        if any((int(major), int(minor)) > (2, 28) for major, minor in versions):
            raise ValueError("Requires glibc newer than 2.28")
    elif platform.startswith("macosx"):
        if struct.unpack_from("<II", data) != (0xFEEDFACF, cpu):
            raise ValueError("Mach-O architecture mismatch")
        offset = 32
        minimum = None
        for _ in range(struct.unpack_from("<I", data, 16)[0]):
            command, size = struct.unpack_from("<II", data, offset)
            if command == 0x32:  # LC_BUILD_VERSION
                minimum = struct.unpack_from("<I", data, offset + 12)[0]
            elif command == 0x24:  # LC_VERSION_MIN_MACOSX
                minimum = struct.unpack_from("<I", data, offset + 8)[0]
            offset += size
        if minimum is None or minimum > (13 << 16):
            raise ValueError("Deployment target exceeds macOS 13.0")
    else:
        offset = struct.unpack_from("<I", data, 60)[0]
        if data[:2] != b"MZ" or struct.unpack_from("<4sH", data, offset) != (b"PE\0\0", cpu):
            raise ValueError("PE architecture mismatch")


def pack(platform, payload, licenses, dist):
    exe, lib, cpu = TARGETS[platform]
    tag = f"py3-none-{platform}"
    dist.mkdir(parents=True, exist_ok=True)
    archive = dist / f"{PROJECT}-{VERSION}-{tag}.whl"
    record = []
    temporary = archive.with_suffix(".whl.tmp")
    metadata = (
        "Metadata-Version: 2.4\n"
        "Name: dbt-maxcompute\n"
        f"Version: {VERSION}\n"
        "Summary: Standalone dbt Core 2.0.15 CLI with MaxCompute ADBC (preview)\n"
        "License-Expression: Apache-2.0\n"
        "License-File: LICENSE\n"
        "License-File: THIRD-PARTY-NOTICES\n"
        "Requires-Python: >=3.10\n"
        "Project-URL: Source, https://github.com/aliyun/dbt-maxcompute\n"
        "Description-Content-Type: text/markdown\n\n"
        + (HERE / "README.md").read_text(encoding="utf-8")
    )
    with zipfile.ZipFile(
        temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as wheel:

        def add(path, data, executable=False):
            if isinstance(data, str):
                data = data.encode()
            item = zipfile.ZipInfo(path)
            item.create_system = 3
            item.external_attr = (0o100755 if executable else 0o100644) << 16
            wheel.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            digest = urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            record.append(f"{path},sha256={digest},{len(data)}\n")

        for folder, filename in (("bin", exe), ("lib", lib)):
            data = (payload / filename).read_bytes()
            check_image(data, platform, cpu)
            add(f"{PACKAGE}/{folder}/{filename}", data, executable=True)
        add(f"{PACKAGE}/__init__.py", (HERE / "launcher.py").read_bytes())
        add(f"{INFO}/licenses/LICENSE", (HERE.parents[1] / "LICENSE").read_bytes())
        notices = licenses.read_bytes()
        if not notices.strip():
            raise ValueError("Missing third-party notices")
        add(f"{INFO}/licenses/THIRD-PARTY-NOTICES", notices)
        add(f"{INFO}/METADATA", metadata)
        add(
            f"{INFO}/WHEEL",
            f"Wheel-Version: 1.0\nGenerator: dbt-maxcompute\nRoot-Is-Purelib: false\nTag: {tag}\n",
        )
        add(f"{INFO}/entry_points.txt", f"[console_scripts]\ndbt = {PACKAGE}:main\n")
        add(f"{INFO}/RECORD", "".join(record) + f"{INFO}/RECORD,,\n")
    if temporary.stat().st_size >= 100_000_000:
        raise ValueError(f"Wheel exceeds the PyPI upload budget: {archive.name}")
    temporary.replace(archive)
    print(archive, archive.stat().st_size, hashlib.sha256(archive.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=TARGETS)
    parser.add_argument("payload", type=Path)
    parser.add_argument("licenses", type=Path)
    parser.add_argument("dist", type=Path)
    args = parser.parse_args()
    pack(args.platform, args.payload, args.licenses, args.dist)
