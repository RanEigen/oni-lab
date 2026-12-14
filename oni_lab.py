"""Offline ONI experiment tools. Python 3.10+, standard library only."""
import argparse
import hashlib
import itertools
import json
import math
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, f"duplicate key: {key}")
        obj[key] = value
    return obj


def keys(obj, names):
    require(isinstance(obj, dict) and set(obj) == set(names.split()), f"expected fields: {names}")


def integer(n):
    return type(n) is int


def validate_value(value, kind):
    if kind == "int":
        return integer(value)
    if kind == "bool":
        return type(value) is bool
    if kind == "text":
        return isinstance(value, str)
    return kind == "f32bits" and isinstance(value, str) and re.fullmatch("[0-9a-f]{8}", value) is not None


def header_ok(h):
    keys(h, "format source build case input_sha256 backend fields worlds events")
    require(h["format"] in ("oni-grid-v1", "oni-grid-v2") and h["source"] in ("synthetic", "game"), "unsupported header")
    for key in ("backend", "case", "build"):
        require(isinstance(h[key], str) and h[key], f"missing {key}")
    require(isinstance(h["input_sha256"], str) and re.fullmatch("[0-9a-f]{64}", h["input_sha256"]), "bad input hash")
    require(isinstance(h["fields"], dict) and h["fields"], "missing field schema")
    for schema in [h["fields"], *h["events"].values()]:
        require(isinstance(schema, dict) and all(v in ("int", "f32bits", "text", "bool") for v in schema.values()), "invalid schema")
    require(isinstance(h["worlds"], dict) and h["worlds"], "missing worlds")
    for dims in h["worlds"].values():
        require(isinstance(dims, list) and len(dims) == 2 and all(integer(v) and v > 0 for v in dims), "invalid dimensions")


def frames(path):
    with path.open(encoding="utf8") as stream:
        count = 0
        for line_no, line in enumerate(stream, 1):
            try:
                obj = json.loads(line, object_pairs_hook=unique)
                if line_no == 1:
                    header_ok(obj)
                    h = obj
                else:
                    explicit_publications = h["format"] == "oni-grid-v2"
                    keys(obj, "publication step worlds events" if explicit_publications else "step worlds events")
                    require(integer(obj["step"]) and obj["step"] >= 0, "invalid step")
                    if explicit_publications:
                        publication = obj["publication"]
                        require(integer(publication) and publication == count + 1, "missing or unordered publication")
                        require(count == 0 or obj["step"] >= previous, "decreasing simulation step")
                    else:
                        require(count == 0 or obj["step"] == previous + 1, "missing or unordered step")
                    previous = obj["step"]
                    count += 1
                    require(obj["worlds"].keys() == h["worlds"].keys(), "world coverage mismatch")
                    for world, arrays in obj["worlds"].items():
                        require(arrays.keys() == h["fields"].keys(), "field coverage mismatch")
                        size = math.prod(h["worlds"][world])
                        for name, values in arrays.items():
                            require(isinstance(values, list) and len(values) == size and all(validate_value(v, h["fields"][name]) for v in values), f"invalid {world}.{name}")
                    require(isinstance(obj["events"], list), "invalid events")
                    for event in obj["events"]:
                        keys(event, "type payload")
                        schema = h["events"][event["type"]]
                        payload = event["payload"]
                        require(payload.keys() == schema.keys() and all(validate_value(payload[k], t) for k, t in schema.items()), "invalid event payload")
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise ValueError(f"{path}:{line_no}: {exc}") from exc
            yield obj
        require(count > 0, f"{path}: no simulation steps")


