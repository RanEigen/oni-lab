"""Transport a context-bound synthetic session and its extracted SIMSAVE block."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from oni_lab import digest, dump, require, unique


def inspect_member(archive, name, prefix_size, copy_to=None):
    member = archive.getinfo(name)
    require(member.compress_type == ZIP_STORED, f"expected stored member: {name}")
    checksum = hashlib.sha256()
    with archive.open(member) as stream:
        prefix = stream.read(prefix_size)
        if copy_to is not None:
            copy_to.write(prefix)
        checksum.update(prefix)
        size = len(prefix)
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            if copy_to is not None:
                copy_to.write(chunk)
            checksum.update(chunk)
            size += len(chunk)
    return {"bytes": size, "sha256": checksum.hexdigest()}, prefix


def verify(path, block_output=None):
    with ZipFile(path) as archive:
        require(sorted(archive.namelist()) == ["init.json", "initial.simsave", "record.session"],
                "invalid or duplicate pack members")
        info = archive.getinfo("init.json")
        require(info.compress_type == ZIP_STORED and info.file_size <= 4096, "invalid pack metadata")
        manifest = json.loads(archive.read(info), object_pairs_hook=unique)
        session, header = inspect_member(archive, "record.session", 136)
        block, magic = inspect_member(archive, "initial.simsave", 8, block_output)
        require(len(header) == 136 and header[:8] == b"ONISESS4", "expected context-bound session")
        require(magic == b"SIMSAVE\0", "invalid initialization block")
        expected = metadata(session, block, header[72:136].decode("ascii"))
        require(dump(manifest) == dump(expected), "pack fingerprint or length differs")
        return expected


def metadata(session, block, save_hash):
    return {"format": "oni-init-pack-v1", "source": "synthetic", "session": session,
            "initial_save_sha256": save_hash, "initial_block": block}


def file_identity(path):
    return {"bytes": path.stat().st_size, "sha256": digest(path)}


def create(output, trace, save, trace_tool, save_tool):
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        work = Path(directory)
        session, start = work / "record.session", work / "start.sav"
        shutil.copyfile(trace, session)
        shutil.copyfile(save, start)
        with session.open("rb") as stream:
            header = stream.read(136)
        require(header[:8] == b"ONISESS4", "expected context-bound session")
        save_hash = digest(start)
        require(header[72:136] == save_hash.encode("ascii"), "recorded initial_save differs")
        subprocess.run([trace_tool, "replay", session], check=True, stdout=subprocess.DEVNULL)
        block = work / "initial.simsave"
        with block.open("wb") as stream:
            subprocess.run([save_tool, "extract-sim", start], stdout=stream, check=True)
        manifest = metadata(file_identity(session), file_identity(block), save_hash)
        pack = work / "pack.zip"
        with ZipFile(pack, "w") as archive:
            for item in (session, block):
                archive.write(item, item.name)
            archive.writestr("init.json", dump(manifest))
        verify(pack)
        os.link(pack, output)
        return manifest


def cell_input_hash(manifest, operations):
    identity = [manifest["session"]["sha256"], manifest["initial_block"]["sha256"], digest(operations)]
    return hashlib.sha256(dump(identity).encode("ascii")).hexdigest()


def snapshot(pack, output, save_tool, message=None, session=False):
    require(pack.resolve() != output.resolve(), "choose an output distinct from the pack")
    if message is not None:
        require(message.resolve() != output.resolve(), "choose an output distinct from the message")
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        work = Path(directory)
        block = work / "initial.simsave"
        with block.open("wb") as stream:
            manifest = verify(pack, stream)
        command = [save_tool, "initial-snapshot", block, manifest["session"]["sha256"]]
        if message is not None:
            captured = work / "local.message"
            shutil.copyfile(message, captured)
            input_hash = cell_input_hash(manifest, captured)
            command = [save_tool, "replay-cell-session" if session else "replay-cell", block, input_hash, captured]
        result = work / "snapshot.jsonl"
        with result.open("wb") as stream:
            subprocess.run(command, stdout=stream, check=True)
        result.replace(output)
    return {"created": str(output)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("create")
    p.add_argument("pack", type=Path)
    p.add_argument("--trace", type=Path, required=True)
    p.add_argument("--save", type=Path, required=True)
    p.add_argument("--trace-tool", default="oni-trace")
    p.add_argument("--save-tool", default="oni-save")
    sub.add_parser("verify").add_argument("pack", type=Path)
    for name in ("initial-snapshot", "replay-cell", "replay-cell-session"):
        p = sub.add_parser(name)
        p.add_argument("pack", type=Path)
        p.add_argument("output", type=Path)
        p.add_argument("--save-tool", default="oni-save")
        if name == "replay-cell":
            p.add_argument("--message", type=Path, required=True)
        if name == "replay-cell-session":
            p.add_argument("--session", type=Path, dest="message", required=True)
    args = parser.parse_args()
    if args.cmd in ("initial-snapshot", "replay-cell", "replay-cell-session"):
        print(dump(snapshot(args.pack, args.output, args.save_tool, getattr(args, "message", None),
                            args.cmd == "replay-cell-session")))
        return
    result = (verify(args.pack) if args.cmd == "verify" else
              create(args.pack, args.trace, args.save, args.trace_tool, args.save_tool))
    print(dump(result))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, BadZipFile, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
