import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
import zlib


class PointerAbiTests(unittest.TestCase):
    def test_two_process_replay(self):
        root = Path(__file__).resolve().parent
        src = root / "tests/native_pointer"
        with tempfile.TemporaryDirectory() as temp:
            build = Path(temp)
            cxx = [os.environ.get("CXX", "c++"), "-std=c++23", "-O2", "-Wall", "-Wextra"]
            subprocess.run([*cxx, "-shared", "-fPIC", src / "fixture.cpp", "-o", build / "libfixture.so"],
                           check=True)
            runner = build / "roundtrip"
            subprocess.run([*cxx, "-I", root, src / "roundtrip.cpp", "-L", build, "-lfixture",
                            "-Wl,-rpath,$ORIGIN", "-lz", "-o", runner], check=True)
            capture = build / "capture.bin"
            for mode in ("record", "replay"):
                with self.subTest(mode=mode):
                    self.assertEqual(subprocess.check_output([runner, mode, capture]), b"234\n240\n347\n")

            # First frame: replace its interior offset with one-past-end, keeping CRC valid.
            raw = bytearray(capture.read_bytes())
            struct.pack_into("<I", raw, 20, 3)
            checksum_pos = 8 + 12 + 4 + 4 + 3
            struct.pack_into("<I", raw, checksum_pos, zlib.crc32(raw[8:checksum_pos]))
            capture.write_bytes(raw)
            result = subprocess.run([runner, "replay", capture], capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn(b"invalid selected offset", result.stderr)
            self.assertEqual(result.stdout, b"")

            # Record and replay the native publication results at explicit boundaries.
            for mode in ("record-session", "replay-session"):
                self.assertEqual(subprocess.check_output([runner, mode, capture]),
                                 b"10\n10\n234\n234\n347\n")
            session = capture.read_bytes()
            # A valid complete publication frame can disappear without changing final state.
            first_publish = session.index(b"ONIMSG01")
            next_frame = session.index(b"ONIMSG01", first_publish + 1)
            damaged = session[:first_publish] + session[next_frame:]
            # Change the first recorded observation, keeping its frame CRC valid.
            wrong = bytearray(session)
            struct.pack_into("<I", wrong, first_publish + 20, 11)
            struct.pack_into("<I", wrong, next_frame - 4,
                             zlib.crc32(wrong[first_publish + 8:next_frame - 4]))
            for data, detail in [(wrong, b"publication 1 step 0: expected 11, replayed 10"),
                                 (damaged, b"invalid session footer"),
                                 (session[:-1], b"truncated"), (session+b"x", b"trailing")]:
                capture.write_bytes(data)
                result = subprocess.run([runner, "replay-session", capture], capture_output=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn(detail, result.stderr)

            # Contributions are 224 and 6. The fixture weights them in consumption order.
            for mode in ("record-batch", "replay-session"):
                self.assertEqual(subprocess.check_output([runner, mode, capture]),
                                 b"10\n10\n246\n246\n359\n")
            session = capture.read_bytes()
            # Swap the first two input frames as intact records (valid individual CRCs).
            first = session.index(b"ONIMSG01", 9)
            second = session.index(b"ONIMSG01", first + 1)
            end = session.index(b"ONIMSG01", second + 1)
            capture.write_bytes(session[:first] + session[second:end] + session[first:second] + session[end:])
            result = subprocess.run([runner, "replay-session", capture], capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, b"10\n10\n")
            self.assertIn(b"publication 3 step 1: expected 246, replayed 464", result.stderr)
