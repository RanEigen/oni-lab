"""Compare independent allocation and frame replays under the Rust reference profile."""
import argparse
import hashlib
import json
import math
import os
from contextlib import nullcontext
from itertools import zip_longest
import re
import shutil
from pathlib import Path
import stat
import struct
import subprocess
import sys
import zlib

from oni_lab import diff_snapshots, digest, dump, integer, keys, require, snapshot_index, unique
from preflight import match_imports


def probe_counts(directory):
    path = directory / "frame-probe.json"
    report = json.loads(path.read_text(), object_pairs_hook=unique)
    keys(report, "submitted_frames num_frames_processed")
    require(integer(report["submitted_frames"]) and report["submitted_frames"] == 1,
            f"{path}: expected one submitted frame")
    counts = report["num_frames_processed"]
    require(isinstance(counts, list) and len(counts) == 2 and
            all(integer(n) and 0 <= n <= 0x7fffffff for n in counts),
            f"{path}: expected two nonnegative i32 counters")
    return counts


def compare_probes(first, repeat):
    return compare_counts(probe_counts(first), probe_counts(repeat))


def compare_counts(expected, actual):
    for fetch, (a, b) in enumerate(zip(expected, actual), 1):
        if a != b:
            return dict(status="different", fetch=fetch, expected=a, actual=b)
    return dict(status="equal", num_frames_processed=actual)


def solid_batches(directory):
    path = directory / "solid-events.json"
    batches = json.loads(path.read_text(), object_pairs_hook=unique)
    require(isinstance(batches, list) and len(batches) == 2, f"{path}: expected two fetches")
    for fetch, batch in enumerate(batches, 1):
        require(isinstance(batch, list), f"{path}: invalid batch at fetch {fetch}")
        for event in batch:
            keys(event, "cell_idx solid")
            require(all(integer(v) and -(2**31) <= v < 2**31 for v in event.values()),
                    f"{path}: invalid SolidInfo at fetch {fetch}")
    return batches


def compare_solid_events(first, repeat):
    expected, actual = solid_batches(first), solid_batches(repeat)
    for fetch, (left, right) in enumerate(zip(expected, actual), 1):
        for position, (a, b) in enumerate(zip_longest(left, right), 1):
            if a != b:
                return dict(status="different", fetch=fetch, position=position, expected=a, actual=b)
    return dict(status="equal", events_per_fetch=[len(batch) for batch in expected])


SESSION_FIELDS = ("library_sha256", "batch_sha256", "initial_sha256", "frame_sha256",
                  "recorded_snapshot_sha256", "counts_sha256", "events_sha256")


POST_FIELD = "post_fetch_sha256"


def room_input_sha256(fields):
    """Identify the three ordered, pointer-free inputs independently of observations and backend."""
    keys = ("batch_sha256", "initial_sha256", "frame_sha256")
    payload = b"".join(bytes.fromhex(fields[key]) for key in keys)
    return hashlib.sha256(b"oni-room-input-v1\0" + payload).hexdigest()


def input_mismatch(expected, fields):
    require(re.fullmatch(r"[0-9a-fA-F]{64}", expected), "expected a 64-digit hexadecimal input SHA-256")
    actual = room_input_sha256(fields)
    if actual != expected.lower():
        return dict(status="different", check="input_sha256", expected=expected.lower(), actual=actual)
    return None


def session_manifest(library, batch, initial, frame, snapshot, counts, events, *, post_fetch=None):
    """Call at capture completion, before moving any files off the recorder."""
    files = (library, batch, initial, frame, snapshot, counts, events)
    hashes = {key: digest(Path(path)) for key, path in zip(SESSION_FIELDS, files, strict=True)}
    if post_fetch is not None:
        hashes[POST_FIELD] = digest(Path(post_fetch))
        return dict(format="oni-room-v2", **hashes)
    return dict(format="oni-room-v1", **hashes)