def diff(a, b):
    iter_a, iter_b = frames(a), frames(b)
    ha, hb = next(iter_a), next(iter_b)
    for key in ha.keys() - {"backend"}:
        require(ha[key] == hb[key], f"incompatible header: {key}")
    count = 0
    for left, right in itertools.zip_longest(iter_a, iter_b):
        if left is None or right is None:
            require(ha["format"] == "oni-grid-v2", "different trace lengths")
            missing = right is None
            first = left if missing else right
            remaining = iter_a if missing else iter_b
            # Consume the tail so counts are exact and malformed later frames still fail validation.
            longer = count + 1 + sum(1 for _ in remaining)
            return dict(status="different", reason="missing_publication" if missing else "extra_publication",
                        publication=first["publication"], step=first["step"],
                        expected_publications=longer if missing else count,
                        actual_publications=count if missing else longer)
        step = left["step"]
        location = {"step": step}
        if ha["format"] == "oni-grid-v2":
            location["publication"] = left["publication"]
            if step != right["step"]:
                return dict(status="different", publication=left["publication"], expected_step=step, actual_step=right["step"])
        else:
            require(step == right["step"], "unaligned simulation steps")
        count += 1
        for world, (width, _) in sorted(ha["worlds"].items()):
            for name in sorted(ha["fields"]):
                pairs = zip(left["worlds"][world][name], right["worlds"][world][name])
                for i, (x, y) in enumerate(pairs):
                    if x != y:
                        return dict(status="different", **location, world=world, x=i % width, y=i // width, field=name, expected=x, actual=y)
        for i, (x, y) in enumerate(itertools.zip_longest(left["events"], right["events"])):
            if x != y:
                return dict(status="different", **location, event_index=i, expected=x, actual=y)
    count_key = "publications" if ha["format"] == "oni-grid-v2" else "steps"
    return dict(status="equal", **{count_key: count}, source=ha["source"], case=ha["case"], fields=sorted(ha["fields"]), event_types=sorted(ha["events"]))


def snapshot_index(path):
    entries = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    require(isinstance(entries, list), f"{path}: expected publication list")
    previous_step = 0
    for publication, entry in enumerate(entries, 1):
        keys(entry, "publication step snapshot")
        require(integer(entry["publication"]) and entry["publication"] == publication,
                f"{path}: expected publication {publication}")
        step = entry["step"]
        require(integer(step) and step >= previous_step, f"{path}: invalid step at {publication}")
        name = entry["snapshot"]
        require(isinstance(name, str) and name and not Path(name).is_absolute(),
                f"{path}: expected relative snapshot path at {publication}")
        previous_step = step
    return entries


def diff_snapshots(reference, candidate, tool):
    expected, actual = snapshot_index(reference), snapshot_index(candidate)
    require(expected or actual, "both snapshot sequences are empty")
    for publication, (left, right) in enumerate(itertools.zip_longest(expected, actual), 1):
        if left is None or right is None:
            first = right if left is None else left
            return dict(status="different", publication=publication, step=first["step"],
                        reason="extra_publication" if left is None else "missing_publication",
                        expected_publications=len(expected), actual_publications=len(actual))
        if left["step"] != right["step"]:
            return dict(status="different", publication=publication, reason="step",
                        expected_step=left["step"], actual_step=right["step"])
        pair = [reference.parent / left["snapshot"], candidate.parent / right["snapshot"]]
        result = subprocess.run([tool, "snapshot-diff", *pair], capture_output=True, text=True)
        require(result.returncode in (0, 1), f"publication {publication}: {result.stderr.strip()}")
        report = json.loads(result.stdout)
        status = "different" if result.returncode else "equal"
        require(isinstance(report, dict) and report.get("sim_block") == status,
                f"publication {publication}: inconsistent snapshot-diff output")
        if result.returncode:
            return dict(status=status, publication=publication, step=left["step"], snapshot=report)
    return dict(status="equal", publications=len(expected))


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def export_snapshot(trace, output, tool):
    require(trace.resolve() != output.resolve(), "choose an output distinct from the input trace")
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        # Replay and fingerprint the same private copy even if the caller replaces the input.
        captured = Path(directory) / "input.trace"
        shutil.copyfile(trace, captured)
        with captured.open("rb") as stream:
            events = {"marker": {"value": "int"}} if stream.read(8) in (b"ONISESS3", b"ONISESS4") else {}
        header = dict(format="oni-grid-v2", source="synthetic", build="oni-trace-v1",
                      case="scalar-replay", input_sha256=digest(captured), backend="cpp",
                      fields={"state": "int"}, worlds={"main": [1, 1]}, events=events)
        snapshot = Path(directory) / "snapshot.jsonl"
        with snapshot.open("wb") as stream:
            stream.write((dump(header) + "\n").encode())
            stream.flush()
            subprocess.run([tool, "frames", captured], stdout=stream, check=True)
        snapshot.replace(output)
    return {"created": str(output)}


def demo(folder):
    folder.mkdir(parents=True, exist_ok=False)
    spec = folder / "input.json"
    spec.write_text(dump({"generator": "synthetic-v1", "size": [3, 2], "steps": 4}) + "\n")
    for mode in ("reference", "equal", "one-bit", "event-order"):
        header = dict(format="oni-grid-v1", source="synthetic", build="fixture-v1", case="grid-and-events", input_sha256=digest(spec), backend=mode, fields={"temperature": "f32bits", "element": "int"}, worlds={"main": [3, 2]}, events={"marker": {"cell": "int"}})
        with (folder / (mode + ".jsonl")).open("w") as f:
            print(dump(header), file=f)
            for step in range(4):
                temp = ["43960000"] * 6
                events = [{"type": "marker", "payload": {"cell": v}} for v in (1, 4)] if step == 2 else []
                if mode == "one-bit" and step == 2:
                    temp[4] = "43960001"
                if mode == "event-order":
                    events.reverse()
                print(dump(dict(step=step, worlds={"main": {"temperature": temp, "element": [1] * 6}}, events=events)), file=f)
    return {"created": str(folder)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo").add_argument("folder", type=Path)
    p = sub.add_parser("export-snapshot")
    p.add_argument("trace", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--tool", default="oni-trace")
    p = sub.add_parser("diff")
    for field in ("reference", "candidate"):
        p.add_argument(field, type=Path)
    p = sub.add_parser("diff-snapshots")
    p.add_argument("reference", type=Path)
    p.add_argument("candidate", type=Path)
    p.add_argument("--save-tool", default="oni-save")
    p = sub.add_parser("manifest")
    for field in ("build", "backend", "runtime"):
        p.add_argument("--" + field, required=True)
    p.add_argument("--threads", type=int)
    p.add_argument("files", nargs="+", type=Path)
    p = sub.add_parser("bench")
    p.add_argument("--runs", type=int, default=5)
    p.add_argument("--warmup", type=int, default=1)
    p.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.cmd == "demo":
        result = demo(args.folder)
    elif args.cmd == "export-snapshot":
        result = export_snapshot(args.trace, args.output, args.tool)
    elif args.cmd == "diff":
        result = diff(args.reference, args.candidate)
    elif args.cmd == "diff-snapshots":
        result = diff_snapshots(args.reference, args.candidate, args.save_tool)
    elif args.cmd == "manifest":
        require(args.threads is None or args.threads > 0, "threads must be positive")
        result = dict(build=args.build, backend=args.backend, runtime=args.runtime, threads=args.threads, host=platform.platform(), machine=platform.machine(), python=platform.python_version(), files=[{"path": str(p), "sha256": digest(p)} for p in args.files])
    else:
        cmd = args.command
        if cmd[:1] == ["--"]:
            cmd = cmd[1:]
        require(cmd and args.runs > 0 and args.warmup >= 0, "expected command, positive runs and nonnegative warmup")
        samples = []
        for i in range(args.warmup + args.runs):
            start = time.perf_counter_ns()
            subprocess.run(cmd, stdout=subprocess.DEVNULL, check=True)
            if i >= args.warmup:
                samples.append((time.perf_counter_ns() - start) / 1e6)
        result = dict(metric="process_wall_ms", command=cmd, cwd=os.getcwd(), warmup=args.warmup, samples=samples, median=statistics.median(samples), host=platform.platform())
    print(dump(result))
    return int(result.get("status") == "different")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(dump({"status": "error", "detail": str(error)}), file=sys.stderr)
        sys.exit(2)
