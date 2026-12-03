from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "prepare_ota.py"


def make_stock(payload: bytes, version: bytes = b"2.0.00") -> bytes:
    header = bytearray(b"\xff" * 128)
    header[0:32] = hashlib.md5(payload).hexdigest().upper().encode("ascii")
    header[0x24:0x34] = b"\xff" * (0x34 - 0x24)
    header[0x24 : 0x24 + len(b"Core300s")] = b"Core300s"
    header[0x34:0x44] = b"\xff" * (0x44 - 0x34)
    header[0x34 : 0x34 + len(version)] = version
    header[0x44:0x4C] = b"\xff" * (0x4C - 0x44)
    header[0x44 : 0x44 + len(b"1.0")] = b"1.0"
    header[0x4C:0x80] = b"\xff" * (0x80 - 0x4C)
    header[0x4C : 0x4C + len(b"EU")] = b"EU"
    return bytes(header) + payload


class PrepareOtaTest(unittest.TestCase):
    def test_clones_stock_header_and_replaces_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            stock_payload = b"\xe9" + b"STOCK" * 100
            app_payload = b"\xe9" + b"APP" * 200
            stock = tmp_path / "stock.rel.bin"
            app = tmp_path / "app.bin"
            output = tmp_path / "out.rel.bin"
            stock.write_bytes(make_stock(stock_payload))
            app.write_bytes(app_payload)

            subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    str(app),
                    str(output),
                    "--stock",
                    str(stock),
                    "--version",
                    "9.9.9",
                    "--name",
                    "Core300s",
                    "--region",
                    "EU",
                ],
                check=True,
                capture_output=True,
                text=True,
            )

            result = output.read_bytes()
            stock_bytes = stock.read_bytes()
            self.assertEqual(result[128:], app_payload)
            self.assertEqual(
                result[:32],
                hashlib.md5(app_payload).hexdigest().upper().encode("ascii"),
            )
            self.assertEqual(result[0x34:0x44].split(b"\xff")[0], b"9.9.9")
            # Everything outside the MD5 and version field is cloned from stock.
            self.assertEqual(result[32:0x34], stock_bytes[32:0x34])
            self.assertEqual(result[0x44:128], stock_bytes[0x44:128])

    def test_rejects_non_esp32_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            stock = tmp_path / "stock.rel.bin"
            app = tmp_path / "app.bin"
            output = tmp_path / "out.rel.bin"
            stock.write_bytes(make_stock(b"\xe9" + b"STOCK"))
            app.write_bytes(b"not an ESP32 image")

            completed = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    str(app),
                    str(output),
                    "--stock",
                    str(stock),
                    "--version",
                    "2.0.00",
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(completed.returncode, 0)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