def read_session(path, post_fetch=False):
    manifest = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    fields = SESSION_FIELDS + ((POST_FIELD,) if post_fetch else ())
    keys(manifest, "format " + " ".join(fields))
    require(manifest["format"] == ("oni-room-v2" if post_fetch else "oni-room-v1"),
            "unsupported recorded session format")
    for key in fields:
        value = manifest[key]
        require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value),
                f"invalid recorded session fingerprint: {key}")
    return manifest


def message_records(path, kind, stride):
    """Return the count and final record of one validated pointer-free ONIMSG01 frame."""
    with path.open("rb") as stream:
        header = stream.read(20)
        require(len(header) == 20, f"{path.name}: truncated message")
        magic, message, refs, size = struct.unpack("<8sIII", header)
        require(magic == b"ONIMSG01" and message == kind and refs == 0,
                f"{path.name}: unexpected message header")
        require(0 < size <= 64 * 1024**2 and size % stride == 0,
                f"{path.name}: invalid payload length")
        crc = zlib.crc32(header[8:])
        remaining = size
        last = b""
        while remaining:
            chunk = stream.read(min(remaining, 65536))
            require(chunk, f"{path.name}: truncated payload")
            last = chunk[-stride:] if len(chunk) >= stride else (last + chunk)[-stride:]
            remaining -= len(chunk)
            crc = zlib.crc32(chunk, crc)
        require(stream.read(5) == struct.pack("<I", crc),
                f"{path.name}: invalid checksum or trailing bytes")
    return size // stride, last


def grid_header(path):
    with path.open("rb") as stream:
        header = stream.read(29)
    require(len(header) == 29, f"{path.name}: truncated grid")
    magic, version, width, height, x, y = struct.unpack_from("<8sIIIii", header)
    require(magic == b"SIMSAVE\0" and version == 15, f"{path.name}: expected SIMSAVE v15")
    return dict(width=width, height=height, bytes=path.stat().st_size), (x, y)


ROOM_INPUTS = ("allocation.onimsg", "initial.simsave", "frame.onimsg", "frame-probe.json", "solid-events.json")


ROOM_EXPORTS = {"SIM_Initialize", "SIM_Shutdown", "SIM_HandleMessages",
                "SIM_HandleMessage", "SIM_BeginSave", "SIM_EndSave"}


def check_preflight(path, fingerprint, managed_assembly=None):
    """Only use report metadata. Never open a library path supplied by the report."""
    try:
        report = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    except (ValueError, OSError, RecursionError):
        raise ValueError("cannot read valid preflight JSON") from None
    require(isinstance(report, dict), "expected preflight object")
    if managed_assembly is not None:
        artifact = report.get("managed_assembly")
        require(isinstance(artifact, dict) and integer(artifact.get("bytes"))
                and isinstance(artifact.get("sha256"), str),
                "expected managed assembly size and fingerprint in preflight")
        try:
            require(managed_assembly.is_file(), "expected a managed assembly file")
            require(managed_assembly.stat().st_size == artifact["bytes"]
                    and digest(managed_assembly) == artifact["sha256"],
                    "managed assembly differs from preflight")
        except OSError:
            raise ValueError("cannot read managed assembly") from None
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
    summary = dict(import_rows=len(matches), driver_exports=len(ROOM_EXPORTS),
                   callback_return=report.get("reference_callback_return", "not_checked"))
    if managed_assembly is not None:
        summary["managed_assembly"] = "matches"
    return summary


def library_difference(expected, actual):
    require(re.fullmatch(r"[0-9a-fA-F]{64}", expected),
            "expected a 64-digit hexadecimal library SHA-256")
    if actual != expected.lower():
        return dict(status="different", check="library_sha256",
                    expected=expected.lower(), actual=actual)
    return None


def check_replay_file(path):
    require(not path.parent.is_symlink(), "linked replay directory")
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
            f"expected independent replay file: {path.parent.name}/{path.name}")


