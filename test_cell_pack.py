import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from cell_pack import compare
from init_pack import cell_input_hash, create
from test_native import fixture


@unittest.skipUnless(os.getenv("ONI_SAVE"), "requires the replay executable")
class FixedCellPackTests(unittest.TestCase):
    def test_grid_events_v1(self):
        pack = Path(__file__).parent / "examples" / "grid-events-v1.zip"
        self.assertEqual(hashlib.sha256(pack.read_bytes()).hexdigest(),
                         "bbdb5e4cfeb95265cb835b58216323c439f8b7d30628bf8d002923d037b91b2d")
        result = compare(pack, os.environ["ONI_SAVE"])
        self.assertEqual((result["source"], result["status"], result["publications"]),
                         ("synthetic", "equal", 4))


@unittest.skipUnless(os.getenv("ONI_TRACE") and os.getenv("ONI_SAVE"), "requires both executables")
class CellPackTests(unittest.TestCase):
    def test_portable_comparison(self):
        script = Path(__file__).with_name("cell_pack.py")
        tool = os.environ["ONI_SAVE"]
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as destination:
            def run(*args):
                return subprocess.run([sys.executable, script, *args], capture_output=True, text=True)
            root = Path(source)
            save, trace, init, cells, msg, ref = [root / n for n in ("save","trace","init","cells","msg","ref")]
            save.write_bytes(fixture())
            context = "0"*64 + hashlib.sha256(save.read_bytes()).hexdigest()
            trace.write_bytes(subprocess.check_output([os.environ["ONI_TRACE"], "context-demo", context]))
            manifest = create(init, trace, save, os.environ["ONI_TRACE"], tool)
            msg.write_bytes(subprocess.check_output([tool, "record-temperature", "1", "0", "40000000"]))
            cells.write_bytes(subprocess.check_output([tool, "record-cell-session", "publish", "input", msg,
                                                       "publish", "advance", "publish"]))
            fields = dict.fromkeys(("element_hash", "disease_hash", "wall_element", "disease_count"), "int")
            fields.update(dict.fromkeys(("temperature","mass","radiation","wall_mass","wall_temperature"), "f32bits"))
            header = dict(format="oni-grid-v2", source="synthetic", backend="independent", build="SIMSAVE-v15",
                          case="local-temperature-replay", input_sha256=cell_input_hash(manifest, cells),
                          fields=fields, worlds={"padded":[2,2]}, events={})
            rows = [header]
            for publication, step in enumerate((0,0,1), 1):
                grid = {key: [0 if kind == "int" else "00000000"]*4 for key, kind in fields.items()}
                if step:
                    grid["temperature"][1] = "40000000"
                rows.append(dict(publication=publication, step=step, worlds={"padded": grid}, events=[]))
            packages = []
            for name, bits in (("good.zip","40000000"), ("different.zip","40000001")):
                grid["temperature"][1] = bits
                ref.write_text("".join(json.dumps(row)+"\n" for row in rows))
                pack = root / name
                result = run("create", pack, "--init", init, "--session", cells, "--reference", ref)
                self.assertEqual(result.returncode, 0, result.stderr)
                packages.append(pack.rename(Path(destination) / name))
            grid["temperature"][1] = "40000000"
            extra_reference = [*rows, dict(rows[-1], publication=4), dict(rows[-1], publication=5, step=7)]
            for name, records, expected in [
                ("missing.zip", extra_reference, ("missing_publication", 4, 1, 5, 3)),
                ("extra.zip", rows[:2], ("extra_publication", 2, 0, 1, 3)),
            ]:
                ref.write_text("".join(json.dumps(row)+"\n" for row in records))
                pack = Path(destination) / name
                result = run("create", pack, "--init", init, "--session", cells, "--reference", ref)
                self.assertEqual(result.returncode, 0, result.stderr)
                result = run("compare", pack, "--save-tool", tool)
                self.assertEqual(result.returncode, 1, result.stderr)
                data = json.loads(result.stdout)
                self.assertEqual(tuple(data[k] for k in ("reason", "publication", "step",
                                                         "expected_publications", "actual_publications")),
                                 expected)
            # Two advances contribute events to one publication; a repeated publish drains none.
            first = root / "first.msg"
            first.write_bytes(subprocess.check_output([tool, "record-temperature", "1", "0", "3f800000"]))
            cells.write_bytes(subprocess.check_output([tool, "record-cell-session", "--events", "publish",
                                                       "input", first, "publish", "advance", "input", msg,
                                                       "input", msg, "advance", "publish", "publish"]))
            header.update(input_sha256=cell_input_hash(manifest, cells),
                          events={"temperature_write": {"x": "int", "y": "int", "temperature": "f32bits"}})
            events = [dict(type="temperature_write", payload=dict(x=1, y=0, temperature=bits))
                      for bits in ("3f800000", "40000000", "40000000")]
            rows[-1].update(step=2, events=events)
            rows.append(dict(rows[-1], publication=4, events=[]))
            for variant in ("equal", "event", "grid"):
                with self.subTest(variant=variant):
                    rows[3]["events"] = list(reversed(events)) if variant == "event" else events
                    grid["temperature"][1] = "40000001" if variant == "grid" else "40000000"
                    ref.write_text("".join(json.dumps(row)+"\n" for row in rows))
                    pack = Path(destination) / ("events-" + variant + ".zip")
                    built = run("create", pack, "--init", init, "--session", cells, "--reference", ref)
                    self.assertEqual(built.returncode, 0, built.stderr)
                    result = run("compare", pack, "--save-tool", tool)
                    self.assertEqual(result.returncode, int(variant != "equal"), result.stderr)
                    data = json.loads(result.stdout)
                    if variant == "equal":
                        self.assertEqual(data["publications"], 4)
                    else:
                        self.assertEqual((data["publication"], data["step"]), (3, 2))
                        if variant == "event":
                            self.assertEqual(data["event_index"], 0)
                            self.assertEqual(data["actual"], events[0])
                        else:
                            self.assertEqual((data["field"], data["x"], data["y"]), ("temperature", 1, 0))
            for path in root.iterdir():
                path.unlink()
            good, different = packages
            result = run("compare", good, "--save-tool", tool)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["publications"], 3)
            result = run("compare", different, "--save-tool", tool)
            self.assertEqual(result.returncode, 1, result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual([data[k] for k in ("publication","step","x","y","field","expected","actual")],
                             [3,1,1,0,"temperature","40000001","40000000"])
            with ZipFile(good) as archive:
                contents = {n: archive.read(n) for n in archive.namelist()}
            with ZipFile(good, "w") as archive:
                for name, raw in contents.items():
                    archive.writestr(name, raw + b" " if name == "reference.jsonl" else raw)
            result = run("compare", good, "--save-tool", tool)
            self.assertEqual(result.returncode, 2)
            self.assertIn("fingerprint", result.stderr)
