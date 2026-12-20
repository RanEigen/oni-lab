"""Create session.json once, at the end of a quiescent RoomRecorder capture."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import NamedTemporaryFile

from oni_lab import digest, dump, require, unique
from preflight import match_imports
from reference_smoke import (ROOM_INPUTS, check_driver_timeout, check_room, check_room_inputs,
                             library_difference, padded_layout, room_entries, run as replay_room,
                             run_driver, session_manifest)


ROOM_EXPORTS = {"SIM_Initialize", "SIM_Shutdown", "SIM_HandleMessages",
                "SIM_HandleMessage", "SIM_BeginSave", "SIM_EndSave"}


def check_preflight(path, fingerprint):
    """Only use report metadata. Never open a library path supplied by the report."""
    try:
        report = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    except (ValueError, OSError, RecursionError):
        raise ValueError("cannot read valid preflight JSON") from None
    require(isinstance(report, dict), "expected preflight object")
    if "reference_callback_return" in report:
        require(report["reference_callback_return"] == "matches",
                "preflight callback return type not confirmed")
    rows = report.get("sim_pinvoke_rows")
    require(isinstance(rows, list) and rows and all(isinstance(row, str) for row in rows),
            "expected nonempty preflight --interfaces imports")
    libraries = report.get("simulation_libraries")
    require(isinstance(libraries, list), "expected preflight library list")
    candidates = [lib for lib in libraries if isinstance(lib, dict) and lib.get("sha256") == fingerprint]
    require(len(candidates) == 1, "expected one preflight candidate with the selected library fingerprint")
    table = candidates[0].get("dynamic_exports")
    require(isinstance(table, dict) and table.get("status") == "inspected",
            "selected library exports not inspected")
    symbols = table.get("symbols")
    require(isinstance(symbols, list) and all(isinstance(name, str) for name in symbols),
            "invalid preflight export list")
    # Recompute against just this ELF, ignoring cached matches for other candidates.
    matches = match_imports(rows, [{"relative_path": "selected", "dynamic_exports": table}])
    require(all(row.get("by_library", {}).get("selected") == "exported" for row in matches),
            "selected library does not cover all preflight imports")
    require(ROOM_EXPORTS <= {name.split("@@", 1)[0] for name in symbols},
            "selected library lacks room driver exports")


def capture_and_seal(library, directory, width, height, inputs, driver, post_fetch=False,
                     driver_timeout=None, capture_log=None, expected_library_sha256=None,
                     preflight=None):
    check_driver_timeout(driver_timeout)
    expected = padded_layout(width, height)
    require(not os.path.lexists(directory), "capture requires a new directory")
    batch, initial, frame = inputs
    check_room_inputs(batch, initial, frame, expected)
    library = library.resolve(strict=True)
    before = dict(library_sha256=digest(library), batch_sha256=digest(batch),
                  initial_sha256=digest(initial), frame_sha256=digest(frame),
                  format="oni-room-v2" if post_fetch else "oni-room-v1")
    if expected_library_sha256 is not None:
        if difference := library_difference(expected_library_sha256, before["library_sha256"]):
            return difference
    if preflight is not None:
        check_preflight(preflight, before["library_sha256"])
    command = [driver, library, batch, directory, "--load", initial, "--start", "--capture-room", frame]
    if post_fetch:
        command.append("--post-fetch-snapshot")
    if capture_log is not None:
        require(capture_log.resolve() != directory.resolve(), "capture log must differ from output directory")
    run_driver(command, "capture", capture_log, driver_timeout)
    return seal_room(library, directory, width, height, before=before)


def seal_room(library, directory, width, height, *, before=None):
    expected = padded_layout(width, height)
    target = directory / "session.json"
    require(not target.exists(), "session.json already exists")

    entries = room_entries(directory)
    snapshots = [directory / row["snapshot"] for row in entries]
    batch, initial, frame, counts, events = (directory / name for name in ROOM_INPUTS)
    summary = check_room(batch, initial, frame, directory, entries, expected)
    manifest = session_manifest(library, batch, initial, frame, snapshots[0], counts, events,
                                post_fetch=snapshots[1] if len(entries) == 2 else None)

    if before is not None:
        for key, value in before.items():
            require(manifest[key] == value, f"capture mismatch: {key}")

    # Link a complete file under its final name. A concurrent writer cannot be replaced.
    temp = NamedTemporaryFile("w", dir=directory, encoding="utf-8", delete=False)
    try:
        with temp:
            print(dump(manifest), file=temp)
            temp.flush()
            os.fsync(temp.fileno())
        os.link(temp.name, target)
    finally:
        Path(temp.name).unlink()
    return dict(status="sealed", format=manifest["format"], recording=summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path, help="simulation library used for this capture")
    parser.add_argument("directory", type=Path, help="completed directory or new destination with --capture")
    parser.add_argument("width", type=int, help="interior width")
    parser.add_argument("height", type=int, help="interior height")
    parser.add_argument("--capture", nargs=3, type=Path, metavar=("BATCH", "INITIAL", "FRAME"),
                        help="fingerprint inputs, run the reference driver and seal its recording")
    parser.add_argument("--preflight", type=Path, metavar="JSON",
                        help="check selected library against a local preflight --interfaces report")
    parser.add_argument("--expected-library-sha256", metavar="HASH",
                        help="check the selected library against preflight before starting capture")
    parser.add_argument("--driver", help="capture executable (default oni-reference-init)")
    parser.add_argument("--capture-log", type=Path, help="save private native output to a new file")
    parser.add_argument("--driver-timeout", type=float, metavar="SECONDS",
                        help="limit each driver invocation (default unlimited)")
    parser.add_argument("--post-fetch-snapshot", action="store_true",
                        help="capture a second snapshot only at a known safe backend boundary")
    parser.add_argument("--replay-output", type=Path, metavar="NEW",
                        help="after capture and sealing, replay twice into a separate new directory")
    parser.add_argument("--save-tool", help="snapshot comparator for replay (default oni-save)")
    parser.add_argument("--require-load-match", action="store_true",
                        help="require replay and compare initial cell arrays with each pre-Start snapshot")
    parser.add_argument("--require-processed", action="store_true",
                        help="require a positive processed-frame count in every run")
    parser.add_argument("--require-interior-change", action="store_true",
                        help="require interior changes in each double snapshot")
    args = parser.parse_args()
    if args.replay_output is not None:
        require(args.capture, "--replay-output requires --capture")
        require(not args.require_interior_change or args.post_fetch_snapshot,
                "--require-interior-change requires --post-fetch-snapshot")
        output = args.replay_output.resolve()
        capture = args.directory.resolve()
        require(not os.path.lexists(args.replay_output) and args.replay_output.parent.is_dir(),
                "replay requires a new directory under an existing parent")
        require(output != capture and output not in capture.parents and capture not in output.parents,
                "capture and replay directories must be separate")
        require(args.capture_log is None or args.capture_log.resolve() != output,
                "capture log must differ from replay output")
    else:
        require(args.save_tool is None and not args.require_processed and not args.require_interior_change
                and not args.require_load_match,
                "replay options require --replay-output")
    if args.capture:
        library = args.library.resolve(strict=True)
        driver = args.driver or "oni-reference-init"
        result = capture_and_seal(library, args.directory, args.width, args.height,
                                  args.capture, driver,
                                  args.post_fetch_snapshot, driver_timeout=args.driver_timeout,
                                  capture_log=args.capture_log,
                                  expected_library_sha256=args.expected_library_sha256,
                                  preflight=args.preflight)
        if args.replay_output is not None and result["status"] == "sealed":
            replay = replay_room(library, args.replay_output, driver, args.save_tool or "oni-save",
                                 room=(args.directory, args.width, args.height),
                                 recorded_library_sha256=args.expected_library_sha256,
                                 post_fetch=args.post_fetch_snapshot, driver_timeout=args.driver_timeout,
                                 require_load_match=args.require_load_match,
                                 require_processed=args.require_processed,
                                 require_interior_change=args.require_interior_change)
            result = dict(status=replay["status"], capture=result, replay=replay)
    else:
        require(args.driver is None and args.driver_timeout is None and not args.post_fetch_snapshot
                and args.capture_log is None and args.expected_library_sha256 is None and args.preflight is None,
                "driver options require --capture")
        result = seal_room(args.library, args.directory, args.width, args.height)
    print(dump(result))
    return {"sealed": 0, "equal": 0, "different": 1, "inconclusive": 3}[result["status"]]


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(dump(dict(status="error", detail=str(error))), file=sys.stderr)
        sys.exit(2)
