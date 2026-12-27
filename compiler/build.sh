#!/usr/bin/env bash
# Run from the repository root. Compiled drivers belong to this exact sysroot.
set -euo pipefail
toolchain=nightly-2026-03-05
output="${1:-target/branchline-driver}"
mkdir -p "$(dirname "$output")"
export BRANCHLINE_SYSROOT
BRANCHLINE_SYSROOT="$(rustc +"$toolchain" --print sysroot)"
rustc +"$toolchain" --crate-name branchline_driver --edition=2021 \
    -D warnings -C rpath -L "native=$BRANCHLINE_SYSROOT/lib" \
    compiler/driver.rs -o "$output"
"$output" -vV
