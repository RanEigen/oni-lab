import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from oni_lab import diff_snapshots


@unittest.skipUnless(os.environ.get("ONI_SAVE"), "set ONI_SAVE to built executable")
class SnapshotRecorderTests(unittest.TestCase):
    def test_record_retry_and_compare(self):
        source = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "capture"
            subprocess.run([os.environ.get("CXX", "c++"), "-std=c++23", "-I", source,
                            source / "tests/snapshot_sequence.cpp", "-o", exe], check=True)
            for mode in ("reference", "replay", "changed", "abandon"):
                subprocess.run([exe, root / mode, mode], check=True)
            self.assertFalse((root / "abandon/index.json").exists())
            ref = root / "reference/index.json"
            rows = json.loads(ref.read_text())
            self.assertEqual([(r["publication"], r["step"]) for r in rows], [(1, 0), (2, 1), (3, 1)])
            collision = subprocess.run([exe, ref.parent, "changed"], capture_output=True)
            self.assertNotEqual(collision.returncode, 0)
            tool = os.environ["ONI_SAVE"]
            self.assertEqual(diff_snapshots(ref, root / "replay/index.json", tool),
                             {"status": "equal", "publications": 3})
            result = diff_snapshots(ref, root / "changed/index.json", tool)
            self.assertEqual((result["publication"], result["step"], result["snapshot"]["field"]),
                             (3, 1, "temperature"))
