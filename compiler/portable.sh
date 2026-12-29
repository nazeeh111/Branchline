#!/usr/bin/env bash
# Build a launcher and its sibling executable in an empty, relocatable tree.
set -euo pipefail
channel=nightly-2026-03-05
output="${1:?usage: bash compiler/portable.sh EMPTY_DIRECTORY}"
if [[ -e "$output" || -L "$output" ]]; then
  echo "Choose a new directory for the driver" >&2
  exit 2
fi
root=$(rustc +"$channel" --print sysroot)
host=$(rustc +"$channel" -vV | sed -n 's/^host: //p')
test -n "$host"
test "$(rustc -vV | sed -n 's/^host: //p')" = "$host"
mkdir -p "$output/bin" "$output/libexec"
# Do not compile an absolute sysroot or a build machine's rpath into the payload.
BRANCHLINE_SYSROOT="" rustc +"$channel" --crate-name branchline_driver --edition=2021 \
    -D warnings -C strip=symbols -C opt-level=2 -L "native=$root/lib" \
    --remap-path-prefix="$root=/rust" --remap-path-prefix="$PWD=/branchline" \
    compiler/driver.rs -o "$output/libexec/branchline-rustc"
BRANCHLINE_HOST="$host" rustc --edition=2021 -D warnings -C strip=symbols -C opt-level=2 \
    --remap-path-prefix="$PWD=/branchline" compiler/launcher.rs -o "$output/bin/branchline-driver"
RUSTUP_TOOLCHAIN="$channel" "$output/bin/branchline-driver" -vV
