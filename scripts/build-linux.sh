#!/usr/bin/env bash
# Build both CLI executables, launcher and driver on the native target in a
# pinned Debian environment. The runner supplies only verified Rust toolchains.
set -euo pipefail
image=rust@sha256:365468470075493dc4583f47387001854321c5a8583ea9604b297e67f01c5a4f
test "$RUSTUP_TOOLCHAIN" = 1.94.0
host=$(rustc -vV | sed -n 's/^host: //p')
case "$host" in
  x86_64-unknown-linux-gnu|aarch64-unknown-linux-gnu) ;;
  *) echo "Expected a native Linux target" >&2; exit 2 ;;
esac
stable=$(rustc --print sysroot)
nightly=$(rustc +nightly-2026-03-05 --print sysroot)
docker pull "$image"
mkdir -p target/release-stage
cargo vendor --locked target/release-stage/vendor > /dev/null
# Keep the absolute location inside the container independent of Cargo's
# directory-relative resolution for --config files.
cat >target/release-stage/config.toml <<'CARGO_CONFIG'
[source.crates-io]
replace-with = "frozen"
[source.frozen]
directory = "/src/target/release-stage/vendor"
CARGO_CONFIG
# Give Cargo its own empty output tree. Mount the source, registry and both
# compilers read-only. All toolchain/network preparation has already finished.
docker run --rm --pull=never --read-only --network=none --cap-drop=ALL \
  --user "$(id -u):$(id -g)" --security-opt=no-new-privileges \
  --tmpfs /tmp:rw,exec,nosuid,size=1g,mode=1777 \
  -v "$PWD:/src:ro" -v "$PWD/target/release-stage:/output" \
  -v "$stable:/stable:ro" -v "$nightly:/nightly:ro" -w /src \
  -e HOST="$host" -e RUSTUP_TOOLCHAIN -e CARGO_TARGET_DIR=/output/build \
  -e RUSTUP_HOME=/tmp/rustup -e CARGO_HOME=/tmp/cargo -e HOME=/tmp \
  "$image" bash -euc '
    mkdir -p "$RUSTUP_HOME/toolchains" "$CARGO_HOME"
    ln -s /stable "$RUSTUP_HOME/toolchains/1.94.0-$HOST"
    ln -s /nightly "$RUSTUP_HOME/toolchains/nightly-2026-03-05-$HOST"
    getconf GNU_LIBC_VERSION
    test "$(rustc -vV | grep "^host: ")" = "host: $HOST"
    cargo --config /src/target/release-stage/config.toml build --release --offline --locked --bins
    bash compiler/portable.sh /output/portable
    /output/build/release/branchline --version
    /output/build/release/cargo-branchline --version
    RUSTUP_TOOLCHAIN=nightly-2026-03-05 /output/portable/bin/branchline-driver -vV
  '
mkdir -p target/release
cp target/release-stage/build/release/{branchline,cargo-branchline} target/release/
cp -R target/release-stage/portable target/portable
python3 - <<'PY'
import re
from pathlib import Path
for f in ("release/branchline", "release/cargo-branchline","portable/bin/branchline-driver","portable/libexec/branchline-rustc"):
    versions = [tuple(map(int,v.split(b"."))) for v in re.findall(rb"GLIBC_(\d+(?:\.\d+)+)\x00",(Path("target")/f).read_bytes())]
    if not versions or max(versions) > (2,36):
        raise SystemExit(f"{f} needs a newer libc")
    print(f,"highest GLIBC symbol",".".join(map(str,max(versions))))
PY
