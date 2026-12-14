"""Package a synthetic grid experiment and compare its replay with a supplied reference."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from init_pack import cell_input_hash, file_identity, inspect_member, snapshot, verify
from oni_lab import diff, dump, frames, require, unique

MEMBERS = ("init.zip", "cells.session", "reference.jsonl")


def check_inputs(work):
    init = verify(work / "init.zip")
    operations = work / "cells.session"
    with operations.open("rb") as stream:
        require(stream.read(8) in (b"ONICELL1", b"ONICELL2"), "unsupported cell session")
    rows = frames(work / "reference.jsonl")
    header = next(rows)
    require(header["source"] == "synthetic" and header["format"] == "oni-grid-v2"
            and header["case"] == "local-temperature-replay", "expected synthetic cell reference")
    require(header["input_sha256"] == cell_input_hash(init, operations),
            "reference input hash differs")
    for _ in rows:
        pass


def create(output, init, session, reference):
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        work = Path(directory)
        for name, path in zip(MEMBERS, (init, session, reference)):
            shutil.copyfile(path, work / name)
        check_inputs(work)
        entries = {name: file_identity(work / name) for name in MEMBERS}
        pack = work / "experiment.zip"
        with ZipFile(pack, "w") as archive:
            for name in MEMBERS:
                archive.write(work / name, name)
            archive.writestr("manifest.json", dump({"format": "oni-cell-pack-v1", "members": entries}))
        os.link(pack, output)
    return {"created": str(output)}


def compare(pack, tool):
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        with ZipFile(pack) as archive:
            require(sorted(archive.namelist()) == sorted((*MEMBERS, "manifest.json")),
                    "invalid or duplicate experiment members")
            info = archive.getinfo("manifest.json")
            require(info.compress_type == ZIP_STORED and info.file_size <= 4096, "invalid manifest")
            manifest = json.loads(archive.read(info), object_pairs_hook=unique)
            entries = {}
            for name in MEMBERS:
                with (work / name).open("wb") as stream:
                    entries[name], _ = inspect_member(archive, name, 0, stream)
            require(dump(manifest) == dump({"format": "oni-cell-pack-v1", "members": entries}),
                    "experiment fingerprint or length differs")
        check_inputs(work)
        result = work / "replayed.jsonl"
        snapshot(work / "init.zip", result, tool, work / "cells.session", session=True)
        return diff(work / "reference.jsonl", result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("create")
    p.add_argument("pack", type=Path)
    for name in ("init", "session", "reference"):
        p.add_argument("--" + name, required=True, type=Path)
    p = commands.add_parser("compare")
    p.add_argument("pack", type=Path)
    p.add_argument("--save-tool", default="oni-save")
    args = parser.parse_args()
    result = (compare(args.pack, args.save_tool) if args.command == "compare" else
              create(args.pack, args.init, args.session, args.reference))
    print(dump(result))
    return int(result.get("status") == "different")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, BadZipFile, subprocess.CalledProcessError) as error:
        print(dump({"status": "error", "detail": str(error)}), file=sys.stderr)
        sys.exit(2)
