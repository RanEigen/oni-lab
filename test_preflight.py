import json
import struct
import tempfile
import unittest
from pathlib import Path
from preflight import inspect


class PreflightTests(unittest.TestCase):
    def test_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(len(inspect(Path(tmp), None)["missing"]), 3)

    def test_fingerprints(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "common/OxygenNotIncluded"
            for name in ["Managed/Assembly-CSharp.dll", "Plugins/x86_64/libSimDLL.so"]:
                path = root / "OxygenNotIncluded_Data" / name
                path.parent.mkdir(parents=True)
                path.write_bytes(b"fixture")
            (Path(tmp) / "appmanifest_457140.acf").write_text('"buildid" "123"')
            save = Path(tmp) / "start.sav"
            header = json.dumps({"baseName": "test", "numberOfCycles": 1}).encode()
            save.write_bytes(struct.pack("<4I", 456, len(header), 1, 0) + header)
            report = inspect(root, save)
            self.assertEqual(report["missing"], [])
            self.assertEqual(report["steam_build_id"], "123")
            self.assertEqual(report["initial_save"]["save_writer_build"], 456)

    def test_interfaces(self):
        import subprocess
        from unittest.mock import patch
        from preflight import elf_exports, sim_import_rows

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "libSimDLL.so"
            subprocess.run(["cc", "-x", "c", "-shared", "-fPIC", "-o", path, "-"],
                           input=b"static void hidden(void) {}\nvoid FixtureStep(void) {hidden();}",
                           check=True)
            exports = elf_exports(path)
            self.assertIn("FixtureStep", exports["symbols"])
            self.assertNotIn("hidden", exports["symbols"])
            path.write_bytes(b"MZ")
            self.assertEqual(elf_exports(path), {"status": "non_elf"})
        rows = ["1: fixture (Step SimDLL)", "2: fixture (Other unrelated)"]
        with patch("preflight.command_lines", return_value=rows):
            self.assertEqual(sim_import_rows(Path("fixture.dll")), rows[:1])

    def test_imports_by_candidate_library(self):
        import subprocess
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp:
            game = Path(temp)
            data = game / "OxygenNotIncluded_Data"
            managed = data / "Managed" / "Assembly-CSharp.dll"
            managed.parent.mkdir(parents=True)
            managed.write_bytes(b"fixture")
            script = game / "versions.map"
            script.write_text("BASE { global: NativeStep; local: *; };")
            versioned = data / "Plugins/a/libSimDLL.so"
            versioned.parent.mkdir(parents=True)
            subprocess.run(["g++", "-std=c++23", "-shared", "-fPIC", "-x", "c++",
                            "-Wl,--version-script=" + str(script), "-o", versioned, "-"],
                           input=b'extern "C" void NativeStep() {}', check=True)
            other = data / "Plugins/b/libSimDLL.so"
            other.parent.mkdir()
            subprocess.run(["g++", "-std=c++23", "-shared", "-fPIC", "-x", "c++", "-o", other, "-"],
                           input=b'extern "C" void nativestep() {}', check=True)
            foreign = data / "Plugins/SimDLL.dll"
            foreign.write_bytes(b"MZ")
            rows = ["1: void Fixture::Alias() (NativeStep SimDLL)",
                    "2: void Fixture::Missing() (Missing libSimDLL.so)",
                    "3: SimDLL row with unknown layout"]
            with patch("preflight.sim_import_rows", return_value=rows):
                report = inspect(game, None, interfaces=True)
            a, b, skip = (str(path.relative_to(game)) for path in (versioned, other, foreign))
            found, missing, malformed = report["sim_import_matches"]
            self.assertEqual(found["entry"], "NativeStep")
            self.assertEqual(found["by_library"], {a: "exported", b: "absent", skip: "uninspected"})
            self.assertEqual(missing["by_library"], {a: "absent", b: "absent", skip: "uninspected"})
            self.assertEqual(malformed, {"row": rows[2], "status": "unparsed"})
            self.assertEqual(report["sim_pinvoke_rows"], rows)
            self.assertNotIn("sim_import_matches", inspect(game, None))

    def test_reference_callback_scope_and_unknown(self):
        from unittest.mock import patch
        from preflight import callback_return_check
        imports = ["1: void class Fixture::Init(class Fixture/Callback) 256 (SIM_Initialize SimDLL)"]
        types = ["1: Fixture/Callback (flist=1, mlist=1, flags=0)",
                 "2: Other/Callback (flist=1, mlist=3, flags=0)"]
        for result, methods in [
            ("matches", ["2: instance default void Invoke (int32 x)"]),
            ("differs", ["2: instance default int32 Invoke (int32 x)"]),
            ("unknown", []),
        ]:
            with self.subTest(result=result), patch("preflight.command_lines", side_effect=[
                    types, methods + ["3: instance default void Invoke (int32 x)"]]):
                self.assertEqual(callback_return_check(Path("fixture.dll"), imports), result)
        self.assertEqual(callback_return_check(Path("fixture.dll"), imports * 2), "unknown")
