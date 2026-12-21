import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from oni_lab import diff_snapshots
from seal_room import capture_and_seal
from reference_smoke import (check_preflight, frame_grid_change, compare_probes, compare_solid_events, probe_counts,
                             room_input_sha256, run, session_manifest, solid_batches)


class FrameProbeTests(unittest.TestCase):
    def test_reference_exports_belong_to_selected_library(self):
        source = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            driver, library, wrapper = (root / name for name in ("driver", "direct.so", "wrapper.so"))
            cxx = os.getenv("CXX", "c++")
            subprocess.run([cxx, "-std=c++23", source / "oni_reference_init.cpp", "-lz", "-ldl",
                            "-o", driver], check=True)
            subprocess.run([cxx, "-std=c++23", "-shared", "-fPIC", "-pthread",
                            source / "tests/reference_init_backend.cpp", "-o", library], check=True)
            # The wrapper supplies only SIM_Shutdown. dlsym can find all other
            # entries in its dependency, even though they are absent here.
            subprocess.run([cxx, "-shared", "-fPIC", "-x", "c++", "-", "-x", "none",
                            "-Wl,--no-as-needed", library, "-o", wrapper],
                           input=b'extern "C" void SIM_Shutdown() {}', check=True)
            alias = root / "alias.so"
            alias.symlink_to(library)
            batch = source / "examples/allocate-4x4.onimsg"
            subprocess.run([driver, alias, batch, root / "ok"], check=True)
            rejected = root / "rejected"
            result = subprocess.run([driver, wrapper, batch, rejected], capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn(b"foreign reference export: SIM_Initialize", result.stderr)
            self.assertFalse(rejected.exists())


    def test_capture_borrowed_events(self):
        source = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "capture"
            subprocess.run([os.getenv("CXX", "c++"), "-std=c++23", source / "tests/frame_probe.cpp",
                            "-o", exe], check=True)
            subprocess.run([exe, root], check=True)
            self.assertEqual(probe_counts(root), [0, 1])
            self.assertEqual(solid_batches(root),
                             [[{"cell_idx": 7, "solid": 0}, {"cell_idx": 7, "solid": 1}], []])


class RoomVerificationTests(unittest.TestCase):
    def test_room_input_identity(self):
        fields = dict(batch_sha256="11" * 32, initial_sha256="22" * 32, frame_sha256="33" * 32)
        expected = hashlib.sha256(b"oni-room-input-v1\0" + bytes([17])*32 + bytes([34])*32 + bytes([51])*32)
        self.assertEqual(room_input_sha256(fields), expected.hexdigest())
        for key in fields:
            self.assertNotEqual(room_input_sha256(dict(fields, **{key: "44"*32})), expected.hexdigest())
        self.assertEqual(room_input_sha256(dict(fields, library_sha256="55"*32, events_sha256="66"*32,
                                                post_fetch_sha256="77"*32)), expected.hexdigest())

    def test_preflight_binds_imports_to_one_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.json"
            symbols = ["SIM_Initialize@@DEFAULT", "SIM_Shutdown", "SIM_HandleMessages",
                       "SIM_HandleMessage", "SIM_BeginSave", "SIM_EndSave"]
            fingerprint = "a" * 64
            selected = dict(sha256=fingerprint, dynamic_exports=dict(status="inspected", symbols=symbols))
            other = dict(selected, sha256="b" * 64)
            report = dict(simulation_libraries=[selected, other],
                          sim_pinvoke_rows=["1: void X::Init() 256 (SIM_Initialize SimDLL)"])
            for callback in ({}, {"reference_callback_return": "matches"}):
                path.write_text(json.dumps(dict(report, **callback)))
                check_preflight(path, fingerprint)
            for invalid in [
                dict(reference_callback_return="unknown"), dict(reference_callback_return="differs"),
                dict(sim_pinvoke_rows=[]), dict(sim_pinvoke_rows=["unparsed"]),
                dict(simulation_libraries=[other]), dict(simulation_libraries=[selected, selected]),
                *[dict(simulation_libraries=[other, dict(selected, dynamic_exports=table)]) for table in (
                    dict(status="non_elf"), dict(status="inspected", symbols=symbols[:-1]),
                    dict(status="inspected", symbols=["SIM_Initialize@PRIVATE", *symbols[1:]]))],
            ]:
                with self.subTest(invalid=invalid):
                    path.write_text(json.dumps(dict(report, **invalid)))
                    with self.assertRaises(ValueError):
                        check_preflight(path, fingerprint)
            path.write_text('{"private-key":1,"private-key":2}')
            with self.assertRaisesRegex(ValueError, "^cannot read valid preflight JSON$"):
                check_preflight(path, fingerprint)

    def test_preflight_rejects_stale_managed_metadata(self):
        from preflight import artifact
        with tempfile.TemporaryDirectory() as tmp:
            assembly = Path(tmp) / "private-assembly.dll"
            report = Path(tmp) / "report.json"
            assembly.write_bytes(b"old")
            metadata = artifact(assembly)
            for content, entry in [(b"new", metadata), (b"longer", metadata), (b"old", {}),
                                   (b"old", dict(metadata, bytes=False)), (None, metadata)]:
                with self.subTest(content=content, entry=entry):
                    if content is None:
                        assembly.unlink()
                    else:
                        assembly.write_bytes(content)
                    report.write_text(json.dumps(dict(managed_assembly=entry)))
                    with self.assertRaisesRegex(ValueError, "managed assembly") as failure:
                        check_preflight(report, "a" * 64, assembly)
                    self.assertNotIn(assembly.name, str(failure.exception))

    def test_private_driver_failures(self):
        source = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = root / "private-fixture.py"
            fixture.write_text("""
import os, signal, sys
print("private-marker", sys.argv, file=sys.stderr, flush=True)
if "--capture-room" in sys.argv:
    os.kill(os.getpid(), signal.SIGTERM)
sys.exit(17)
""")
            grid, frame = root / "initial", root / "frame"
            grid.write_bytes(struct.pack("<8sIIIiiB", b"SIMSAVE", 15, 6, 6, 0, 0, 0) + bytes(36 * 36))
            body = struct.pack("<III", 3519640899, 0, 28) + bytes(28)
            frame.write_bytes(b"ONIMSG01" + body + struct.pack("<I", zlib.crc32(body)))

            def failure(script, name, *options, driver=sys.executable):
                result = subprocess.run([sys.executable, source / script, fixture, root / name,
                                         "--driver", driver, *options], capture_output=True)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
                self.assertNotIn(str(root).encode(), result.stderr)
                self.assertNotIn(b"private-marker", result.stderr)
                return json.loads(result.stderr)["detail"]

            replay = "reference_smoke.py"
            self.assertEqual(failure(replay, "out"), "first driver exited with code 17")
            self.assertFalse((root / "out/repeat.log").exists())
            self.assertIn("first driver failed to start", failure(replay, "missing", driver=root / "absent"))
            options = ("4", "4", "--capture", source / "examples/allocate-4x4.onimsg", grid, frame)
            log = root / "capture.log"
            for extra in ((), ("--capture-log", log)):
                self.assertEqual(failure("seal_room.py", "capture", *options, *extra),
                                 "capture driver terminated by signal 15")
            self.assertFalse((root / "capture/session.json").exists())
            for path in (log, root / "out/first.log"):
                self.assertIn(b"private-marker", path.read_bytes())
                self.assertEqual(path.stat().st_mode & 0o077, 0)
            saved = log.read_bytes()
            self.assertIn("cannot create driver log", failure("seal_room.py", "capture", *options,
                                                              "--capture-log", log))
            self.assertEqual(log.read_bytes(), saved)

    def test_driver_deadlines(self):
        source = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            batch = source / "examples/allocate-4x4.onimsg"
            grid, frame = root / "initial", root / "frame"
            grid.write_bytes(struct.pack("<8sIIIiiB", b"SIMSAVE", 15, 6, 6, 0, 0, 0) + bytes(36 * 36))
            body = struct.pack("<III", 3519640899, 0, 28) + bytes(28)
            frame.write_bytes(b"ONIMSG01" + body + struct.pack("<I", zlib.crc32(body)))
            # Use Python as a stand-in driver. Its first argument is the fixture script.
            for stage in ("capture", "first", "repeat"):
                fixture = root / f"{stage}.py"
                fixture.write_text(f"""
import json, os, sys, time
from pathlib import Path
directory = Path(sys.argv[2])
directory.mkdir()
(directory / "pid").write_text(str(os.getpid()))
if directory.name == {stage!r}:
    print(directory, file=sys.stderr, flush=True)
    time.sleep(30)
else:
    (directory / "1.simsave").write_bytes(Path(__file__).with_name("initial").read_bytes())
    (directory / "index.json").write_text(json.dumps([dict(publication=1, step=0, snapshot="1.simsave")]))
""")
                output = root / ("capture" if stage == "capture" else f"out-{stage}")
                command = ([source / "seal_room.py", fixture, output, "4", "4", "--capture", batch, grid, frame]
                           if stage == "capture" else [source / "reference_smoke.py", fixture, output])
                result = subprocess.run([sys.executable, *command, "--driver", sys.executable,
                                         "--driver-timeout", "1"], capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 2, result.stderr)
                detail = json.loads(result.stderr)["detail"]
                self.assertIn(f"{stage} driver timed out", detail)
                self.assertNotIn(str(root), detail)
                directory = output if stage == "capture" else output / stage
                with self.assertRaises(ProcessLookupError):
                    os.kill(int((directory / "pid").read_text()), 0)
                self.assertFalse((output / "session.json").exists())
                if stage == "first":
                    self.assertFalse((output / "repeat.log").exists())

            for timeout in (0, -1, float("nan"), float("inf")):
                with self.assertRaisesRegex(ValueError, "finite and positive"):
                    run(fixture, root / "invalid", "unused", "unused", driver_timeout=timeout)
            self.assertFalse((root / "invalid").exists())

    def test_replay_input_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library, batch, initial, frame = [root / name for name in ("lib", "batch", "grid", "frame")]
            for path in (library, batch, initial, frame):
                path.write_bytes(b"original")
            block = struct.pack("<8sIIIiiB", b"SIMSAVE", 15, 4, 4, 0, 0, 0) + bytes(16 * 36)
            for key, index in (("library_sha256", 1), ("batch_sha256", 2),
                               ("initial_sha256", 5), ("frame_sha256", 8)):
                for phase in ("first", "repeat"):
                    with self.subTest(key=key, phase=phase):
                        library.write_bytes(b"original")
                        output = root / f"{key}-{phase}"

                        def driver(args, **kwargs):
                            directory = args[3]
                            directory.mkdir()
                            (directory / "1.simsave").write_bytes(block)
                            (directory / "index.json").write_text(json.dumps([
                                dict(publication=1, step=0, snapshot="1.simsave")]))
                            (directory / "frame-probe.json").write_text(json.dumps(
                                dict(submitted_frames=1, num_frames_processed=[0, 1])))
                            if directory.name == phase:
                                args[index].write_bytes(b"changed")
                            return subprocess.CompletedProcess(args, 0)

                        with patch("reference_smoke.subprocess.run", side_effect=driver), \
                             patch("reference_smoke.diff_snapshots", return_value={"status": "equal"}):
                            result = run(library, output, "driver", "save", (initial, frame),
                                         allocation=(batch, 2, 2))
                        self.assertEqual(result["status"], "different")
                        self.assertEqual(result["boundary"], "after")
                        self.assertEqual((result["run"], result["check"]), (phase, key))
                        self.assertEqual(result["expected"], hashlib.sha256(b"original").hexdigest())
                        self.assertEqual(result["actual"], hashlib.sha256(b"changed").hexdigest())
                        self.assertEqual((output / "repeat.log").exists(), phase == "repeat")


    def test_short_replay_grid_is_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "fixture"
            library.write_bytes(b"synthetic")

            def truncated(args, **kwargs):
                directory = args[3]
                directory.mkdir()
                (directory / "1.simsave").write_bytes(
                    struct.pack("<8sIIIiiB", b"SIMSAVE", 15, 6, 6, 0, 0, 0) + bytes(36 * 36 - 1))
                (directory / "index.json").write_text(json.dumps([
                    dict(publication=1, step=0, snapshot="1.simsave")]))

            with patch("reference_smoke.subprocess.run", side_effect=truncated) as driver:
                with self.assertRaisesRegex(ValueError, "invalid replay grid"):
                    run(library, root / "out", "driver", "save")
            driver.assert_called_once()

    def test_library_changed_before_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "library"
            library.write_bytes(b"original")

            def stage(source, destination):
                destination.write_bytes(b"batch")
                library.write_bytes(b"replacement")

            with patch("reference_smoke.shutil.copyfile", side_effect=stage), \
                 patch("reference_smoke.subprocess.run") as driver:
                result = run(library, root / "out", "driver", "save")
            driver.assert_not_called()
            self.assertEqual((result["status"], result["run"], result["boundary"], result["check"]),
                             ("different", "first", "before", "library_sha256"))

    def test_capture_rejects_bad_inputs_before_driver(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "fixture"
            library.write_bytes(b"synthetic")
            paths = (root / "allocation", root / "initial", root / "frame")

            def message(kind, payload):
                body = struct.pack("<III", kind, 0, len(payload)) + payload
                return b"ONIMSG01" + body + struct.pack("<I", zlib.crc32(body))

            batch = message(1092408308, struct.pack("<iiBB", 3, 2, 1, 0))
            grid = struct.pack("<8sIIIiiB", b"SIMSAVE", 15, 5, 4, -2, 3, 0) + bytes(20 * 36)
            frame = message(3519640899, bytes(28))
            for name, width, height, data in [
                ("swapped", 2, 3, (batch, grid, frame)),
                ("batch-crc", 3, 2, (batch[:-1] + bytes([batch[-1] ^ 1]), grid, frame)),
                ("short-grid", 3, 2, (batch, grid[:-1], frame)),
                ("frame-crc", 3, 2, (batch, grid, frame[:-1] + bytes([frame[-1] ^ 1]))),
                ("partial-region", 3, 2, (batch, grid, message(3519640899, bytes(27)))),
            ]:
                with self.subTest(name=name):
                    for path, raw in zip(paths, data):
                        path.write_bytes(raw)
                    with patch("seal_room.subprocess.run", side_effect=AssertionError("driver started")) as driver:
                        with self.assertRaises(ValueError):
                            capture_and_seal(library, root / name, width, height, paths, "unused")
                    driver.assert_not_called()
                    self.assertFalse((root / name).exists())

    def test_final_allocation_matches_room(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = root / "fixture"
            lib.write_bytes(b"synthetic")
            initial = root / "initial.simsave"
            initial.write_bytes(struct.pack("<8sIIIiiB", b"SIMSAVE", 15, 5, 4, 0, 0, 0) + bytes(20 * 36))
            snapshot = root / "1.simsave"
            snapshot.write_bytes(initial.read_bytes())
            index = root / "index.json"
            index.write_text(json.dumps([dict(publication=1, step=0, snapshot=snapshot.name)]))
            counts, events = root / "frame-probe.json", root / "solid-events.json"
            counts.write_text(json.dumps(dict(submitted_frames=1, num_frames_processed=[0, 1])))
            events.write_text("[[],[]]")

            def write(path, kind, payload):
                body = struct.pack("<III", kind, 0, len(payload)) + payload
                path.write_bytes(b"ONIMSG01" + body + struct.pack("<I", zlib.crc32(body)))

            frame, batch = root / "frame.onimsg", root / "allocation.onimsg"
            write(frame, 3519640899, bytes(28))
            manifest = root / "session.json"

            def verify(name, payload):
                write(batch, 1092408308, payload)
                manifest.write_text(json.dumps(session_manifest(lib, batch, initial, frame, snapshot,
                                                                counts, events)))
                return run(lib, root / name, "unused", "unused", probe_inputs=(initial, frame),
                           solid_events=True, allocation=(batch, 3, 2), recorded_index=index,
                           recorded_probe=root, recorded_session=manifest, verify_only=True)

            valid = struct.pack("<iiBB", 3, 2, 1, 0)
            swapped = struct.pack("<iiBB", 2, 3, 0, 1)
            with self.assertRaisesRegex(ValueError, "final AllocateCells"):
                verify("swapped", valid + swapped)
            with self.assertRaisesRegex(ValueError, "final AllocateCells"):
                verify("high-byte", struct.pack("<iiBB", 259, 2, 0, 0))
            # Last record straddles the 64 KiB read boundary.
            result = verify("valid", swapped * 6553 + valid)
            self.assertEqual(result["recording"]["allocation_records"], 6554)


@unittest.skipUnless(os.getenv("ONI_SAVE"), "requires built oni-save")
class ReferenceInitTests(unittest.TestCase):
    def test_frame_grid_change_ignores_options_but_checks_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            before, after = Path(tmp) / "a", Path(tmp) / "b"
            block = bytearray(struct.pack("<8sIIIiiB", b"SIMSAVE", 15, 4, 4, -2, 3, 0) + bytes(16 * 36))
            before.write_bytes(block)
            block[28] = 1
            after.write_bytes(block)
            change = frame_grid_change(before, after, os.environ["ONI_SAVE"])
            self.assertEqual((change["status"], change["affected_cells"], change["padded_bounds"]),
                             ("equal", 0, None))
            block[20] ^= 1
            after.write_bytes(block)
            self.assertEqual(frame_grid_change(before, after, os.environ["ONI_SAVE"]),
                             dict(status="unaligned", reason="origin"))

    def test_divergent_replays_keep_independent_observations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "fixture"
            library.write_bytes(b"synthetic")
            recorded = root / "recorded"

            def publish(directory, changed, events):
                directory.mkdir()
                block = struct.pack("<8sIIIiiB", b"SIMSAVE", 15, 4, 4, 0, 0, 0) + bytes(16 * 36)
                for number in (1, 2):
                    data = bytearray(block)
                    if number == 2 and changed:
                        data[33] = 1
                    (directory / f"{number}.simsave").write_bytes(data)
                index = [dict(publication=n, step=n-1, snapshot=f"{n}.simsave") for n in (1, 2)]
                (directory / "index.json").write_text(json.dumps(index))
                counts = dict(submitted_frames=1, num_frames_processed=[0, 2 if events else 1])
                (directory / "frame-probe.json").write_text(json.dumps(counts))
                (directory / "solid-events.json").write_text(json.dumps(
                    [[dict(cell_idx=5, solid=int(events))], []]))

            publish(recorded, False, False)
            def message(name, kind, payload):
                body = struct.pack("<III", kind, 0, len(payload)) + payload
                path = root / name
                path.write_bytes(b"ONIMSG01" + body + struct.pack("<I", zlib.crc32(body)))
                return path

            batch = message("batch", 1092408308, struct.pack("<iiBB", 2, 2, 0, 0))
            frame = message("frame", 3519640899, bytes(28))
            initial = recorded / "1.simsave"
            manifest = session_manifest(library, batch, initial, frame, initial,
                                        recorded / "frame-probe.json", recorded / "solid-events.json",
                                        post_fetch=recorded / "2.simsave")
            (recorded / "session.json").write_text(json.dumps(manifest))
            real_run = subprocess.run
            for divergent, events in (("first", True), ("repeat", True), ("first", False)):
                with self.subTest(divergent=divergent, events=events):
                    output = root / f"{divergent}-{events}"

                    def driver(args, **kwargs):
                        if args[0] != "synthetic-driver":
                            return real_run(args, **kwargs)
                        changed = args[3].name == divergent
                        publish(args[3], changed, changed and events)
                        return subprocess.CompletedProcess(args, 0)

                    with patch("reference_smoke.subprocess.run", side_effect=driver):
                        result = run(library, output, "synthetic-driver", os.environ["ONI_SAVE"],
                                     probe_inputs=(initial, frame), solid_events=True,
                                     allocation=(batch, 2, 2), recorded_index=recorded / "index.json",
                                     recorded_probe=recorded, recorded_session=recorded / "session.json",
                                     post_fetch=True)
                    self.assertEqual(result["status"], "different")
                    self.assertEqual(result["comparison"]["publication"], 2)
                    for name in ("first", "repeat"):
                        grid = result[f"recorded_vs_{name}"]
                        self.assertEqual(grid["status"], "different" if name == divergent else "equal")
                        probes = result[f"recorded_probe_vs_{name}"]
                        status = "different" if name == divergent and events else "equal"
                        for key in ("frame_probe", "solid_events"):
                            self.assertEqual(probes[key]["status"], status)
                            self.assertEqual(result[key]["status"], "different" if events else "equal")
                    if events:
                        self.assertEqual(result["frame_probe"]["fetch"], 2)
                        self.assertEqual(result["solid_events"]["fetch"], 1)

            # The same pre-Start drift in all three runs is invisible to pairwise comparisons.
            seed = root / "seed.simsave"
            data = bytearray(initial.read_bytes())
            data[29 + 16 * 5 + 4] ^= 1
            seed.write_bytes(data)
            seed_session = root / "seed.json"
            seed_session.write_text(json.dumps(dict(manifest, initial_sha256=hashlib.sha256(data).hexdigest())))

            def same_driver(args, **kwargs):
                if args[0] != "synthetic-driver":
                    return real_run(args, **kwargs)
                publish(args[3], False, False)
                return subprocess.CompletedProcess(args, 0)

            for strict in (False, True):
                with patch("reference_smoke.subprocess.run", side_effect=same_driver):
                    result = run(library, root / f"seed-{strict}", "synthetic-driver", os.environ["ONI_SAVE"],
                                 probe_inputs=(seed, frame), solid_events=True,
                                 allocation=(batch, 2, 2), recorded_index=recorded / "index.json",
                                 recorded_probe=recorded, recorded_session=seed_session,
                                 post_fetch=True, require_load_match=strict, require_interior_change=strict)
                for pair in ("recorded_vs_first", "recorded_vs_repeat", "comparison"):
                    self.assertEqual(result[pair]["status"], "equal")
                if strict:
                    self.assertEqual((result["status"], result["check"]), ("different", "load_grid_changes"))
                    for side in ("recorded", "first", "repeat"):
                        change = result["load_grid_changes"][side]
                        self.assertEqual(change["affected_cells"], 1)
                        self.assertEqual(change["interior"]["affected_cells"], 1)
                else:
                    self.assertEqual(result["status"], "equal")
                    self.assertNotIn("load_grid_changes", result)

            # Byte-identical outputs still need independent files for both runs.
            for mode in ("parent", "duplicate", "directory", "index", "snapshot", "probe", "events", "replace"):
                with self.subTest(alias=mode):
                    output = root / ("alias-" + mode)

                    def alias_driver(args, **kwargs):
                        if args[0] != "synthetic-driver":
                            return real_run(args, **kwargs)
                        directory = args[3]
                        first = output / "first"
                        if directory == first:
                            publish(first, False, False)
                        elif mode == "directory":
                            directory.symlink_to(first, target_is_directory=True)
                        else:
                            publish(directory, False, False)
                            if mode in ("parent", "duplicate"):
                                index = directory / "index.json"
                                rows = json.loads(index.read_text())
                                rows[1]["snapshot"] = "../first/2.simsave" if mode == "parent" else "1.simsave"
                                index.write_text(json.dumps(rows))
                            else:
                                name = {"index": "index.json", "snapshot": "2.simsave", "probe": "frame-probe.json",
                                        "events": "solid-events.json", "replace": "1.simsave"}[mode]
                                target, source = directory / name, first / name
                                if mode == "replace":
                                    target, source = source, target
                                target.unlink()
                                if mode in ("snapshot", "events"):
                                    os.link(source, target)
                                else:
                                    target.symlink_to(source)
                        return subprocess.CompletedProcess(args, 0)

                    with patch("reference_smoke.subprocess.run", side_effect=alias_driver):
                        with self.assertRaisesRegex(ValueError, "replay"):
                            run(library, output, "synthetic-driver", os.environ["ONI_SAVE"],
                                probe_inputs=(initial, frame), solid_events=True,
                                allocation=(batch, 2, 2), recorded_index=recorded / "index.json",
                                recorded_probe=recorded, recorded_session=recorded / "session.json",
                                post_fetch=True)

            # Valid 5x4 snapshots in a 4x4 experiment must not hide probe differences.
            for resized in (("first",), ("repeat",), ("first", "repeat")):
                with self.subTest(resized=resized):
                    output = root / ("resized-" + "-".join(resized))

                    def resize_driver(args, **kwargs):
                        if args[0] != "synthetic-driver":
                            return real_run(args, **kwargs)
                        directory = args[3]
                        publish(directory, False, directory.name in resized)
                        if directory.name in resized:
                            block = struct.pack("<8sIIIiiB", b"SIMSAVE", 15, 5, 4, 0, 0, 0) + bytes(20 * 36)
                            (directory / "2.simsave").write_bytes(block)
                        return subprocess.CompletedProcess(args, 0)

                    with patch("reference_smoke.subprocess.run", side_effect=resize_driver):
                        result = run(library, output, "synthetic-driver", os.environ["ONI_SAVE"],
                                     probe_inputs=(initial, frame), solid_events=True,
                                     allocation=(batch, 2, 2), recorded_index=recorded / "index.json",
                                     recorded_probe=recorded, recorded_session=recorded / "session.json",
                                     post_fetch=True, require_interior_change=True)
                    self.assertEqual(result["status"], "different")
                    self.assertEqual((result["run"], result["publication"]), (resized[0], 2))
                    self.assertIn("comparison", result)
                    self.assertEqual(result["comparison"]["status"], "equal" if len(resized) == 2 else "different")
                    self.assertEqual([row["run"] for row in result["layout_mismatches"]], list(resized))
                    for name in resized:
                        self.assertEqual(result["frame_grid_changes"][name]["status"], "unaligned")
                        self.assertEqual(result[f"recorded_vs_{name}"]["publication"], 2)
                        probes = result[f"recorded_probe_vs_{name}"]
                        self.assertEqual(probes["frame_probe"]["fetch"], 2)
                        self.assertEqual(probes["solid_events"]["fetch"], 1)

            # A later run must not erase evidence of an earlier discrepancy.
            for side in ("recorded", "first"):
                for filename in ("2.simsave", "index.json", "frame-probe.json", "solid-events.json"):
                    with self.subTest(side=side, filename=filename):
                        output = root / f"{side}-{filename}"

                        def overwrite(args, **kwargs):
                            if args[0] != "synthetic-driver":
                                return real_run(args, **kwargs)
                            directory = args[3]
                            publish(directory, False, False)
                            target = output / side / filename
                            if directory.name == "first" and side == "first":
                                if filename.endswith(".simsave"):
                                    target.write_bytes(target.read_bytes()[:-1] + b"X")
                                else:
                                    target.write_bytes(target.read_bytes() + b" ")
                            if directory.name == "repeat":
                                if side == "first":
                                    target.write_bytes((directory / filename).read_bytes())
                                elif filename.endswith(".simsave"):
                                    replacement = target.read_bytes()[:-1] + b"X"
                                    for parent in (target.parent, output / "first", directory):
                                        (parent / filename).write_bytes(replacement)
                                else:
                                    target.write_bytes(target.read_bytes() + b" ")
                            return subprocess.CompletedProcess(args, 0)

                        with patch("reference_smoke.subprocess.run", side_effect=overwrite):
                            result = run(library, output, "synthetic-driver", os.environ["ONI_SAVE"],
                                         probe_inputs=(initial, frame), solid_events=True,
                                         allocation=(batch, 2, 2), recorded_index=recorded / "index.json",
                                         recorded_probe=recorded, recorded_session=recorded / "session.json",
                                         post_fetch=True)
                        self.assertEqual(result["status"], "different")
                        self.assertEqual((result["source"], result["file"]), (side, filename))

    def test_room_capture_and_replay(self):
        source = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            driver, lib, caller = (root / name for name in ("driver", "room.so", "caller"))
            cxx = os.getenv("CXX", "c++")
            subprocess.run([cxx, "-std=c++23", source / "oni_reference_init.cpp", "-lz", "-ldl",
                            "-o", driver], check=True)
            subprocess.run([cxx, "-std=c++23", "-shared", "-fPIC", "-pthread", "-DTEST_REFERENCE_BORDER",
                            source / "tests/reference_init_backend.cpp", "-o", lib], check=True)
            subprocess.run([cxx, "-std=c++23", source / "tests/room_capture.cpp", lib, "-lz",
                            "-o", caller], check=True)
            for mode in ("truncated", "skip-snapshot", "bad-start", "short", "extra", "duplicate",
                         "null-update", "short-update", "wrong-batch", "bad-fetch", "ignored-error",
                         "reject-start", "early-fetch"):
                target = root / mode
                result = subprocess.run([caller, target, mode], capture_output=True)
                self.assertEqual(result.returncode, 1, (mode, result.stderr))
                self.assertFalse((target / "index.json").exists(), mode)

            capture = root / "complete"
            subprocess.run([caller, capture, "ok"], check=True, capture_output=True)
            batch, initial, frame, snapshot, counts, events = (
                capture / name for name in ("allocation.onimsg", "initial.simsave", "frame.onimsg",
                                            "1.simsave", "frame-probe.json", "solid-events.json"))
            mutated = root / "mutated"
            subprocess.run([caller, mutated, "mutate"], check=True, capture_output=True)
            for path in (batch, initial, frame, snapshot, counts, events):
                self.assertEqual((mutated / path.name).read_bytes(), path.read_bytes(), path.name)
            self.assertEqual(snapshot.read_bytes(), initial.read_bytes())
            self.assertEqual(probe_counts(capture), [0, 1])
            self.assertEqual([len(b) for b in solid_batches(capture)], [2, 1])
            manifest = capture / "session.json"
            record = session_manifest(lib, batch, initial, frame, snapshot, counts, events)
            def finalize(directory, code=0, width=3):
                result = subprocess.run([sys.executable, source / "seal_room.py", lib, directory,
                                         str(width), "2"], capture_output=True)
                self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
                return json.loads(result.stderr if code else result.stdout)

            self.assertEqual(finalize(capture)["format"], "oni-room-v1")
            self.assertEqual(json.loads(manifest.read_text()), record)
            def room_cli(directory, name, code, *options):
                result = subprocess.run([
                    sys.executable, source / "reference_smoke.py", lib, root / name,
                    "--driver", driver, "--save-tool", os.environ["ONI_SAVE"],
                    "--room", directory, "3", "2", *options], capture_output=True)
                self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
                if code == 2:
                    self.assertFalse((root / name).exists())
                return json.loads(result.stderr if code == 2 else result.stdout)

            def capture_cli(directory, *options, allocation=batch, code=0):
                result = subprocess.run([driver, lib, allocation, directory, "--load", initial,
                                         "--start", "--capture-room", frame, *options], capture_output=True)
                self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
                return result

            fingerprint = record["library_sha256"]
            from preflight import artifact, elf_exports
            preflight = root / "preflight.json"
            assembly = root / "synthetic-managed.dll"
            assembly.write_bytes(b"fixture-a")
            metadata = dict(managed_assembly=artifact(assembly), sim_pinvoke_rows=["1: void X::Init() 256 (SIM_Initialize SimDLL)"],
                            simulation_libraries=[dict(sha256=fingerprint, dynamic_exports=elf_exports(lib))])
            preflight.write_text(json.dumps(dict(metadata, reference_callback_return="differs")))
            with patch("seal_room.run_driver") as launch:
                with self.assertRaisesRegex(ValueError, "callback"):
                    capture_and_seal(lib, root / "blocked-callback", 3, 2, (batch, initial, frame),
                                     driver, preflight=preflight)
                launch.assert_not_called()
            rejection = room_cli(capture, "callback-blocked", 2, "--preflight", preflight)
            self.assertIn("callback", rejection["detail"])
            preflight.write_text(json.dumps(dict(metadata, reference_callback_return="matches",
                                                  game_directory="private-location")))
            assembly.write_bytes(b"fixture-b")
            with patch("seal_room.run_driver") as launch:
                with self.assertRaisesRegex(ValueError, "managed assembly differs"):
                    capture_and_seal(lib, root / "stale", 3, 2, (batch, initial, frame), driver,
                                     preflight=preflight, managed_assembly=assembly)
                launch.assert_not_called()
            stale = room_cli(capture, "stale-replay", 2, "--preflight", preflight, "--managed-assembly", assembly)
            self.assertIn("managed assembly differs", stale["detail"])
            room_cli(capture, "no-report", 2, "--managed-assembly", assembly)
            assembly.write_bytes(b"fixture-a")
            audit = room_cli(capture, "interfaces-audit", 0, "--preflight", preflight,
                             "--managed-assembly", assembly, "--verify-only", "--driver", root / "missing-driver")
            self.assertFalse(audit["replayed"])
            identity = audit["input_sha256"]
            wrong_input = ("0" if identity[0] != "0" else "1") + identity[1:]
            failed = room_cli(capture, "wrong-input", 1, "--expected-input-sha256", wrong_input)
            self.assertEqual(failed, dict(status="different", check="input_sha256",
                                          expected=wrong_input, actual=identity))
            self.assertFalse((root / "wrong-input").exists())
            room_cli(capture, "invalid-input", 2, "--expected-input-sha256", "bad")
            with patch("seal_room.run_driver") as launch:
                rejected = capture_and_seal(lib, root / "wrong-seed", 3, 2, (batch, initial, frame),
                                            driver, expected_input_sha256=wrong_input)
                self.assertEqual(rejected, failed)
                launch.assert_not_called()
            self.assertEqual(audit["preflight"], dict(import_rows=1, driver_exports=6, callback_return="matches",
                                                     managed_assembly="matches"))
            self.assertNotIn("private-location", json.dumps(audit))
            preflight.write_text(json.dumps(dict(metadata, simulation_libraries=[])))
            rejected = room_cli(capture, "wrong-library", 2, "--preflight", preflight, "--verify-only")
            self.assertIn("fingerprint", rejected["detail"])
            preflight.write_text(json.dumps(metadata))
            wrong = ("1" if fingerprint[0] == "0" else "0") + fingerprint[1:]
            for expected, code in ((wrong, 1), ("g" * 64, 2), (fingerprint[:-1], 2)):
                with self.subTest(expected=expected):
                    target, log = root / "rejected", root / "rejected.log"
                    result = subprocess.run([
                        sys.executable, source / "seal_room.py", lib, target, "3", "2",
                        "--capture", batch, initial, frame, "--driver", driver, "--capture-log", log,
                        "--expected-library-sha256", expected], capture_output=True)
                    self.assertEqual(result.returncode, code, result.stderr)
                    self.assertFalse(target.exists())
                    self.assertFalse(log.exists())
                    if code == 1:
                        self.assertEqual(json.loads(result.stdout), dict(
                            status="different", check="library_sha256", expected=wrong, actual=fingerprint))
                    else:
                        self.assertIn("SHA-256", json.loads(result.stderr)["detail"])

            for version, options in ((1, []), (2, ["--post-fetch-snapshot"])):
                directory = root / f"native-{version}"
                result = capture_cli(directory, *options)
                self.assertIn(b"joined", result.stdout)
                for path in (batch, initial, frame, snapshot, counts, events):
                    self.assertEqual((directory / path.name).read_bytes(), path.read_bytes())
                self.assertFalse((directory / "session.json").exists())
                self.assertEqual(finalize(directory)["format"], f"oni-room-v{version}")
                report = room_cli(directory, f"native-replay-{version}", 0, "--driver-timeout", "30",
                                  "--preflight", preflight, *options)
                self.assertEqual(report["preflight"], dict(import_rows=1, driver_exports=6,
                                                           callback_return="not_checked"))
                for pair in ("recorded_vs_first", "recorded_vs_repeat", "comparison"):
                    self.assertEqual(report[pair], dict(status="equal", publications=version))
                self.assertEqual(report["recorded_probe_vs_repeat"]["solid_events"]["status"], "equal")
                before = (directory / "index.json").read_bytes()
                capture_cli(directory, *options, code=2)
                self.assertEqual((directory / "index.json").read_bytes(), before)

                bound = root / f"bound-{version}"
                result = subprocess.run([
                    sys.executable, source / "seal_room.py", lib, bound, "3", "2",
                    "--expected-library-sha256", fingerprint.upper(),
                    "--capture", batch, initial, frame, "--driver", driver, "--driver-timeout", "30", *options], capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["format"], f"oni-room-v{version}")
                self.assertEqual((bound / "session.json").read_bytes(), (directory / "session.json").read_bytes())
                self.assertEqual(room_cli(bound, f"bound-check-{version}", 0, "--verify-only")["status"],
                                 "verified")

                combined = root / f"combined-{version}"
                replay = root / f"replay-{version}"
                strict = ["--require-interior-change"] if version == 2 else []
                result = subprocess.run([
                    sys.executable, source / "seal_room.py", lib, combined, "3", "2",
                    "--capture", batch, initial, frame, "--driver", driver, "--driver-timeout", "30",
                    "--expected-library-sha256", fingerprint.upper(), "--replay-output", replay,
                    "--preflight", preflight, "--managed-assembly", assembly,
                    "--expected-input-sha256", identity.upper(),
                    "--save-tool", os.environ["ONI_SAVE"], "--require-processed", "--require-load-match",
                    *options, *strict],
                    capture_output=True)
                self.assertEqual(result.returncode, 3 if strict else 0, result.stderr)
                summary = json.loads(result.stdout)
                self.assertEqual(summary["capture"]["status"], "sealed")
                for phase in ("capture", "replay"):
                    self.assertEqual(summary[phase]["input_sha256"], identity)
                self.assertEqual(summary["replay"]["preflight"], dict(report["preflight"], managed_assembly="matches"))
                for side in ("recorded", "first", "repeat"):
                    self.assertEqual(summary["replay"]["load_grid_changes"][side]["status"], "equal")
                self.assertEqual(summary["status"], "inconclusive" if strict else "equal")
                if strict:
                    self.assertEqual(summary["replay"]["check"], "no_interior_change")
                for pair in ("recorded_vs_first", "recorded_vs_repeat", "comparison"):
                    self.assertEqual(summary["replay"][pair], report[pair])
                self.assertEqual((combined / "session.json").read_bytes(), (bound / "session.json").read_bytes())

            blocked = root / "blocked"
            destination = root / "unused-output"
            for options in (["--replay-output", capture], ["--replay-output", blocked],
                            ["--replay-output", destination, "--capture-log", destination],
                            ["--replay-output", destination, "--require-interior-change"],
                            ["--require-processed"], ["--save-tool", "unused"]):
                with self.subTest(options=options):
                    result = subprocess.run([
                        sys.executable, source / "seal_room.py", lib, blocked, "3", "2",
                        "--capture", batch, initial, frame, "--driver", driver, *options], capture_output=True)
                    self.assertEqual(result.returncode, 2, result.stdout)
                    self.assertFalse(blocked.exists())
                    self.assertFalse(destination.exists())

            # Replace the library after the native process exits, or alter a valid grid byte.
            real_run = subprocess.run
            for field in ("library_sha256", "initial_sha256", "format"):
                target = root / field
                backend = root / f"{field}.so"
                backend.write_bytes(lib.read_bytes())

                def changed(command, **kwargs):
                    if field == "format":
                        command = command[:-1]  # Simulate a driver dropping the second snapshot.
                    result = real_run(command, **kwargs)
                    if field == "library_sha256":
                        backend.write_bytes(b"different library")
                    elif field == "initial_sha256":
                        grid = target / initial.name
                        data = bytearray(grid.read_bytes())
                        data[29] ^= 1
                        grid.write_bytes(data)
                    return result

                with patch("seal_room.subprocess.run", side_effect=changed):
                    with self.assertRaisesRegex(ValueError, field):
                        capture_and_seal(backend, target, 3, 2, (batch, initial, frame),
                                         driver, post_fetch=field == "format")
                self.assertTrue((target / "index.json").exists())
                self.assertFalse((target / "session.json").exists())

            wrong = root / "wrong-size.onimsg"
            data = bytearray(batch.read_bytes())
            struct.pack_into("<ii", data, 20, 2, 3)
            struct.pack_into("<I", data, len(data) - 4, zlib.crc32(data[8:-4]))
            wrong.write_bytes(data)
            failed = capture_cli(root / "mismatch", allocation=wrong, code=2)
            self.assertIn(b"final AllocateCells", failed.stderr)
            self.assertFalse((root / "mismatch").exists())
            capture_cli(root / "bad-option", "--unknown", code=2)
            self.assertFalse((root / "bad-option").exists())

            room_cli(capture, "no-live-probe", 2, "--verify-only", "--require-processed")
            live = room_cli(capture, "live-probe", 0, "--require-processed")
            self.assertEqual(live["positive_frame_count"], dict(recorded=True, first=True, repeat=True))
            original_manifest = manifest.read_bytes()
            room_cli(capture, "mixed", 2, "--recorded-probe", capture)
            room_cli(capture, "wrong-profile", 2, "--post-fetch-snapshot")
            room_cli(capture, "wrong-lib", 2, "--recorded-library-sha256", "0" * 64)
            saved_frame = root / "saved-frame"
            frame.rename(saved_frame)
            frame.symlink_to(saved_frame)
            room_cli(capture, "linked", 2, "--verify-only")
            frame.unlink()
            saved_frame.rename(frame)
            self.assertEqual(room_cli(capture, "short-v1", 0)["verified_session"], record)
            finalize(capture, 2)
            self.assertEqual(manifest.read_bytes(), original_manifest)
            finalize(root / "short", 2)
            self.assertFalse((root / "short/session.json").exists())
            result = subprocess.run([
                sys.executable, source / "reference_smoke.py", lib, root / "replay",
                "--driver", driver, "--save-tool", os.environ["ONI_SAVE"],
                "--allocation", batch, "3", "2", "--probe", initial, frame, "--solid-events",
                "--recorded-index", capture / "index.json", "--recorded-probe", capture,
                "--recorded-session", manifest], capture_output=True)
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            report = json.loads(result.stdout)
            self.assertEqual(report["verified_session"], record)
            for key in ("comparison", "recorded_vs_first", "frame_probe", "solid_events"):
                self.assertEqual(report[key]["status"], "equal")
            for key in ("frame_probe", "solid_events"):
                self.assertEqual(report["recorded_probe_vs_first"][key]["status"], "equal")

            post = root / "post"
            subprocess.run([caller, post, "post"], check=True, capture_output=True)
            second = post / "2.simsave"
            expected = bytearray(initial.read_bytes())
            expected[29] = 42
            self.assertEqual(second.read_bytes(), expected)

            def replay(name, code, *options):
                result = subprocess.run([
                    sys.executable, source / "reference_smoke.py", lib, root / name,
                    "--driver", driver, "--save-tool", os.environ["ONI_SAVE"],
                    "--allocation", post / batch.name, "3", "2", "--probe", post / initial.name,
                    post / frame.name, "--solid-events", "--recorded-index", post / "index.json",
                    "--recorded-probe", post, "--recorded-session", manifest,
                    "--post-fetch-snapshot", *options], capture_output=True)
                self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
                return json.loads(result.stdout) if code != 2 else None

            def seal():
                paths = [post / p.name for p in (batch, initial, frame, snapshot, counts, events)]
                manifest.write_text(json.dumps(session_manifest(lib, *paths, post_fetch=second)))

            replay("wrong-version", 2)
            manifest = post / "session.json"
            index = post / "index.json"
            entries = json.loads(index.read_text())
            for bad in (entries[:1], [entries[0], dict(entries[1], snapshot="../2.simsave")]):
                index.write_text(json.dumps(bad))
                finalize(post, 2)
                self.assertFalse(manifest.exists())
            index.write_text(json.dumps(entries))
            finalize(post, 2, width=4)
            self.assertFalse(manifest.exists())
            second.write_bytes(expected[:-1])
            finalize(post, 2)
            self.assertFalse(manifest.exists())
            second.write_bytes(expected)
            self.assertEqual(finalize(post)["format"], "oni-room-v2")
            blocked = room_cli(post, "no-opt-in", 2)
            self.assertIn("--post-fetch-snapshot", blocked["detail"])
            checked = room_cli(post, "short-audit", 0, "--verify-only", "--driver", root / "missing")
            self.assertFalse(checked["replayed"])
            self.assertEqual(checked["recording"]["publications"], 2)
            strict_grid = ("--post-fetch-snapshot", "--require-processed", "--require-interior-change")
            room_cli(capture, "load-audit", 2, "--verify-only", "--require-load-match")
            room_cli(capture, "single-grid", 2, "--require-interior-change")
            room_cli(post, "audit-grid", 2, "--verify-only", *strict_grid)
            border_only = room_cli(post, "border-only", 3, *strict_grid)
            self.assertEqual(border_only["check"], "no_interior_change")
            self.assertTrue(all(border_only["positive_frame_count"].values()))

            # Change only elapsed time in the frame payload, then repair its CRC.
            quarter = root / "quarter.onimsg"
            payload = bytearray(frame.read_bytes())
            struct.pack_into("<f", payload, 20, 0.25)
            struct.pack_into("<I", payload, len(payload)-4, zlib.crc32(payload[8:-4]))
            quarter.write_bytes(payload)
            heated = root / "heated"
            capture_and_seal(lib, heated, 3, 2, (batch, initial, quarter), driver, post_fetch=True)
            self.assertEqual((heated / "1.simsave").read_bytes(), snapshot.read_bytes())
            predicted = bytearray(expected)
            struct.pack_into("<f", predicted, 29 + 16 * 6 + 4, 301.0)
            self.assertEqual((heated / "2.simsave").read_bytes(), predicted)
            active = room_cli(heated, "heated-replay", 0, *strict_grid)
            self.assertNotEqual(active["input_sha256"], identity)
            for side in ("recorded", "first", "repeat"):
                change = active["frame_grid_changes"][side]
                self.assertEqual(change["interior"], dict(cells=6, affected_cells=1,
                                                          first_padded_cell=dict(x=1, y=1)))
                self.assertEqual(change["changed_by_field"]["temperature"], 1)
            short = room_cli(post, "short-v2", 0, "--post-fetch-snapshot")
            self.assertNotIn("frame_grid_changes", checked)
            self.assertNotIn("frame_grid_changes", live)
            self.assertEqual(short["status"], "equal")
            for side in ("recorded", "first", "repeat"):
                change = short["frame_grid_changes"][side]
                self.assertEqual((change["cells"], change["affected_cells"]), (20, 1))
                self.assertEqual(change["interior"], dict(cells=6, affected_cells=0, first_padded_cell=None))
                self.assertEqual(change["perimeter"], dict(cells=14, affected_cells=1))
                self.assertEqual(change["changed_by_field"]["element_hash"], 1)
                self.assertEqual(change["padded_bounds"], dict(min_x=0, min_y=0, max_x=0, max_y=0))
            self.assertEqual(short["recorded_vs_repeat"], {"status": "equal", "publications": 2})
            self.assertEqual(short["recorded_probe_vs_first"]["solid_events"]["status"], "equal")
            audit = replay("audit", 0, "--verify-only", "--driver", root / "missing",
                           "--save-tool", root / "missing")
            self.assertEqual((audit["status"], audit["replayed"]), ("verified", False))
            self.assertEqual(audit["recording"], dict(allocation_records=1, frame_regions=1,
                                                     publications=2, events_per_fetch=[2, 1]))
            self.assertFalse((root / "audit/first.log").exists())
            # Deliberately construct malformed fixtures separately from the sealed capture.
            manifest = root / "fixture-session.json"
            # Even a matching manifest cannot make inconsistent capture data valid.
            for name, path, offset in [
                ("bad-origin", second, 20),
                ("bad-layout", post / initial.name, 12),
                ("bad-crc", post / frame.name, -1),
                ("bad-kind", post / batch.name, 8),
                ("bad-counts", post / counts.name, 0),
                ("bad-events", post / events.name, 0),
            ]:
                with self.subTest(name=name):
                    original = path.read_bytes()
                    damaged = bytearray(original)
                    damaged[offset] ^= 1
                    path.write_bytes(damaged)
                    seal()
                    replay(name, 2)
                    self.assertFalse((root / name / "first.log").exists())
                    path.write_bytes(original)
            seal()
            verified = replay("two", 0)
            for key in ("comparison", "recorded_vs_first"):
                self.assertEqual(verified[key], {"status": "equal", "publications": 2})
            # Two fields in padded cell (3, 1) and one in (1, 2) of the 5x4 grid.
            expected[29 + 16*8 + 4] ^= 1
            expected[29 + 16*20 + 8*8 + 4] ^= 1
            expected[29 + 24*20 + 12*11 + 8] ^= 1
            second.write_bytes(expected)
            self.assertEqual(room_cli(post, "short-tampered", 1, "--verify-only")["check"],
                             "post_fetch_sha256")
            self.assertEqual(replay("tampered", 1)["check"], "post_fetch_sha256")
            self.assertFalse((root / "tampered/first.log").exists())
            seal()
            mismatch = replay("changed", 1, "--require-interior-change")
            self.assertEqual(mismatch["comparison"]["status"], "equal")
            changes = mismatch["frame_grid_changes"]
            self.assertEqual(changes["recorded"]["affected_cells"], 3)
            self.assertEqual(changes["recorded"]["interior"]["affected_cells"], 2)
            self.assertEqual(changes["recorded"]["perimeter"]["affected_cells"], 1)
            self.assertEqual(changes["first"]["affected_cells"], 1)
            self.assertEqual(changes["repeat"], changes["first"])
            delta = mismatch["recorded_vs_first"]
            self.assertEqual((delta["publication"], delta["step"]), (2, 1))
            snap = delta["snapshot"]
            self.assertEqual((snap["field"], snap["padded_x"], snap["padded_y"]),
                             ("temperature", 3, 1))
            grid = snap["grid"]
            self.assertEqual((grid["cells"], grid["affected_cells"]), (20, 2))
            self.assertEqual(grid["interior"], dict(cells=6, affected_cells=2, first_padded_cell=dict(x=3, y=1)))
            self.assertEqual(grid["perimeter"], dict(cells=14, affected_cells=0))
            self.assertEqual(grid["padded_bounds"], dict(min_x=1, min_y=1, max_x=3, max_y=2))
            self.assertEqual({k: v for k, v in grid["changed_by_field"].items() if v},
                             dict(temperature=1, disease_count=1, wall_temperature=1))

    def test_first_publication(self):
        source = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe, lib, batch = (root / name for name in ("driver", "fixture.so", "batch"))
            cxx = os.getenv("CXX", "c++")
            subprocess.run([cxx, "-std=c++23", source / "oni_reference_init.cpp", "-lz", "-ldl",
                            "-o", exe], check=True)
            subprocess.run([cxx, "-std=c++23", "-shared", "-fPIC", "-pthread",
                            source / "tests/reference_init_backend.cpp", "-o", lib], check=True)

            padded = root / "padded.so"
            subprocess.run([cxx, "-std=c++23", "-shared", "-fPIC", "-pthread", "-DTEST_REFERENCE_BORDER",
                            source / "tests/reference_init_backend.cpp", "-o", padded], check=True)
            def smoke(backend, output, *extra):
                return subprocess.run([sys.executable, source / "reference_smoke.py", backend, output,
                                       "--driver", exe, "--save-tool", os.environ["ONI_SAVE"], *extra],
                                      capture_output=True)
            wrong = smoke(lib, root / "no-border")
            self.assertEqual(wrong.returncode, 1, wrong.stderr)
            self.assertEqual(json.loads(wrong.stdout)["actual"], {"width": 4, "height": 4, "bytes": 605})
            expected_hash = hashlib.sha256(padded.read_bytes()).hexdigest()
            rejected_dir = root / "wrong-library"
            mismatch = smoke(lib, rejected_dir, "--recorded-library-sha256", expected_hash)
            self.assertEqual(mismatch.returncode, 1, mismatch.stderr)
            self.assertEqual(json.loads(mismatch.stdout), dict(status="different", check="library_sha256",
                             expected=expected_hash, actual=hashlib.sha256(lib.read_bytes()).hexdigest()))
            self.assertFalse(rejected_dir.exists())
            invalid = smoke(lib, rejected_dir, "--recorded-library-sha256", "x" * 64)
            self.assertEqual(invalid.returncode, 2, invalid.stderr)
            self.assertFalse(rejected_dir.exists())
            accepted = smoke(padded, root / "border", "--recorded-library-sha256", expected_hash.upper())
            self.assertEqual(accepted.returncode, 0, accepted.stderr)
            report = json.loads(accepted.stdout)
            self.assertEqual(report["recorded_library_sha256"], expected_hash)
            self.assertEqual(report["layout"], {"width": 6, "height": 6, "bytes": 1325})
            self.assertEqual(report["comparison"], {"status": "equal", "publications": 1})
            self.assertEqual(smoke(lib, root / "border").returncode, 2)

            def frame(first_width):
                data = b"".join(struct.pack("<iiBB", w, h, 0, 0) for w, h in [(first_width, 2), (3, 2)])
                body = struct.pack("<III", 1092408308, 0, len(data)) + data
                return b"ONIMSG01" + body + struct.pack("<I", zlib.crc32(body))

            batch.write_bytes(frame(2))
            custom_dir = root / "custom"
            custom = smoke(padded, custom_dir, "--allocation", batch, "3", "2")
            self.assertEqual(custom.returncode, 0, custom.stderr)
            report = json.loads(custom.stdout)
            self.assertEqual(report["layout"], {"width": 5, "height": 4, "bytes": 749})
            self.assertEqual(report["input_source"], "caller-supplied allocation")
            self.assertEqual((custom_dir / "allocation.onimsg").read_bytes(), frame(2))
            self.assertEqual(report["comparison"], {"status": "equal", "publications": 1})
            # Independent oracle: the padded fixture updates the marker for 4x4 then 5x4.
            baseline = root / "observed"
            baseline.mkdir()
            recorded = baseline / "room.simsave"
            observed = (b"SIMSAVE\0" + struct.pack("<5IB", 15, 5, 4, 0, 0, 0)
                        + struct.pack("<I", (16 * 31 + 20) & 127) + bytes(36 * 20 - 4))
            recorded.write_bytes(observed)
            index = baseline / "index.json"
            index.write_text(json.dumps([{"publication": 1, "step": 0, "snapshot": recorded.name}]))
            opts = ("--allocation", batch, "3", "2", "--recorded-index", index)
            match = smoke(padded, root / "matched", *opts)
            self.assertEqual(match.returncode, 0, match.stderr)
            self.assertEqual(json.loads(match.stdout)["recorded_vs_first"]["status"], "equal")
            different = bytearray(observed)
            different[33] ^= 1
            recorded.write_bytes(different)
            mismatch = smoke(padded, root / "mismatched", *opts)
            self.assertEqual(mismatch.returncode, 1, mismatch.stderr)
            result = json.loads(mismatch.stdout)
            self.assertEqual(result["comparison"]["status"], "equal")
            delta = result["recorded_vs_first"]
            self.assertEqual((delta["publication"], delta["step"], delta["snapshot"]["field"],
                              delta["snapshot"]["expected_byte"], delta["snapshot"]["actual_byte"]),
                             (1, 0, "temperature", 1, 0))
            self.assertEqual((root / "matched/recorded/1.simsave").read_bytes(), observed)
            recorded.write_bytes(observed[:-1])
            self.assertEqual(smoke(padded, root / "invalid-baseline", *opts).returncode, 2)
            swapped = smoke(padded, root / "swapped", "--allocation", batch, "2", "3")
            self.assertEqual(swapped.returncode, 1, swapped.stderr)
            self.assertEqual(json.loads(swapped.stdout)["expected"], {"width": 4, "height": 5, "bytes": 749})
            self.assertEqual(json.loads(swapped.stdout)["actual"], report["layout"])
            for name, width in [("ref", 2), ("replay", 2), ("changed", 1)]:
                batch.write_bytes(frame(width))
                subprocess.run([exe, lib, batch, root / name], check=True)
            grid = (root / "ref/1.simsave").read_bytes()
            expected = b"SIMSAVE\0" + struct.pack("<5IB", 15, 3, 2, 0, 0, 0)
            self.assertEqual(grid, expected + struct.pack("<I", 2) + bytes(36*6 - 4))
            def compare(name):
                return diff_snapshots(root / "ref/index.json", root / name / "index.json",
                                      os.environ["ONI_SAVE"])
            self.assertEqual(compare("replay"), {"status": "equal", "publications": 1})
            result = compare("changed")
            self.assertEqual((result["step"], result["publication"], result["snapshot"]["field"]),
                             (0, 1, "element_hash"))
            initial = root / "initial.simsave"
            data = (b"SIMSAVE\0" + struct.pack("<IIIiiB", 15, 3, 2, -7, 12, 0x81)
                    + bytes(range(216)))
            initial.write_bytes(data)
            def load(name):
                return subprocess.run([exe, lib, batch, root / name, "--load", initial],
                                      capture_output=True)
            self.assertEqual(load("loaded").returncode, 0)
            self.assertEqual((root / "loaded/1.simsave").read_bytes(), data)
            def launch(backend, name, *extra):
                return subprocess.run([exe, backend, batch, root / name, "--load", initial, "--start", *extra],
                                      capture_output=True, timeout=10)
            started = launch(lib, "started")
            self.assertEqual((started.returncode, started.stdout.splitlines()), (0, [b"started", b"joined"]))
            self.assertEqual((root / "started/1.simsave").read_bytes(), data)
            self.assertEqual(json.loads((root / "started/index.json").read_text()),
                             [{"publication": 1, "step": 0, "snapshot": "1.simsave"}])
            probe = launch(lib, "probe", "--probe-frame")
            self.assertEqual(probe.returncode, 0, probe.stderr)
            self.assertEqual(json.loads((root / "probe/frame-probe.json").read_text()),
                             {"submitted_frames": 1, "num_frames_processed": [0, 1]})
            self.assertEqual((root / "probe/index.json").read_bytes(),
                             (root / "started/index.json").read_bytes())
            region_file = root / "regions.onimsg"
            regions = (struct.pack("<7I", 0x3e800000, 0xffffffff, 0, 3, 2, 0x80000000, 0)
                       + struct.pack("<7I", 0x3f000000, 4, 5, 6, 7, 0x3f800000, 0x7fc00019))
            def encoded(payload, kind=3519640899):
                body = struct.pack("<III", kind, 0, len(payload)) + payload
                return b"ONIMSG01" + body + struct.pack("<I", zlib.crc32(body))
            region_file.write_bytes(encoded(regions))
            output = root / "probe-pair"
            pair = smoke(padded, output, "--probe", root / "border/first/1.simsave", region_file)
            self.assertEqual(pair.returncode, 0, pair.stderr)
            self.assertEqual(json.loads(pair.stdout)["frame_probe"],
                             {"status": "equal", "num_frames_processed": [0, 1]})
            solid_pair = root / "solid-pair"
            paired = smoke(padded, solid_pair, "--probe", root / "border/first/1.simsave",
                           region_file, "--solid-events")
            self.assertEqual(paired.returncode, 0, paired.stderr)
            self.assertEqual(json.loads(paired.stdout)["solid_events"],
                             {"status": "equal", "events_per_fetch": [2, 1]})
            left, right = solid_pair / "first", solid_pair / "repeat"
            batches = json.loads((left / "solid-events.json").read_text())
            a, b = batches[0]
            c, = batches[1]
            oracle = root / "captured-probe"
            oracle.mkdir()
            counter_file = oracle / "frame-probe.json"
            counter_file.write_text('{"submitted_frames":1,"num_frames_processed":[0,1]}')
            event_file = oracle / "solid-events.json"
            event_file.write_text(json.dumps([[a, b], [c]]))
            opts = ("--probe", root / "border/first/1.simsave", region_file, "--solid-events",
                    "--recorded-probe", oracle, "--recorded-index", left / "index.json")
            idle = root / "idle.so"
            subprocess.run([cxx, "-std=c++23", "-shared", "-fPIC", "-pthread", "-DTEST_REFERENCE_BORDER",
                            "-DTEST_ZERO_PROCESSED", source / "tests/reference_init_backend.cpp",
                            "-o", idle], check=True)
            self.assertEqual(smoke(idle, root / "no-probe", "--require-processed").returncode, 2)
            mismatch = smoke(idle, root / "idle-mismatch", *opts, "--require-processed")
            self.assertEqual(mismatch.returncode, 1, mismatch.stderr)
            self.assertEqual(json.loads(mismatch.stdout)["positive_frame_count"],
                             dict(recorded=True, first=False, repeat=False))
            original_counts = counter_file.read_bytes()
            counter_file.write_text('{"submitted_frames":1,"num_frames_processed":[0,0]}')
            default = smoke(idle, root / "idle-default", *opts)
            self.assertEqual(default.returncode, 0, default.stderr)
            self.assertEqual(json.loads(default.stdout)["status"], "equal")
            strict_idle = smoke(idle, root / "idle-strict", *opts, "--require-processed")
            self.assertEqual(strict_idle.returncode, 3, strict_idle.stderr)
            idle_report = json.loads(strict_idle.stdout)
            self.assertEqual(idle_report["status"], "inconclusive")
            self.assertEqual(idle_report["positive_frame_count"], dict(recorded=False, first=False, repeat=False))
            self.assertEqual(idle_report["solid_events"]["events_per_fetch"], [2, 1])
            self.assertEqual(idle_report["frame_probe"]["num_frames_processed"], [0, 0])
            counter_file.write_bytes(original_counts)
            matched = smoke(padded, root / "matched-probe", *opts)
            self.assertEqual(matched.returncode, 0, matched.stderr)
            self.assertEqual(json.loads(matched.stdout)["recorded_probe_vs_first"]["solid_events"],
                             {"status": "equal", "events_per_fetch": [2, 1]})
            manifest = oracle / "session.json"
            allocation = solid_pair / "allocation.onimsg"
            files = (padded, allocation, root / "border/first/1.simsave", region_file,
                     left / "1.simsave", counter_file, event_file)
            expected = session_manifest(*files)
            manifest.write_text(json.dumps(expected))
            strict = (*opts, "--allocation", allocation, "4", "4", "--recorded-session", manifest)
            audit = smoke(padded, root / "audit", *strict, "--verify-only")
            self.assertEqual(audit.returncode, 0, audit.stderr)
            self.assertEqual(json.loads(audit.stdout)["recording"]["frame_regions"], 2)
            self.assertFalse((root / "audit/first.log").exists())
            self.assertEqual(smoke(padded, root / "no-manifest", "--verify-only").returncode, 2)
            checked = smoke(padded, root / "session", *strict)
            self.assertEqual(checked.returncode, 0, checked.stderr)
            self.assertEqual(json.loads(checked.stdout)["verified_session"], expected)
            for key, path in zip(("library_sha256", "batch_sha256", "initial_sha256", "frame_sha256",
                                  "recorded_snapshot_sha256", "counts_sha256", "events_sha256"),
                                 files, strict=True):
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                destination = root / key
                rejected = smoke(padded, destination, *strict, "--driver", root / "absent")
                path.write_bytes(original)
                self.assertEqual(rejected.returncode, 1, rejected.stderr)
                self.assertEqual(json.loads(rejected.stdout)["check"], key)
                self.assertFalse((destination / "first.log").exists())
            self.assertEqual(smoke(padded, root / "partial", *opts,
                                   "--recorded-session", manifest).returncode, 2)
            manifest.write_text(json.dumps(dict(expected, frame_sha256=True)))
            self.assertEqual(smoke(padded, root / "invalid-session", *strict).returncode, 2)
            event_file.write_text(json.dumps([[b, a], [c]]))
            counter_file.write_text('{"submitted_frames":1,"num_frames_processed":[0,0]}')
            changed = smoke(padded, root / "changed-probe", *opts)
            self.assertEqual(changed.returncode, 1, changed.stderr)
            report = json.loads(changed.stdout)
            self.assertEqual(report["solid_events"]["status"], "equal")
            self.assertEqual(report["frame_probe"]["status"], "equal")
            self.assertEqual(report["recorded_probe_vs_first"], {
                "frame_probe": dict(status="different", fetch=2, expected=0, actual=1),
                "solid_events": dict(status="different", fetch=1, position=1, expected=b, actual=a),
            })
            event_file.unlink()
            self.assertEqual(smoke(padded, root / "missing-events", *opts).returncode, 2)
            for candidate, fetch, pos, expected, actual in [
                ([[b, a], [c]], 1, 1, a, b),
                ([[a, b], []], 2, 1, c, None),
                ([[a, b, b], [c]], 1, 3, None, b),
            ]:
                (right / "solid-events.json").write_text(json.dumps(candidate))
                self.assertEqual(compare_solid_events(left, right),
                                 dict(status="different", fetch=fetch, position=pos,
                                      expected=expected, actual=actual))
            (right / "solid-events.json").write_text('[[], [{"cell_idx":true,"solid":1}]]')
            with self.assertRaises(ValueError):
                compare_solid_events(left, right)
            probe_path = output / "repeat/frame-probe.json"
            def replace_counts(counts):
                probe_path.write_text(json.dumps({"submitted_frames": 1, "num_frames_processed": counts}))
                return compare_probes(output / "first", output / "repeat")
            self.assertEqual(replace_counts([0, 0]), {"status": "different", "fetch": 2,
                                                      "expected": 1, "actual": 0})
            with self.assertRaises(ValueError):
                replace_counts([False, 1])
            replay = launch(lib, "two-regions", "--probe-frame", region_file)
            self.assertEqual(replay.returncode, 0, replay.stderr)
            self.assertIn(b"regions=" + regions.hex().encode(), replay.stdout.splitlines())
            self.assertEqual((root / "two-regions/frame-probe.json").read_bytes(),
                             (root / "probe/frame-probe.json").read_bytes())
            for n, bad in enumerate([encoded(b""), encoded(regions[:-1]), encoded(regions, 1),
                                     encoded(regions) + b"x", encoded(regions)[:-1]]):
                region_file.write_bytes(bad)
                name = f"bad-region-{n}"
                self.assertEqual(launch(lib, name, "--probe-frame", region_file).returncode, 2)
                self.assertFalse((root / name).exists())
            # Restore a valid frame after the malformed-input cases above.
            region_file.write_bytes(encoded(regions))
            solid = launch(lib, "solid", "--probe-solid-events", region_file)
            self.assertEqual(solid.returncode, 0, solid.stderr)
            self.assertEqual(json.loads((root / "solid/solid-events.json").read_text()),
                             [[{"cell_idx": 7, "solid": 0}, {"cell_idx": 7, "solid": 1}],
                              [{"cell_idx": 9, "solid": 1}]])
            self.assertFalse((root / "probe/solid-events.json").exists())
            reject = root / "reject.so"
            subprocess.run([cxx, "-std=c++23", "-shared", "-fPIC", "-pthread", "-DTEST_REJECT_START",
                            source / "tests/reference_init_backend.cpp", "-o", reject], check=True)
            failed = launch(reject, "refused")
            self.assertEqual(failed.returncode, 2)
            self.assertIn(b"Start returned null", failed.stderr)
            self.assertFalse((root / "refused/index.json").exists())
            for label, bad in [("truncated", data[:-1]), ("trailing", data + b"x"),
                               ("backend-reject", data[:12] + struct.pack("<II", 2, 3) + data[20:])]:
                initial.write_bytes(bad)
                self.assertEqual(load(label).returncode, 2)
                self.assertFalse((root / label / "index.json").exists())
            for invalid in (frame(2) + frame(2), frame(2)[:-1], frame(0)):
                batch.write_bytes(invalid)
                out = root / ("invalid-" + str(len(invalid)))
                self.assertEqual(subprocess.run([exe, lib, batch, out], capture_output=True).returncode, 2)
                self.assertFalse((out / "index.json").exists())
