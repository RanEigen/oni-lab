"""Create session.json once, at the end of a quiescent RoomRecorder capture."""
import argparse
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

from oni_lab import dump, require, snapshot_index
from reference_smoke import check_room, session_manifest


def seal_room(library, directory, width, height):
    require(width > 0 and height > 0, "expected positive interior dimensions")
    target = directory / "session.json"
    require(not target.exists(), "session.json already exists")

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
    snapshots = [member(name) for name in names]
    batch, initial, frame, counts, events = map(member, (
        "allocation.onimsg", "initial.simsave", "frame.onimsg", "frame-probe.json", "solid-events.json"))
    expected = dict(width=width + 2, height=height + 2, bytes=29 + 36 * (width + 2) * (height + 2))
    summary = check_room(batch, initial, frame, directory, entries, expected)
    manifest = session_manifest(library, batch, initial, frame, snapshots[0], counts, events,
                                post_fetch=snapshots[1] if len(entries) == 2 else None)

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
    parser.add_argument("directory", type=Path, help="completed RoomRecorder directory")
    parser.add_argument("width", type=int, help="interior width")
    parser.add_argument("height", type=int, help="interior height")
    args = parser.parse_args()
    print(dump(seal_room(args.library, args.directory, args.width, args.height)))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        print(dump(dict(status="error", detail=str(error))), file=sys.stderr)
        sys.exit(2)
