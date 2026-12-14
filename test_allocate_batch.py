import os
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path


class AllocateBatchTests(unittest.TestCase):
    def test_reference_batches(self):
        root = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "allocate-batch"
            subprocess.run([os.environ.get("CXX", "c++"), "-std=c++23", "-I", root,
                            root / "tests/allocate_batch.cpp", "-lz", "-o", exe], check=True)
            raw = subprocess.check_output([exe, "record"])
            calls = subprocess.check_output([exe, "replay"], input=raw).splitlines()
            self.assertEqual(calls, [
                b"1092408308 10 2 2 0 0 0 2 0 0 0 0 0 3 0 0 0 3 0 0 0 0 0",
                b"1092408308 10 1 4 0 0 0 2 0 0 0 1 2",
            ])
            # Well-formed transport frames with invalid profile metadata.
            for msg_id, size in [(1, 10), (1092408308, 0), (1092408308, 11)]:
                body = struct.pack("<III", msg_id, 0, size) + bytes(size)
                frame = b"ONIMSG01" + body + struct.pack("<I", zlib.crc32(body))
                p = subprocess.run([exe, "replay"], input=frame, capture_output=True)
                self.assertEqual((p.returncode, p.stdout), (2, b""))
                self.assertIn(b"invalid AllocateCells batch frame", p.stderr)
