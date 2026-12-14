import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(os.getenv("ONI_TRACE"), "set ONI_TRACE to built executable")
class ExperimentTests(unittest.TestCase):
    def test_portable_manifest_and_mixed_inputs(self):
        repo = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "experiment"
            lib = Path("game/OxygenNotIncluded_Data/Plugins/libSimDLL.so")
            managed = Path("game/OxygenNotIncluded_Data/Managed/Assembly-CSharp.dll")
            for path in (lib, managed):
                (root / path).parent.mkdir(parents=True)
                (root / path).write_bytes(b"synthetic fixture")
            header = b'{"baseName":"fixture","numberOfCycles":1}'
            (root / "start").write_bytes(struct.pack("<4I", 1, len(header), 1, 0) + header)
            (root / "trace").write_bytes(subprocess.check_output([os.environ["ONI_TRACE"], "event-demo"]))
            shutil.copyfile(repo / "examples/event-reference.jsonl", root / "ref")

            def run(*args):
                return subprocess.run([sys.executable, repo / "experiment.py", *args,
                                       "--game-dir", "game", "--save", "start", "--trace", "trace",
                                       "--reference", "ref"], cwd=root, capture_output=True, text=True)

            created = run("create")
            self.assertEqual(created.returncode, 0, created.stderr)
            self.assertEqual(json.loads(created.stdout)["publications"], 4)
            (root / "manifest").write_text(created.stdout)
            root = root.rename(root.with_name("relocated"))
            self.assertEqual(run("verify", "manifest").returncode, 0)
            for path, role in [(lib, "build"), (managed, "build"), ("start", "initial_save"),
                               ("ref", "reference")]:
                with self.subTest(path=path):
                    target = root / path
                    old = target.read_bytes()
                    target.write_bytes(old.rstrip() + b" \n" if role == "reference" else old + b"!")
                    checked = run("verify", "manifest")
                    self.assertEqual(checked.returncode, 1, checked.stderr)
                    self.assertEqual(json.loads(checked.stdout)["changed"], [role])
                    target.write_bytes(old)
            (root / "trace").write_bytes(subprocess.check_output([os.environ["ONI_TRACE"], "session-demo"]))
            checked = run("verify", "manifest")
            self.assertEqual(checked.returncode, 2)
            self.assertIn("reference input hash differs", checked.stderr)

            # At first manifest creation, compare against the recorder's context.
            tool = os.environ["ONI_TRACE"]
            session = subprocess.check_output([sys.executable, repo / "experiment.py", "record-demo",
                                               "--game-dir", "game", "--save", "start", "--tool", tool],
                                              cwd=root)
            (root / "trace").write_bytes(session)
            self.assertEqual(session[:8], b"ONISESS4")
            subprocess.run([sys.executable, repo / "oni_lab.py", "export-snapshot", "trace", "ref",
                            "--tool", tool], cwd=root, check=True, capture_output=True)
            self.assertEqual(run("create").returncode, 0)
            for path, role in [(lib, "build"), ("start", "initial_save")]:
                target = root / path
                old = target.read_bytes()
                target.write_bytes(old + b"!")
                result = run("create")
                self.assertEqual(result.returncode, 2)
                self.assertIn("recorded " + role + " differs", result.stderr)
                target.write_bytes(old)
            damaged = bytearray(session)
            damaged[8] = ord("0") if damaged[8] != ord("0") else ord("1")
            for data, reason in [(damaged, b"invalid trace footer"), (session[:100], b"truncated")]:
                (root / "trace").write_bytes(data)
                result = subprocess.run([tool, "replay", "trace"], cwd=root, capture_output=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn(reason, result.stderr)
