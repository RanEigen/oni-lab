import os
import subprocess
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(os.getenv("ONI_TRACE"), "set ONI_TRACE to built executable")
class TraceTests(unittest.TestCase):
    def test_record_game_frame(self):
        import struct
        import zlib

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "regions"
            command = [os.environ["ONI_TRACE"], "record-game-frame", path]
            regions = struct.pack("<7I", 0x3e800000, 0xffffffff, 0, 3, 2, 0x80000000, 0)
            regions += struct.pack("<7I", 0x3f000000, 4, 5, 6, 7, 0x3f800000, 0x7fc00019)
            path.write_bytes(regions)
            body = struct.pack("<III", 3519640899, 0, len(regions)) + regions
            expected = b"ONIMSG01" + body + struct.pack("<I", zlib.crc32(body))
            self.assertEqual(subprocess.check_output(command), expected)
            for size in (0, 55, (64 << 20) + 1):
                with path.open("wb") as file:
                    file.truncate(size)
                bad = subprocess.run(command, capture_output=True)
                self.assertEqual((bad.returncode, bad.stdout), (2, b""))

    def test_record_allocate_batch(self):
        import struct
        import zlib

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "allocation.bin"
            raw = struct.pack("<iiBBiiBB", 2, 2, 1, 0, 3, 2, 0, 1)
            path.write_bytes(raw)
            command = [os.environ["ONI_TRACE"], "record-allocate-batch"]
            body = struct.pack("<III", 1092408308, 0, len(raw)) + raw
            frame = b"ONIMSG01" + body + struct.pack("<I", zlib.crc32(body))
            self.assertEqual(subprocess.check_output([*command, "2", path]), frame)
            for count in ("1", "3", "0", "-2", "2x", "2147483648"):
                result = subprocess.run([*command, count, path], capture_output=True)
                self.assertEqual((result.returncode, result.stdout), (2, b""))
            path.write_bytes(raw[:-1])
            result = subprocess.run([*command, "2", path], capture_output=True)
            self.assertEqual((result.returncode, result.stdout), (2, b""))

    def test_replay(self):
        tool = os.environ["ONI_TRACE"]
        raw = subprocess.check_output([tool, "demo"])
        self.assertEqual(raw, subprocess.check_output([tool, "demo"]))
        mismatch = bytearray(raw)
        mismatch[8 + 4*16 + 12] ^= 1  # first published reference result
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "sample.trace"
            for data, code, message in [
                (raw, 0, '"final_state":26'),
                (raw[:-1], 2, "incomplete"),
                (raw[:24]+raw[40:], 2, "reordered"),
                (mismatch, 2, "publication 1: expected 23, replayed 22"),
                (raw + b'x', 2, "trailing"),
            ]:
                path.write_bytes(data)
                p = subprocess.run([tool, "replay", path], capture_output=True, text=True)
                self.assertEqual(p.returncode, code)
                self.assertIn(message, p.stdout + p.stderr)

    def test_message_session(self):
        import struct
        import zlib

        tool = os.environ["ONI_TRACE"]
        raw = subprocess.check_output([tool, "session-demo"])
        self.assertEqual(raw[:8], b"ONISESS1")
        self.assertEqual(raw, subprocess.check_output([tool, "session-demo"]))
        frames = [i for i in range(len(raw)) if raw.startswith(b"ONIMSG01", i)]
        self.assertEqual(len(frames), 4)
        first, second, third, last = frames
        # A frame consists of the header, a one-byte body and one reference.
        size = second - first - 16
        self.assertEqual(raw[first:first+size], raw[last:last+size])
        publish = last - 2 * 16
        wrong_publish = bytearray(raw)
        wrong_publish[publish + 12] ^= 1
        corrupt = bytearray(raw)
        corrupt[first + size - 5] ^= 1

        # Different payload bytes with the same synthetic numeric value and valid
        # inner CRC. Only the session footer can detect this substitution.
        changed = bytearray(raw)
        changed[first + size - 6:first + size - 4] = bytes([0, 12])
        struct.pack_into("<I", changed, first + size - 4,
                         zlib.crc32(changed[first + 8:first + size - 4]))
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "session.trace"
            for label, data, code, expected in [
                ("intact", raw, 0, '"inputs":4,"publications":2,"final_state":420898'),
                ("missing record", raw[:first-16] + raw[second-16:], 2, "reordered"),
                ("missing frame", raw[:first] + raw[first+size:], 2, "message header"),
                ("corrupt payload", corrupt, 2, "message checksum mismatch"),
                ("partial payload", raw[:third+20], 2, "truncated message"),
                ("first publication", wrong_publish, 2, "publication 1:"),
                ("missing publication", raw[:publish] + raw[publish+16:], 2, "reordered"),
                ("substituted frame", changed, 2, "invalid trace footer"),
                ("missing footer", raw[:-16], 2, "incomplete"),
                ("partial footer", raw[:-1], 2, "incomplete"),
                ("trailing data", raw+b"x", 2, "trailing"),
            ]:
                with self.subTest(label=label):
                    path.write_bytes(data)
                    result = subprocess.run([tool, "replay", path], capture_output=True, text=True)
                    self.assertEqual(result.returncode, code, result.stderr)
                    self.assertIn(expected, result.stdout + result.stderr)

    def test_export_and_compare_publications(self):
        import oni_lab as lab

        tool = os.environ["ONI_TRACE"]
        raw = subprocess.check_output([tool, "session-demo"])
        reference = Path(__file__).parent / "examples/session-reference.jsonl"
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "session.trace"
            snapshot = Path(directory) / "snapshot.jsonl"
            trace.write_bytes(raw)
            lab.export_snapshot(trace, snapshot, tool)
            self.assertEqual(lab.diff(reference, snapshot)["publications"], 2)
            snapshot.write_text(snapshot.read_text().replace("420898", "420899"))
            mismatch = lab.diff(reference, snapshot)
            self.assertEqual((mismatch["publication"], mismatch["step"], mismatch["field"],
                              mismatch["expected"], mismatch["actual"]), (2, 2, "state", 420898, 420899))
            previous = snapshot.read_bytes()
            trace.write_bytes(raw[:-1])
            with self.assertRaises(subprocess.CalledProcessError):
                lab.export_snapshot(trace, snapshot, tool)
            self.assertEqual(snapshot.read_bytes(), previous)

    def test_independent_publication_boundaries(self):
        import json
        import struct
        import zlib
        import oni_lab as lab

        tool = os.environ["ONI_TRACE"]
        raw = subprocess.check_output([tool, "boundary-demo"])
        self.assertEqual(raw[:8], b"ONISESS2")
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "session.trace"
            snapshot = Path(directory) / "snapshot.jsonl"
            trace.write_bytes(raw)
            lab.export_snapshot(trace, snapshot, tool)
            _, *frames = map(json.loads, snapshot.read_text().splitlines())
            self.assertEqual([(f["publication"], f["step"], f["worlds"]["main"]["state"])
                              for f in frames],
                             [(1, 0, [10]), (2, 2, [420686]), (3, 2, [420686]),
                              (4, 3, [420898])])

            # A valid footer must not hide a gap in publication numbering.
            records = struct.pack("<8I", 0, 1, 10, 0, 1, 4, 2, 10)
            footer = struct.pack("<4I", 2, 5, zlib.crc32(records), 0)
            for data in (b"ONISESS2" + records + footer, b"ONISESS1" + raw[8:]):
                trace.write_bytes(data)
                p = subprocess.run([tool, "replay", trace], capture_output=True)
                self.assertEqual(p.returncode, 2)
                self.assertIn(b"invalid publication boundary", p.stderr)

    def test_ordered_session_events(self):
        import json
        import struct
        import oni_lab as lab

        tool = os.environ["ONI_TRACE"]
        raw = subprocess.check_output([tool, "event-demo"])
        reference = Path(__file__).parent / "examples/event-reference.jsonl"
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "event.session"
            snapshot = Path(directory) / "snapshot.jsonl"
            trace.write_bytes(raw)
            lab.export_snapshot(trace, snapshot, tool)
            self.assertEqual(lab.diff(reference, snapshot)["publications"], 4)
            rows = [json.loads(line) for line in snapshot.read_text().splitlines()]
            rows[2]["events"].reverse()
            snapshot.write_text("".join(json.dumps(row) + "\n" for row in rows))
            mismatch = lab.diff(reference, snapshot)
            self.assertEqual((mismatch["publication"], mismatch["step"], mismatch["event_index"],
                              mismatch["expected"]["payload"]["value"], mismatch["actual"]["payload"]["value"]),
                             (2, 2, 0, 212, 34))

            # Reference records are independent of the events produced by consuming inputs.
            marker = raw.index(struct.pack("<4I", 7, 6, 212, 0))
            changed = bytearray(raw)
            struct.pack_into("<I", changed, marker + 8, 34)
            trace.write_bytes(changed)
            p = subprocess.run([tool, "replay", trace], capture_output=True)
            self.assertEqual(p.returncode, 2)
            self.assertIn(b"publication 2 event index 0", p.stderr)