def room_entries(directory):
    """Validate a quiescent RoomRecorder directory before sealing or staging it."""
    def member(name):
        path = directory / name
        require(not path.is_symlink() and path.is_file(), f"expected regular capture file: {name}")
        return path

    entries = snapshot_index(member("index.json"))
    require([row["step"] for row in entries] in ([0], [0, 1]), "unexpected publication steps")
    names = [f"{i}.simsave" for i in range(1, len(entries) + 1)]
    require([row["snapshot"] for row in entries] == names, "unexpected RoomRecorder snapshot name")
    require({p.name for p in directory.glob("*.simsave")} == {"initial.simsave", *names},
            "snapshot files disagree with index")
    for name in (*names, *ROOM_INPUTS):
        member(name)
    return entries


def frame_grid_change(before, after, tool):
    """Compare aligned cell arrays, excluding the SIMSAVE options byte."""
    layout, origin = grid_header(before)
    shape, start = grid_header(after)
    if layout != shape or origin != start:
        return dict(status="unaligned", reason="dimensions" if layout != shape else "origin")
    result = subprocess.run([tool, "grid-diff", before, after], capture_output=True, text=True)
    require(result.returncode in (0, 1), f"frame grid comparison failed: {result.stderr.strip()}")
    change = json.loads(result.stdout, object_pairs_hook=unique)
    require(isinstance(change, dict) and change.get("status") == ("different" if result.returncode else "equal")
            and change.get("cells") == layout["width"] * layout["height"]
            and integer(change.get("affected_cells"))
            and 0 <= change["affected_cells"] <= change["cells"]
            and bool(change["affected_cells"]) == bool(result.returncode),
            "inconsistent grid-diff output")
    return change


def padded_layout(width, height):
    require(width > 0 and height > 0, "expected positive interior dimensions")
    return dict(width=width + 2, height=height + 2, bytes=29 + 36 * (width + 2) * (height + 2))


def check_room_inputs(batch, initial, frame, expected):
    allocations, last = message_records(batch, 1092408308, 10)
    width, height = struct.unpack_from("<ii", last)
    require((width + 2, height + 2) == (expected["width"], expected["height"]),
            f"final AllocateCells dimensions {width}x{height} do not match room interior")
    regions, _ = message_records(frame, 3519640899, 28)
    layout, origin = grid_header(initial)
    require(layout == expected and layout["bytes"] <= 512 * 1024**2,
            "initial grid does not match padded room layout or exceeds size limit")
    return allocations, regions, origin


def check_room(batch, initial, frame, baseline, staged, expected):
    allocations, regions, origin = check_room_inputs(batch, initial, frame, expected)
    for row in staged:
        snapshot = baseline / row["snapshot"]
        shape, start = grid_header(snapshot)
        require(shape == expected, f"{snapshot.name}: inconsistent grid layout")
        require(start == origin, f"{snapshot.name}: inconsistent grid origin")
    probe_counts(baseline)
    events = solid_batches(baseline)
    return dict(allocation_records=allocations, frame_regions=regions, publications=len(staged),
                events_per_fetch=[len(batch) for batch in events])


def check_driver_timeout(seconds):
    require(seconds is None or (math.isfinite(seconds) and seconds > 0),
            "--driver-timeout must be finite and positive")


def driver_log(path):
    if path is None:
        return nullcontext(subprocess.DEVNULL)
    try:
        return open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600))
    except OSError as error:
        raise ValueError(f"cannot create driver log (errno {error.errno})") from None


def run_driver(command, stage, log_path, timeout):
    # Neither native diagnostics nor the command line belong in the JSON summary.
    with driver_log(log_path) as log:
        try:
            subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ValueError(f"{stage} driver timed out after {timeout:g} seconds") from None
        except subprocess.CalledProcessError as error:
            code = error.returncode
            reason = f"terminated by signal {-code}" if code < 0 else f"exited with code {code}"
            raise ValueError(f"{stage} driver {reason}") from None
        except OSError as error:
            raise ValueError(f"{stage} driver failed to start (errno {error.errno})") from None


