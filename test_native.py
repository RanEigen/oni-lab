"""Run after compiling with ONI_SAVE set to the absolute executable path."""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib


def words(*values):
    return struct.pack("<" + "I" * len(values), *values)


def fixture(change=False, compressed=True):
    cells = bytearray(4 * 36)
    if change:
        cells[16 + 4] = 1
    blob = b"SIMSAVE\0" + words(15, 2, 2, 0, 0) + bytes(1) + cells
    body = words(5) + b"world" + words(len(blob)) + blob + b"KSAV" + words(7, 33)
    return words(1, 2, 1, int(compressed)) + b"{}" + words(0) + (zlib.compress(body) if compressed else body)


@unittest.skipUnless(os.environ.get("ONI_SAVE"), "build oni-save and set ONI_SAVE")
class NativeTests(unittest.TestCase):
    def test_valid_and_corrupt(self):
        with tempfile.TemporaryDirectory() as temp:
            a, b = (Path(temp) / n for n in ("a.sav", "b.sav"))
            a.write_bytes(fixture())
            for data, code in [(fixture(compressed=False), 0), (fixture(True), 1), (fixture()[:-4], 2)]:
                b.write_bytes(data)
                proc = subprocess.run([os.environ["ONI_SAVE"], "diff", a, b], capture_output=True)
                self.assertEqual(proc.returncode, code, proc.stderr)
                if code == 1:
                    d = json.loads(proc.stdout)
                    self.assertEqual((d["padded_x"], d["padded_y"], d["field"]), (1, 0, "temperature"))

    def test_query_thresholds(self):
        with tempfile.TemporaryDirectory() as temp:
            a, b = (Path(temp) / n for n in ("a.sav", "b.sav"))
            for p, values in [(a, [300]*4), (b, [299.5, 300, 302, float("nan")])]:
                raw = bytearray(fixture(compressed=False))
                start = raw.index(b"SIMSAVE") + 29
                for i, value in enumerate(values):
                    struct.pack_into("<f", raw, start+16*i+4, value)
                p.write_bytes(raw)
            def run(*args):
                return subprocess.run([os.environ["ONI_SAVE"], "query", a, b, "--field",
                                       "temperature", *args], capture_output=True)
            data = json.loads(run("--min", ".5", "--max", ".5").stdout)
            self.assertEqual((data["matched"], data["above_max"], data["nonfinite_pairs"]), (1, 1, 1))
            self.assertEqual(data["rows"][0]["delta"], -.5)
            self.assertEqual(data["max_abs_all_finite"], 2)
            data = json.loads(run("--include-equal", "--max", "0", "--limit", "0").stdout)
            self.assertEqual((data["matched"], data["rows"]), (1, []))
            self.assertEqual(run("--min", "2", "--max", "1").returncode, 2)

    def test_extract_sim(self):
        with tempfile.TemporaryDirectory() as temp:
            save = Path(temp) / "fixture.sav"
            expected = b"SIMSAVE\0" + words(15, 2, 2, 0, 0) + bytes(145)
            for compressed in (False, True):
                save.write_bytes(fixture(compressed=compressed))
                self.assertEqual(subprocess.check_output(
                    [os.environ["ONI_SAVE"], "extract-sim", save]), expected)
            save.write_bytes(fixture()[:-4])
            result = subprocess.run([os.environ["ONI_SAVE"], "extract-sim", save],
                                    capture_output=True)
            self.assertEqual((result.returncode, result.stdout), (2, b""))

    def test_affected_grid_cells(self):
        with tempfile.TemporaryDirectory() as temp:
            a, b = (Path(temp) / name for name in ("ref", "candidate"))
            original = bytearray(b"SIMSAVE\0" + words(15, 3, 2, 0, 0) + bytes(1 + 36*6))
            struct.pack_into("<I", original, 29 + 4, 0x7fc00001)
            a.write_bytes(original)
            def compare(blob):
                b.write_bytes(blob)
                return subprocess.run([os.environ["ONI_SAVE"], "grid-diff", a, b], capture_output=True)
            equal = compare(original)
            self.assertEqual(equal.returncode, 0)
            self.assertEqual(json.loads(equal.stdout)["affected_cells"], 0)
            candidate = original.copy()
            struct.pack_into("<I", candidate, 29 + 4, 0x7fc00002)       # cell 0: NaN payload
            struct.pack_into("<i", candidate, 29 + 16*6 + 4, -1)        # same cell: disease count
            struct.pack_into("<I", candidate, 29 + 24*6 + 12*5 + 4, 0x80000000)  # cell 5: -0
            result = compare(candidate)
            self.assertEqual(result.returncode, 1)
            data = json.loads(result.stdout)
            self.assertEqual((data["cells"], data["affected_cells"]), (6, 2))
            fields = data["changed_by_field"]
            self.assertEqual(len(fields), 9)
            self.assertEqual({k:v for k,v in fields.items() if v},
                             {"temperature":1, "disease_count":1, "wall_mass":1})
            for offset, value in [(8,14), (20,1)]:
                damaged = candidate.copy()
                struct.pack_into("<I", damaged, offset, value)
                self.assertEqual(compare(damaged).returncode, 2)
            self.assertEqual(compare(candidate[:-1]).returncode, 2)

    def test_grid_perimeter_and_interior(self):
        with tempfile.TemporaryDirectory() as temp:
            a, b = (Path(temp) / name for name in ("before", "after"))
            for w, h in ((1, 1), (1, 5), (5, 2), (3, 3), (5, 4), (4, 5)):
                with self.subTest(w=w, h=h):
                    cells = w * h
                    block = bytearray(b"SIMSAVE\0" + words(15, w, h, 0, 0) + bytes(1 + 36*cells))
                    a.write_bytes(block)
                    # Two fields per cell must not double-count a changed cell.
                    for i in range(cells):
                        block[29 + 16*i] = 1
                        block[29 + 24*cells + 12*i + 8] = 1
                    b.write_bytes(block)
                    result = subprocess.run([os.environ["ONI_SAVE"], "grid-diff", a, b], capture_output=True)
                    self.assertEqual(result.returncode, 1)
                    grid = json.loads(result.stdout)
                    n = max(w - 2, 0) * max(h - 2, 0)
                    self.assertEqual(grid["interior"], dict(cells=n, affected_cells=n,
                                     first_padded_cell=dict(x=1, y=1) if n else None))
                    self.assertEqual(grid["perimeter"], dict(cells=cells-n, affected_cells=cells-n))

    def test_raw_snapshot_diff(self):
        with tempfile.TemporaryDirectory() as temp:
            a, b = (Path(temp) / name for name in ("recorded", "replayed"))
            block = bytearray(b"SIMSAVE\0" + words(15, 3, 2, 0xffffffff, 7) + bytes(1 + 36*6))
            a.write_bytes(block)

            def compare(candidate):
                b.write_bytes(candidate)
                return subprocess.run([os.environ["ONI_SAVE"], "snapshot-diff", a, b],
                                      capture_output=True)

            equal = compare(block)
            self.assertEqual((equal.returncode, json.loads(equal.stdout)), (0, {"sim_block": "equal"}))
            for offset in (20, 28, 29 + 24*6 + 12*5 + 11):
                candidate = block.copy()
                candidate[offset] ^= 128
                result = compare(candidate)
                self.assertEqual(result.returncode, 1)
                report = json.loads(result.stdout)
                self.assertEqual((report["offset"], report["expected_byte"], report["actual_byte"]),
                                 (offset, block[offset], candidate[offset]))
                grid = report["grid"]
                if offset == 20:
                    self.assertEqual(grid, {"status": "unaligned", "reason": "origin"})
                elif offset == 28:
                    self.assertEqual((grid["status"], grid["affected_cells"], grid["padded_bounds"]),
                                     ("equal", 0, None))
                else:
                    self.assertEqual(grid["padded_bounds"], dict(min_x=2, min_y=1, max_x=2, max_y=1))
                    self.assertEqual((report["padded_x"], report["padded_y"], report["field"]),
                                     (2, 1, "wall_temperature"))
            smaller = b"SIMSAVE\0" + words(15, 2, 2, 0xffffffff, 7) + bytes(1 + 36*4)
            resized = json.loads(compare(smaller).stdout)
            self.assertEqual(resized["offset"], 12)
            self.assertEqual(resized["grid"], {"status": "unaligned", "reason": "dimensions"})
            self.assertEqual(compare(block[:-1]).returncode, 2)

    def test_snapshot_sequence_cli(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            block = b"SIMSAVE\0" + words(15, 2, 1, 0, 0) + bytes(1 + 36*2)
            entries = [dict(publication=i, step=step, snapshot=f"{i}.bin")
                       for i, step in enumerate((0, 1, 1, 3), 1)]
            indexes = []
            for name in ("record", "replay"):
                folder = root / name
                folder.mkdir()
                for entry in entries:
                    (folder / entry["snapshot"]).write_bytes(block)
                index = folder / "index.json"
                index.write_text(json.dumps(entries))
                indexes.append(index)
            def run(code):
                command = [sys.executable, str(Path(__file__).with_name("oni_lab.py")),
                           "diff-snapshots", *indexes, "--save-tool", os.environ["ONI_SAVE"]]
                result = subprocess.run(command, capture_output=True)
                self.assertEqual(result.returncode, code, result.stderr)
                return json.loads(result.stderr if code == 2 else result.stdout)

            self.assertEqual(run(0), {"status": "equal", "publications": 4})
            candidate = indexes[1].parent / "3.bin"
            candidate.write_bytes(block[:-1] + b"\x80")
            result = run(1)
            self.assertEqual((result["publication"], result["step"], result["snapshot"]["field"]),
                             (3, 1, "wall_temperature"))
            candidate.write_bytes(block[:-1])
            self.assertIn("publication 3", run(2)["detail"])
            candidate.write_bytes(block)
            indexes[1].write_text(json.dumps(entries[:2]))
            self.assertEqual(run(1)["reason"], "missing_publication")
            indexes.reverse()
            self.assertEqual(run(1)["reason"], "extra_publication")
            indexes.reverse()
            entries[2]["step"] = 2
            indexes[1].write_text(json.dumps(entries))
            self.assertEqual(run(1)["actual_step"], 2)
            entries[2]["publication"] = 2
            indexes[1].write_text(json.dumps(entries))
            self.assertIn("expected publication 3", run(2)["detail"])
