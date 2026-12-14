import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import oni_lab as lab


class OfflineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "demo"
        lab.demo(self.folder)
        self.ref = self.folder / "reference.jsonl"

    def cli(self, *args):
        return subprocess.run([sys.executable, str(Path(lab.__file__)), *args], capture_output=True, text=True)

    def test_equal(self):
        self.assertEqual(lab.diff(self.ref, self.folder / "equal.jsonl")["steps"], 4)

    def test_bit(self):
        result = self.cli("diff", self.ref, self.folder / "one-bit.jsonl")
        self.assertEqual(result.returncode, 1)
        data = json.loads(result.stdout)
        self.assertEqual([data[k] for k in ("step", "x", "y", "field")], [2, 1, 1, "temperature"])

    def test_event_order(self):
        data = lab.diff(self.ref, self.folder / "event-order.jsonl")
        self.assertEqual((data["step"], data["event_index"]), (2, 0))

    def test_invalid_traces(self):
        rows = list(map(json.loads, self.ref.read_text().splitlines()))
        cases = [[], rows[:1], rows[:-1], [rows[0], rows[1], rows[3]], [dict(rows[0], build="other"), *rows[1:]], [rows[0], dict(rows[1], worlds={})]]
        for case in cases:
            with self.subTest(length=len(case)):
                dst = self.folder / "invalid.jsonl"
                dst.write_text("".join(lab.dump(x) + "\n" for x in case))
                self.assertEqual(self.cli("diff", self.ref, dst).returncode, 2)

    def test_demo_preserves_files(self):
        self.assertEqual(self.cli("demo", self.folder).returncode, 2)

    def test_manifest(self):
        result = self.cli("manifest", "--build", "fixture", "--backend", "cpu", "--runtime", "python", self.ref)
        self.assertEqual(json.loads(result.stdout)["files"][0]["sha256"], lab.digest(self.ref))

    def test_benchmark(self):
        proc = self.cli("bench", "--runs", "2", "--", sys.executable, "-c", "pass")
        self.assertEqual(len(json.loads(proc.stdout)["samples"]), 2)
        self.assertEqual(self.cli("bench", "--", sys.executable, "-c", "exit(1)").returncode, 2)

    def test_publication_boundaries(self):
        rows = [json.loads(line) for line in self.ref.read_text().splitlines()]
        rows[0]["format"] = "oni-grid-v2"
        for publication, (frame, step) in enumerate(zip(rows[1:], [0, 3, 3, 8]), 1):
            frame.update(publication=publication, step=step)

        def write(path, records):
            path.write_text("".join(lab.dump(record) + "\n" for record in records))

        write(self.ref, rows)
        candidate = self.folder / "candidate.jsonl"
        for change, code, expected in [
            ({}, 0, {"publications": 4}),
            ({"events": []}, 1, {"step": 3, "publication": 3, "event_index": 0}),
            ({"step": 4}, 1, {"publication": 3, "expected_step": 3, "actual_step": 4}),
            ({"publication": 4}, 2, {}),
            ({"publication": 2}, 2, {}),
            ({"step": 2}, 2, {}),
        ]:
            with self.subTest(change=change):
                write(candidate, [*rows[:3], dict(rows[3], **change), rows[4]])
                result = self.cli("diff", self.ref, candidate)
                self.assertEqual(result.returncode, code, result.stderr)
                if expected:
                    data = json.loads(result.stdout)
                    self.assertEqual({k: data[k] for k in expected}, expected)
        # A valid unmatched publication followed by a malformed tail is an input error.
        write(candidate, rows[:2])
        write(self.ref, [*rows[:4], dict(rows[4], publication=9)])
        self.assertEqual(self.cli("diff", self.ref, candidate).returncode, 2)
        write(self.ref, rows)
        rows[3]["worlds"]["main"]["element"][4] = 7
        write(candidate, rows)
        result = self.cli("diff", self.ref, candidate)
        self.assertEqual(result.returncode, 1)
        data = json.loads(result.stdout)
        self.assertEqual([data[k] for k in ("publication", "step", "field", "x", "y")],
                         [3, 3, "element", 1, 1])
