"""Test package boundaries without compiling a native executable."""

import base64
import csv
import hashlib
from pathlib import Path
import struct
import tempfile
import unittest
import zipfile

import pack


def pe(cpu):
    data = bytearray(128)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 80)
    struct.pack_into("<4sH", data, 80, b"PE\0\0", cpu)
    return data


class PlatformTest(unittest.TestCase):
    def test_bad_arch(self):
        with self.assertRaisesRegex(ValueError, "PE architecture"):
            pack.check_image(pe(0xAA64), "win_amd64", 0x8664)

    def test_linux_baseline(self):
        header = b"\x7fELF\x02\x01" + bytes(12) + struct.pack("<H", 62) + b"\x00GLIBC_"
        pack.check_image(header + b"2.28\x00", "manylinux_2_28_x86_64", 62)
        with self.assertRaisesRegex(ValueError, "glibc"):
            pack.check_image(header + b"2.29\x00", "manylinux_2_28_x86_64", 62)

    def test_mac_baseline(self):
        data = bytearray(56)
        cpu = 0x100000C
        struct.pack_into("<II", data, 0, 0xFEEDFACF, cpu)
        struct.pack_into("<I", data, 16, 1)
        struct.pack_into("<IIII", data, 32, 0x32, 24, 1, 14 << 16)
        with self.assertRaisesRegex(ValueError, "macOS"):
            pack.check_image(data, "macosx_13_0_arm64", cpu)

    def test_contents_and_record(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            exe, lib, cpu = pack.TARGETS["win_amd64"]
            for name in (exe, lib):
                (root / name).write_bytes(pe(cpu))
            (root / "profiles.yml").write_text("must not ship")
            license_file = root / "notices"
            license_file.write_text("test fixture")
            pack.pack("win_amd64", root, license_file, root)
            with zipfile.ZipFile(next(root.glob("*.whl"))) as archive:
                self.assertEqual(len(archive.namelist()), 9)
                self.assertNotIn(b"must not ship", b"".join(map(archive.read, archive.namelist())))
                record = archive.read(f"{pack.INFO}/RECORD").decode().splitlines()
                self.assertEqual(len(record), 9)
                for path, digest, size in csv.reader(record[:-1]):
                    content = archive.read(path)
                    self.assertEqual(len(content), int(size))
                    sha = hashlib.sha256(content).digest()
                    self.assertEqual(
                        digest, "sha256=" + base64.urlsafe_b64encode(sha).decode().rstrip("=")
                    )
                self.assertEqual(record[-1], f"{pack.INFO}/RECORD,,")


if __name__ == "__main__":
    unittest.main()
