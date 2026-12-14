"""Exercise the serial replay CLI against independently specified v15 cell bit patterns."""
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from zipfile import ZipFile

from oni_lab import frames


@unittest.skipUnless(os.getenv("ONI_SERIAL") or os.getenv("ONI_SAVE"), "requires a serial replay executable")
class SerialBitTests(unittest.TestCase):
    def test_signed_counts_and_float_payloads(self):
        tool = os.environ.get("ONI_SERIAL") or os.environ["ONI_SAVE"]
        with ZipFile(Path(__file__).parent / "examples/grid-events-v1.zip") as archive:
            operations = archive.read("cells.session")

        # A nonsquare grid exposes transposed indices. Every field has its own pattern.
        temperatures = [0x80000000, 0x7fc12345, 0xffc00001, 0x7f800000, 0xff800000, 1]
        counts = [-2147483648, -1, 0, 1, 731, 2147483647]
        cells = [(0xf0000000+i, bits, 0x3f800000+i, 0x3e800000+i)
                 for i, bits in enumerate(temperatures)]
        diseases = [(0x90000000+i, count) for i, count in enumerate(counts)]
        walls = [(0xa0000000+i, 0x40000000+i, 0x40400000+i) for i in range(6)]
        blob = (b"SIMSAVE\0" + struct.pack("<5IB", 15, 3, 2, 0, 0, 0)
                + b"".join(struct.pack("<4I", *row) for row in cells)
                + b"".join(struct.pack("<Ii", *row) for row in diseases)
                + b"".join(struct.pack("<3I", *row) for row in walls))
        expected = {
            "element_hash": [r[0] for r in cells],
            "temperature": [f"{r[1]:08x}" for r in cells],
            "mass": [f"{r[2]:08x}" for r in cells],
            "radiation": [f"{r[3]:08x}" for r in cells],
            "disease_hash": [r[0] for r in diseases], "disease_count": counts,
            "wall_element": [r[0] for r in walls],
            "wall_mass": [f"{r[1]:08x}" for r in walls],
            "wall_temperature": [f"{r[2]:08x}" for r in walls],
        }
        events = [dict(type="temperature_write", payload=dict(x=1, y=0, temperature=bits))
                  for bits in ("3f800000", "40000000", "40000000")]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            block, session, output = [root / n for n in ("initial.simsave", "cells.session", "frames.jsonl")]
            block.write_bytes(blob)
            session.write_bytes(operations)
            input_hash = hashlib.sha256(blob + operations).hexdigest()
            with output.open("wb") as stream:
                subprocess.run([tool, "replay-cell-session", block, input_hash, session], stdout=stream, check=True)
            header, *rows = frames(output)
            self.assertEqual(header["input_sha256"], input_hash)
            self.assertEqual(header["worlds"], {"padded": [3, 2]})
            self.assertEqual([(r["publication"], r["step"]) for r in rows], [(1,0), (2,0), (3,2), (4,2)])
            for index, row in enumerate(rows):
                grid = dict(expected)
                if index >= 2:
                    grid["temperature"] = expected["temperature"].copy()
                    grid["temperature"][1] = "40000000"
                self.assertEqual(row["worlds"]["padded"], grid)
                self.assertEqual(row["events"], events if index == 2 else [])
