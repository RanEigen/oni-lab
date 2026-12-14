import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from zipfile import ZipFile

from init_pack import create, verify
from test_native import fixture


@unittest.skipUnless(os.getenv("ONI_TRACE") and os.getenv("ONI_SAVE"), "requires both executables")
class PackTests(unittest.TestCase):
    def test_migration_and_integrity(self):
        trace_tool, save_tool = os.environ["ONI_TRACE"], os.environ["ONI_SAVE"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save, session, pack = [root / name for name in ("start", "session", "pack")]
            save.write_bytes(fixture())
            context = "0" * 64 + hashlib.sha256(save.read_bytes()).hexdigest()
            session.write_bytes(subprocess.check_output([trace_tool, "context-demo", context]))
            expected = subprocess.check_output([save_tool, "extract-sim", save])
            manifest = create(pack, session, save, trace_tool, save_tool)
            save.write_bytes(fixture(change=True))
            with self.assertRaisesRegex(ValueError, "initial_save differs"):
                create(pack, session, save, trace_tool, save_tool)
            pack = pack.rename(root / "migrated.zip")
            save.unlink()
            session.unlink()
            self.assertEqual(verify(pack), manifest)
            with ZipFile(pack) as archive:
                members = {name: archive.read(name) for name in archive.namelist()}
            self.assertEqual(members["initial.simsave"], expected)
            session.write_bytes(members["record.session"])
            replay = json.loads(subprocess.check_output([trace_tool, "replay", session]))
            self.assertEqual(replay["publications"], 4)
            # Repack to give the damaged bytes a valid ZIP CRC.
            for damaged in (expected[:-1], expected[:-1] + bytes([expected[-1] ^ 1])):
                with ZipFile(pack, "w") as archive:
                    for name, data in members.items():
                        archive.writestr(name, damaged if name == "initial.simsave" else data)
                with self.assertRaisesRegex(ValueError, "fingerprint or length differs"):
                    verify(pack)

    def test_initial_grid_values_and_coordinates(self):
        import struct
        from oni_lab import frames, diff

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save, session, pack, output = [root / n for n in ("save", "session", "pack", "grid")]
            raw = bytearray(fixture(compressed=False))
            start = raw.index(b"SIMSAVE\0") + 29
            bits = [0x80000000, 0x7fc00001, 0x7f800000, 0x42800000]
            for i, word in enumerate(bits):
                struct.pack_into("<4I", raw, start + 16*i, 100+i, word, 500+i, 600+i)
                struct.pack_into("<Ii", raw, start + 64 + 8*i, 200+i, -i)
                struct.pack_into("<3I", raw, start + 96 + 12*i, 300+i, 700+i, 800+i)
            save.write_bytes(raw)
            context = "0"*64 + hashlib.sha256(raw).hexdigest()
            session.write_bytes(subprocess.check_output([os.environ["ONI_TRACE"], "context-demo", context]))
            manifest = create(pack, session, save, os.environ["ONI_TRACE"], os.environ["ONI_SAVE"])
            save.unlink()
            session.unlink()
            import sys
            cmd = [sys.executable, Path(__file__).with_name("init_pack.py"), "initial-snapshot",
                   pack, output, "--save-tool", os.environ["ONI_SAVE"]]
            subprocess.run(cmd, check=True, capture_output=True)
            header, row = frames(output)
            self.assertEqual(header["worlds"], {"padded": [2, 2]})
            self.assertEqual(header["input_sha256"], manifest["session"]["sha256"])
            self.assertEqual((row["step"], row["publication"], row["events"]), (0, 1, []))
            expected = {"temperature": [f"{word:08x}" for word in bits], "disease_count": [0,-1,-2,-3]}
            for name, base in [("element_hash",100), ("disease_hash",200), ("wall_element",300)]:
                expected[name] = list(range(base, base+4))
            for name, base in [("mass",500), ("radiation",600), ("wall_mass",700), ("wall_temperature",800)]:
                expected[name] = [f"{base+i:08x}" for i in range(4)]
            self.assertEqual(row["worlds"]["padded"], expected)
            row["worlds"]["padded"]["temperature"][2] = "7f800001"
            changed = root / "changed"
            changed.write_text(json.dumps(header) + "\n" + json.dumps(row) + "\n")
            result = diff(output, changed)
            self.assertEqual((result["x"], result["y"], result["field"]), (0, 1, "temperature"))
            # Replay one recorded message from the same independently checked initial grid.
            msg = root / "temperature.msg"
            replayed = root / "replayed.jsonl"
            def record(x, y):
                return subprocess.check_output([os.environ["ONI_SAVE"], "record-temperature",
                                                str(x), str(y), "7fc0abcd"])
            msg.write_bytes(record(1, 0))
            replay_cmd = [sys.executable, Path(__file__).with_name("init_pack.py"), "replay-cell",
                          pack, replayed, "--message", msg, "--save-tool", os.environ["ONI_SAVE"]]
            subprocess.run(replay_cmd, check=True, capture_output=True)
            replay_header, before, after = frames(replayed)
            self.assertEqual(before["worlds"]["padded"], expected)
            changed_grid = dict(expected, temperature=list(expected["temperature"]))
            changed_grid["temperature"][1] = "7fc0abcd"
            self.assertEqual(after["worlds"]["padded"], changed_grid)
            self.assertEqual((before["publication"], before["step"], after["publication"], after["step"]),
                             (1, 0, 2, 1))
            self.assertEqual(replay_header["source"], "synthetic")
            last_good = replayed.read_bytes()
            raw_msg = msg.read_bytes()
            for invalid in (record(2, 0), record(0, 2), raw_msg[:-1], raw_msg + b"x",
                            raw_msg[:-1] + bytes([raw_msg[-1] ^ 1])):
                msg.write_bytes(invalid)
                self.assertNotEqual(subprocess.run(replay_cmd, capture_output=True).returncode, 0)
                self.assertEqual(replayed.read_bytes(), last_good)
            previous = output.read_bytes()
            pack.write_bytes(b"truncated")
            self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            self.assertEqual(output.read_bytes(), previous)

    def test_cell_session_consumption_order(self):
        from init_pack import snapshot
        from oni_lab import frames

        tool = os.environ["ONI_SAVE"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save, trace, pack, operations, output = [root / n for n in ("save","trace","pack","ops","out")]
            save.write_bytes(fixture())
            context = "0"*64 + hashlib.sha256(save.read_bytes()).hexdigest()
            trace.write_bytes(subprocess.check_output([os.environ["ONI_TRACE"], "context-demo", context]))
            create(pack, trace, save, os.environ["ONI_TRACE"], tool)
            messages = []
            for bits in ("3f800000", "40000000"):
                message = root / bits
                message.write_bytes(subprocess.check_output([tool, "record-temperature", "1", "0", bits]))
                messages.append(message)
            for first, second in (messages, messages[::-1]):
                raw = subprocess.check_output([tool, "record-cell-session", "publish", "input", first,
                                               "input", second, "publish", "advance", "publish"])
                operations.write_bytes(raw)
                snapshot(pack, output, tool, operations, session=True)
                _, start, queued, applied = frames(output)
                self.assertEqual([(f["publication"], f["step"]) for f in (start, queued, applied)],
                                 [(1, 0), (2, 0), (3, 1)])
                self.assertEqual(queued["worlds"], start["worlds"])
                target = start["worlds"]["padded"]["temperature"]
                self.assertEqual(target[1], "00000000")
                target[1] = second.name
                self.assertEqual(applied["worlds"], start["worlds"])
            previous = output.read_bytes()
            # Drop a complete checksummed publish record or truncate the mandatory footer.
            for damaged in (raw[:8] + raw[36:], raw[:-1], raw + b"!"):
                operations.write_bytes(damaged)
                with self.assertRaises(subprocess.CalledProcessError):
                    snapshot(pack, output, tool, operations, session=True)
                self.assertEqual(output.read_bytes(), previous)
