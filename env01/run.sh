#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
opts=()
if [[ -n ${ONI_GAME_DIR:-} ]]; then opts+=(--game-dir "$ONI_GAME_DIR"); fi
mkdir -p build/env01
out=$(mktemp -d build/env01/run-XXXXXXXX)
echo "Local reports: $out"
python3 preflight.py "${opts[@]}" > "$out/preflight.json" || [[ $? == 1 ]]
original=$(python3 - "$out/preflight.json" <<'PY'
import json, os, sys
from pathlib import Path
r=json.load(open(sys.argv[1]))
if set(r["missing"]) - {"initial_save"}: sys.exit("Missing game files, see preflight.json")
libs=[lib for lib in r['simulation_libraries'] if lib['file'].lower().endswith('.so')]
if len(libs)!=1:
    sys.exit('Expected one Linux SimDLL')
if os.getenv('ONI_ORIGINAL_SHA256') and os.environ['ONI_ORIGINAL_SHA256']!=libs[0]['sha256']:
    sys.exit('Original SimDLL fingerprint mismatch')
print(Path(r['game_directory'])/libs[0]['relative_path'])
PY
)
bash env01/build.sh
for grid in 4x4 64x64 256x384; do
  python3 ab_snapshot.py --original "$original" --rust build/env01/rust.so --grid "$grid" | tee "$out/$grid.json"
done
