"""Fingerprint an ONI install and optional initial save without loading game code."""
import argparse
import json
import re
import subprocess
import struct
import sys
from pathlib import Path
from oni_lab import digest


def artifact(path):
    return {"file": path.name, "bytes": path.stat().st_size, "sha256": digest(path)}


def inspect_save(path):
    with path.open("rb") as stream:
        build, size, version = struct.unpack("<III", stream.read(12))
        if version not in (0, 1) or size > 4 * 1024 * 1024:
            raise ValueError("unsupported save header")
        if version and struct.unpack("<I", stream.read(4))[0] not in (0, 1):
            raise ValueError("invalid save compression flag")
        header = json.loads(stream.read(size))
    return dict(artifact(path), save_writer_build=build, colony=header["baseName"],
                cycle=header["numberOfCycles"])


def command_lines(*args):
    result = subprocess.run(args, capture_output=True, text=True, errors="replace")
    if result.returncode:
        raise ValueError(f"{args[0]} failed ({result.returncode}): {result.stderr.strip()}")
    return result.stdout.splitlines()


def sim_import_rows(managed):
    rows = command_lines("monodis", "--implmap", managed)
    module = re.compile(r"\b(?:lib)?simdll(?:\.so|\.dll)?\b", re.I)
    return [row.strip() for row in rows if module.search(row)]


def callback_return_check(managed, imports):
    """Compare only the Initialize delegate return type with the reference driver."""
    pattern = r"::[^ (]+\(class ([^() ]+)\)\s+\d+\s+\(SIM_Initialize (?:lib)?simdll(?:\.so|\.dll)?\)$"
    entries = [row for row in imports if re.search(r"\(SIM_Initialize\s", row)]
    match = re.search(pattern, entries[0], re.I) if len(entries) == 1 else None
    if not match:
        return "unknown"
    # monodis --method headings abbreviate nested types. Use the full TypeDef
    # name and its method-index range so a namesake cannot supply Invoke.
    types = []
    for row in command_lines("monodis", "--typedef", managed):
        item = re.match(r"^\d+: (.*?) \(flist=\d+, mlist=(\d+),", row)
        if item:
            types.append((item[1], int(item[2])))
        elif re.match(r"^\d+:", row):
            return "unknown"
    indices = [i for i, (name, _) in enumerate(types) if name == match[1]]
    if len(indices) != 1:
        return "unknown"
    index = indices[0]
    start = types[index][1]
    end = types[index + 1][1] if index + 1 < len(types) else None
    returns = []
    for row in command_lines("monodis", "--method", managed):
        method = re.match(r"^(\d+): instance default (.+?) Invoke \(", row)
        if method and start <= int(method[1]) and (end is None or int(method[1]) < end):
            returns.append(method[2])
    if len(returns) != 1:
        return "unknown"
    return "matches" if returns[0] == "void" else "differs"


def elf_exports(path):
    with path.open("rb") as stream:
        if stream.read(4) != b"\x7fELF":
            return {"status": "non_elf"}
    rows = command_lines("nm", "-D", "-g", "--defined-only", "--format=posix", path)
    return {"status": "inspected", "symbols": sorted(row.split()[0] for row in rows if row.strip())}


def match_imports(rows, libraries):
    """Compare the native entry point in each ImplMap row with each inspected ELF."""
    exports = {}
    for lib in libraries:
        table = lib["dynamic_exports"]
        if table["status"] == "inspected":
            # nm prints the default symbol version as name@@VERSION. A single @
            # denotes a non-default version and is not evidence of an unversioned match.
            exports[lib["relative_path"]] = {name.split("@@", 1)[0] for name in table["symbols"]}
    matches = []
    for row in rows:
        entry = re.search(r"\(([^()\s]+)\s+(?:lib)?simdll(?:\.so|\.dll)?\)\s*$", row, re.I)
        if not entry:
            matches.append({"row": row, "status": "unparsed"})
            continue
        name = entry[1]
        by_library = {}
        for lib in libraries:
            path = lib["relative_path"]
            if path not in exports:
                by_library[path] = "uninspected"
            else:
                by_library[path] = "exported" if name in exports[path] else "absent"
        matches.append({"row": row, "entry": name, "by_library": by_library})
    return matches


def inspect(game, save, interfaces=False, reference_callback=False):
    report = {"missing": [], "game_directory": str(game), "simulation_libraries": []}
    data = game / "OxygenNotIncluded_Data"
    managed = data / "Managed" / "Assembly-CSharp.dll"
    if managed.is_file():
        report["managed_assembly"] = artifact(managed)
        if interfaces or reference_callback:
            imports = sim_import_rows(managed)
            if interfaces:
                report["sim_pinvoke_rows"] = imports
            if reference_callback:
                report["reference_callback_return"] = callback_return_check(managed, imports)
    else:
        report["missing"].append("Assembly-CSharp.dll")
    plugins = data / "Plugins"
    for path in sorted(plugins.rglob("*")):
        if path.is_file() and path.name.lower() in ("simdll.dll", "libsimdll.so", "simdll.so"):
            library = dict(artifact(path), relative_path=str(path.relative_to(game)))
            if interfaces:
                library["dynamic_exports"] = elf_exports(path)
            report["simulation_libraries"].append(library)
    if interfaces and "sim_pinvoke_rows" in report:
        report["sim_import_matches"] = match_imports(report["sim_pinvoke_rows"], report["simulation_libraries"])
    if not report["simulation_libraries"]:
        report["missing"].append("SimDLL")
    manifest = game.parent.parent / "appmanifest_457140.acf"
    if manifest.is_file():
        match = re.search(r'"buildid"\s+"(\d+)"', manifest.read_text(), re.I)
        if match:
            report["steam_build_id"] = match[1]
    if save:
        report["initial_save"] = inspect_save(save)
    else:
        report["missing"].append("initial_save")
    report["status"] = "inputs_found" if not report["missing"] else "inputs_missing"
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--game-dir", type=Path, help="ONI installation directory")
    p.add_argument("--save", type=Path, help="initial .sav file")
    p.add_argument("--interfaces", action="store_true",
                   help="include SimDLL P/Invoke rows and Linux ELF dynamic exports")
    p.add_argument("--reference-callback", action="store_true",
                   help="compare the managed initialization callback return type with the reference driver")
    args = p.parse_args()
    roots = [Path.home() / path / "steamapps/common/OxygenNotIncluded" for path in
             (".local/share/Steam", ".steam/steam", ".var/app/com.valvesoftware.Steam/.local/share/Steam")]
    game = args.game_dir or next((r for r in roots if r.is_dir()), roots[0])
    report = inspect(game, args.save, args.interfaces, args.reference_callback)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 1 if report["missing"] else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, struct.error) as error:
        print(json.dumps({"status": "error", "message": str(error)}), file=sys.stderr)
        sys.exit(2)