def run(library, output, driver, save_tool, probe_inputs=None, solid_events=False, allocation=None,
        recorded_index=None, recorded_probe=None, recorded_library_sha256=None, recorded_session=None,
        post_fetch=False, verify_only=False, room=None, require_processed=False, require_interior_change=False,
        driver_timeout=None, require_load_match=False, preflight=None, managed_assembly=None,
        expected_input_sha256=None):
    check_driver_timeout(driver_timeout)
    require(managed_assembly is None or preflight is not None, "--managed-assembly requires --preflight")
    require(not verify_only or driver_timeout is None, "--driver-timeout requires a live replay")
    if room is not None:
        require(not any((allocation, probe_inputs, recorded_index, recorded_probe, recorded_session)),
                "--room cannot be combined with separate recording paths")
        directory, width_arg, height_arg = room
        directory = Path(directory)
        recorded_session = directory / "session.json"
        require(recorded_session.is_file() and not recorded_session.is_symlink(),
                "expected regular capture file: session.json")
        room_index = room_entries(directory)
        if len(room_index) == 2 and not post_fetch:
            require(verify_only, "replaying a two-snapshot room requires --post-fetch-snapshot")
            post_fetch = True
        allocation = (directory / "allocation.onimsg", width_arg, height_arg)
        probe_inputs = (directory / "initial.simsave", directory / "frame.onimsg")
        recorded_index = directory / "index.json"
        recorded_probe = directory
        solid_events = True
    source = Path(__file__).resolve().parent / "examples/allocate-4x4.onimsg"
    width, height = 4, 4
    case = "allocate-4x4"
    provenance = "synthetic"
    if allocation:
        source, width_arg, height_arg = allocation
        width, height = int(width_arg), int(height_arg)
        case = "caller-allocation"
        provenance = "caller-supplied allocation"
    expected = padded_layout(width, height)
    require(not solid_events or probe_inputs, "--solid-events requires --probe INITIAL FRAME")
    require(recorded_probe is None or probe_inputs, "--recorded-probe requires --probe INITIAL FRAME")
    require(not post_fetch or recorded_session is not None, "post-fetch snapshot requires --recorded-session")
    require(not verify_only or recorded_session is not None, "--verify-only requires --recorded-session")
    require(not require_load_match or (recorded_session is not None and not verify_only),
            "--require-load-match requires a live recorded session replay")
    require(not require_processed or (probe_inputs and not verify_only),
            "--require-processed requires a live --probe or --room replay")
    require(not require_interior_change or (post_fetch and not verify_only),
            "--require-interior-change requires a live --post-fetch-snapshot replay")
    steps = [0, 1] if post_fetch else [0]
    if recorded_session is not None:
        require(all((allocation, probe_inputs, recorded_index, recorded_probe, solid_events)),
                "--recorded-session requires --allocation, --probe, --recorded-index, "
                "--recorded-probe and --solid-events")
        manifest = read_session(recorded_session, post_fetch)
        if recorded_library_sha256 is not None:
            require(recorded_library_sha256.lower() == manifest["library_sha256"],
                    "conflicting recorded library fingerprints")
        recorded_library_sha256 = manifest["library_sha256"]
    if expected_input_sha256 is not None:
        require(recorded_session is not None, "--expected-input-sha256 requires a recorded session")
        if difference := input_mismatch(expected_input_sha256, manifest):
            return difference
    library = Path(library).resolve(strict=True)
    library_hash = digest(library)
    if recorded_library_sha256 is not None:
        if difference := library_difference(recorded_library_sha256, library_hash):
            return difference
        recorded_library_sha256 = library_hash
    if preflight is not None:
        require(recorded_session is not None, "--preflight requires --room or --recorded-session")
        interface_summary = check_preflight(preflight, library_hash, managed_assembly)
    output.mkdir()
    batch = output / "allocation.onimsg"
    shutil.copyfile(source, batch)
    report = {"case": case, "input_source": provenance,
              "library_sha256": library_hash, "batch_sha256": digest(batch)}
    if preflight is not None:
        report["preflight"] = interface_summary
    if recorded_library_sha256 is not None:
        report["recorded_library_sha256"] = recorded_library_sha256
    # Preserve the original expectations while the two drivers run.
    observation_hashes = {}
    baseline = output / "recorded"
    if recorded_index is not None or recorded_probe is not None:
        baseline.mkdir()
    if recorded_probe is not None:
        names = ["frame-probe.json"]
        if solid_events:
            names.append("solid-events.json")
        for name in names:
            shutil.copyfile(recorded_probe / name, baseline / name)
        report["recorded_probe_sha256"] = {name: digest(baseline / name) for name in names}
        for name, fingerprint in report["recorded_probe_sha256"].items():
            observation_hashes[baseline / name] = fingerprint
    if recorded_index is not None:
        entries = room_index if room is not None else snapshot_index(recorded_index)
        require([row["step"] for row in entries] == steps, "unexpected recorded publication steps")
        staged = []
        for row, field in zip(entries, ("recorded_snapshot_sha256", POST_FIELD)):
            snapshot = baseline / f"{row['publication']}.simsave"
            shutil.copyfile(recorded_index.parent / row["snapshot"], snapshot)
            staged.append(dict(row, snapshot=snapshot.name))
            report[field] = digest(snapshot)
            observation_hashes[snapshot] = report[field]
        baseline_index = baseline / "index.json"
        baseline_index.write_text(dump(staged) + "\n")
        observation_hashes[baseline_index] = digest(baseline_index)
    extra = []
    if probe_inputs:
        initial, frame = output / "initial.simsave", output / "frame.onimsg"
        for source, destination in zip(probe_inputs, (initial, frame)):
            shutil.copyfile(source, destination)
        mode = "--probe-solid-events" if solid_events else "--probe-frame"
        if post_fetch:
            mode = "--probe-solid-snapshot"
        extra = ["--load", initial, "--start", mode, frame]
        report.update(case=case + "-frame-probe", initial_sha256=digest(initial),
                      frame_sha256=digest(frame), input_source=("caller-supplied allocation, load and frame"
                      if allocation else "caller-supplied load and frame; synthetic allocation"))
    if recorded_session is not None:
        # Check the staged bytes the driver and comparisons will actually use.
        probes = report["recorded_probe_sha256"]
        actual = dict(report, counts_sha256=probes["frame-probe.json"],
                      events_sha256=probes["solid-events.json"])
        for key in SESSION_FIELDS + ((POST_FIELD,) if post_fetch else ()):
            if actual[key] != manifest[key]:
                return dict(status="different", check=key, expected=manifest[key], actual=actual[key])
        report["recording"] = check_room(batch, initial, frame, baseline, staged, expected)
        report["verified_session"] = manifest
        report["input_sha256"] = room_input_sha256(actual)
        if verify_only:
            return dict(report, status="verified", replayed=False)
    # Compare each boundary with the original digests, never with a fresh baseline.
    inputs = {"library_sha256": library, "batch_sha256": batch}
    if probe_inputs:
        inputs.update(initial_sha256=initial, frame_sha256=frame)

    def input_difference(name, boundary):
        for key, path in inputs.items():
            current = digest(path)
            if current != report[key]:
                return dict(status="different", run=name, boundary=boundary, check=key,
                            expected=report[key], actual=current)
        return None

    layout_mismatches = []
    pairs = {}
    if post_fetch:
        pairs["recorded"] = [baseline / row["snapshot"] for row in staged]
    for name in ("first", "repeat"):
        if difference := input_difference(name, "before"):
            return difference
        directory = output / name
        run_driver([driver, library, batch, directory, *extra], name, output / f"{name}.log", driver_timeout)
        if difference := input_difference(name, "after"):
            return difference
        index = directory / "index.json"
        check_replay_file(index)
        entries = snapshot_index(index)
        require([row["step"] for row in entries] == steps, "unexpected replay publication steps")
        observations = [index]
        if probe_inputs:
            observations.append(directory / "frame-probe.json")
            if solid_events:
                observations.append(directory / "solid-events.json")
        for row in entries:
            require(row["snapshot"] == f"{row['publication']}.simsave",
                    "unexpected replay snapshot name")
            observations.append(directory / row["snapshot"])
        for path in observations[1:]:
            check_replay_file(path)
        for row in entries:
            path = directory / row["snapshot"]
            layout, _ = grid_header(path)
            if layout != expected:
                width_out, height_out = layout["width"], layout["height"]
                require(width_out and height_out and
                        layout["bytes"] == 29 + 36 * width_out * height_out <= 512 * 1024**2,
                        f"{name}: invalid replay grid at publication {row['publication']}")
                layout_mismatches.append(dict(run=name, publication=row["publication"], step=row["step"],
                                              expected=expected, actual=layout))
        if post_fetch:
            pairs[name] = [directory / row["snapshot"] for row in entries]
        if name == "first":
            for path in observations:
                observation_hashes[path] = digest(path)

    for path, original in observation_hashes.items():
        # The second driver may have replaced an earlier file with a link
        # to identical bytes. A digest alone cannot detect that substitution.
        check_replay_file(path)
        current = digest(path)
        if current != original:
            return dict(status="different", check="observation_sha256", source=path.parent.name,
                        file=path.name, expected=original, actual=current)
    if layout_mismatches:
        # Retain the first mismatch for existing consumers, even when both
        # replays agree with one another on the same unexpected dimensions.
        report.update(status="different", layout_mismatches=layout_mismatches, **layout_mismatches[0])
    else:
        report.update(layout=expected, status="equal")

    # Keep the original top-level fields for first vs repeat. A grid mismatch
    # must not hide independent counter or event differences in any pair.
    first, repeat = output / "first", output / "repeat"
    if probe_inputs:
        sources = [first, repeat]
        if recorded_probe is not None:
            sources.insert(0, baseline)
        counts = {path: probe_counts(path) for path in sources}
        report["positive_frame_count"] = {path.name: any(values) for path, values in counts.items()}
    for name, left, right in ((None, first, repeat), ("first", baseline, first),
                              ("repeat", baseline, repeat)):
        if name is None or recorded_index is not None:
            grid = diff_snapshots(left / "index.json", right / "index.json", save_tool)
            report["comparison" if name is None else f"recorded_vs_{name}"] = grid
            if grid["status"] == "different":
                report["status"] = "different"
        if (name is None and probe_inputs) or (name is not None and recorded_probe is not None):
            observations = {"frame_probe": compare_counts(counts[left], counts[right])}
            if solid_events:
                observations["solid_events"] = compare_solid_events(left, right)
            if name is None:
                report.update(observations)
            else:
                report[f"recorded_probe_vs_{name}"] = observations
            if any(check["status"] == "different" for check in observations.values()):
                report["status"] = "different"
    if require_load_match:
        # All runs may agree on the same change introduced before Start.
        changes = {path.name: frame_grid_change(initial, path / "1.simsave", save_tool)
                   for path in (baseline, first, repeat)}
        report["load_grid_changes"] = changes
        if report["status"] == "equal" and any(c["status"] != "equal" for c in changes.values()):
            report.update(status="different", check="load_grid_changes")
    if post_fetch:
        # A change within a run is independent of agreement between runs.
        report["frame_grid_changes"] = {
            name: frame_grid_change(before, after, save_tool) for name, (before, after) in pairs.items()
        }
    if require_processed and report["status"] == "equal" and not all(report["positive_frame_count"].values()):
        report.update(status="inconclusive", check="no_positive_frame_count")
    if require_interior_change and report["status"] == "equal":
        for change in report["frame_grid_changes"].values():
            interior = change.get("interior")
            require(isinstance(interior, dict) and interior.get("cells") == width * height
                    and integer(interior.get("affected_cells"))
                    and 0 <= interior["affected_cells"] <= min(width * height, change["affected_cells"]),
                    "expected interior grid counts from oni-save")
            if not interior["affected_cells"]:
                report.update(status="inconclusive", check="no_interior_change")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--driver", default="oni-reference-init")
    parser.add_argument("--driver-timeout", type=float, metavar="SECONDS",
                        help="limit each replay driver separately (default unlimited)")
    parser.add_argument("--save-tool", default="oni-save")
    parser.add_argument("--room", nargs=3, metavar=("DIRECTORY", "WIDTH", "HEIGHT"),
                        help="use one sealed RoomRecorder directory and its expected interior dimensions")
    parser.add_argument("--allocation", nargs=3, metavar=("BATCH.onimsg", "WIDTH", "HEIGHT"),
                        help="replay this batch and check the expected unpadded room dimensions")
    parser.add_argument("--probe", nargs=2, type=Path, metavar=("INITIAL.simsave", "FRAME.onimsg"),
                        help="also replay Start and compare both PrepareGameData fetches")
    parser.add_argument("--solid-events", action="store_true",
                        help="compare ordered SolidInfo events for both probe fetches")
    parser.add_argument("--recorded-index", type=Path,
                        help="compare each replay with the recorded snapshot sequence")
    parser.add_argument("--recorded-probe", type=Path, metavar="DIRECTORY",
                        help="compare each replay with recorded frame counts and selected events")
    parser.add_argument("--expected-input-sha256", metavar="HASH",
                        help="require the combined allocation, initial grid and frame fingerprint")
    parser.add_argument("--managed-assembly", type=Path, metavar="DLL",
                        help="check the supplied assembly size and SHA-256 against --preflight")
    parser.add_argument("--preflight", type=Path, metavar="JSON",
                        help="check recorded session library against local preflight --interfaces metadata")
    parser.add_argument("--recorded-library-sha256", metavar="HASH",
                        help="require the fingerprint of the simulation library used for recording")
    parser.add_argument("--post-fetch-snapshot", action="store_true",
                        help="use v2 and save after both fetches (requires a safe backend boundary)")
    parser.add_argument("--require-load-match", action="store_true",
                        help="compare initial cell arrays with each pre-Start snapshot")
    parser.add_argument("--require-processed", action="store_true",
                        help="exit 3 if matching probes never report a positive processed-frame count")
    parser.add_argument("--require-interior-change", action="store_true",
                        help="exit 3 if matching double snapshots show no interior cell change")
    parser.add_argument("--verify-only", action="store_true",
                        help="stage and validate a recorded session without loading the library or running tools")
    parser.add_argument("--recorded-session", type=Path, metavar="MANIFEST",
                        help="verify recorded session fingerprints before launching the driver")
    args = parser.parse_args()
    report = run(args.library, args.output, args.driver, args.save_tool, args.probe, args.solid_events,
                 args.allocation, args.recorded_index, args.recorded_probe, args.recorded_library_sha256,
                 args.recorded_session, args.post_fetch_snapshot, args.verify_only, room=args.room,
                 require_processed=args.require_processed, require_interior_change=args.require_interior_change,
                 driver_timeout=args.driver_timeout, require_load_match=args.require_load_match,
                 preflight=args.preflight, managed_assembly=args.managed_assembly,
                 expected_input_sha256=args.expected_input_sha256)
    print(dump(report))
    return {"equal": 0, "verified": 0, "different": 1, "inconclusive": 3}[report["status"]]


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(dump({"status": "error", "detail": str(error)}), file=sys.stderr)
        sys.exit(2)
