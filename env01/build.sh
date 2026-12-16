#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
rev=1f222992bde3f85dc6980d55c0a0acfd67909b83
out="$PWD/build/env01"
mkdir -p "$out"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git init -q "$tmp"
git -C "$tmp" fetch --depth 1 https://github.com/KeringFa/ONI-SimDLL_Rust.git "$rev"
git -C "$tmp" checkout -q --detach "$rev"
test "$(git -C "$tmp" rev-parse HEAD)" = "$rev"
crate="$tmp/simDLL_RS_Kit/simDLL_RS"
cp env01/Cargo.lock "$crate/"
export CARGO_TARGET_DIR="$out/target"
rustc -vV > "$out/compiler.txt"
cargo build --release --locked --manifest-path "$crate/Cargo.toml"
cp "$out/target/release/libSimDLL.so" "$out/rust.so"
sha256sum "$out/rust.so"
