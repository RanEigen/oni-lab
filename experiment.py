"""Bind M2 replay inputs to a portable, role-specific fingerprint manifest."""
import argparse
import hashlib
import subprocess
import json
import struct
import sys
from pathlib import Path

from oni_lab import digest, dump, frames, require, unique
from preflight import inspect


def installation_context(game_dir, save):
    report = inspect(game_dir, save)
    require(not report["missing"], "missing: " + ", ".join(report["missing"]))
    return {
        "build": {
            "steam_build_id": report.get("steam_build_id"),
            "managed_sha256": report["managed_assembly"]["sha256"],
            "simulation_libraries": {lib["relative_path"]: lib["sha256"]
                                     for lib in report["simulation_libraries"]},
        },
        "initial_save": report["initial_save"]["sha256"],
    }


def context_hex(context):
    build = hashlib.sha256(dump(context["build"]).encode("utf8")).hexdigest()
    return build + context["initial_save"]


def fingerprint(game_dir, save, trace, reference):
    context = installation_context(game_dir, save)
    trace_hash = digest(trace)
    with trace.open("rb") as stream:
        magic = stream.read(8)
        if magic == b"ONISESS4":
            expected = context_hex(context).encode("ascii")
            actual = stream.read(128)
            require(len(actual) == 128, "truncated initialization fingerprints")
            require(actual[:64] == expected[:64], "recorded build differs")
            require(actual[64:] == expected[64:], "recorded initial_save differs")
    require(magic in (b"ONITEST1", b"ONISESS1", b"ONISESS2", b"ONISESS3", b"ONISESS4"),
            "unsupported session format")
    rows = frames(reference)
    header = next(rows)
    require(header["source"] == "synthetic", "synthetic trace requires synthetic reference")
    require(header["format"] == "oni-grid-v2", "expected publication snapshots")
    require(header["input_sha256"] == trace_hash, "reference input hash differs from trace")
    count = sum(1 for _ in rows)
    return {
        "format": "oni-experiment-v1",
        "source": header["source"],
        **context,
        "trace": trace_hash,
        "reference": digest(reference),
        "publications": count,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("create", "verify", "record-demo"):
        p = sub.add_parser(name)
        if name == "verify":
            p.add_argument("manifest", type=Path)
        flags = ["game-dir", "save"]
        if name == "record-demo":
            p.add_argument("--tool", default="oni-trace")
        else:
            flags.extend(["trace", "reference"])
        for flag in flags:
            p.add_argument("--" + flag, type=Path, required=True)
    args = parser.parse_args()
    if args.command == "record-demo":
        context = installation_context(args.game_dir, args.save)
        subprocess.run([args.tool, "context-demo", context_hex(context)], check=True)
        return 0
    current = fingerprint(args.game_dir, args.save, args.trace, args.reference)
    if args.command == "create":
        print(dump(current))
        return 0
    expected = json.loads(args.manifest.read_text(encoding="utf8"), object_pairs_hook=unique)
    require(isinstance(expected, dict) and expected.keys() == current.keys()
            and expected["format"] == current["format"], "invalid experiment manifest")
    changes = sorted(key for key in current if dump(expected[key]) != dump(current[key]))
    print(dump(dict(status="different" if changes else "verified", changed=changes,
                    source=current["source"])))
    return int(bool(changes))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, TypeError, struct.error, subprocess.CalledProcessError) as error:
        print(dump(dict(status="error", detail=str(error))), file=sys.stderr)
        sys.exit(2)
