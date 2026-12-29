#!/usr/bin/env bash
# Check the packaged compiler path, event reader and feature repair in one real build.
# Run in a source or binary distribution with the Serde packages already cached.
set -euo pipefail
cli=$1
driver=$2
out=$3
export CARGO_NET_OFFLINE=true
if [ -e "$out" ]; then exit 2; fi
mkdir -p "$out"
code=0
"$cli" check examples/feature-loss/plan.json --out "$out/queue" \
  --driver "$driver" --trace-projects --family-cache --share-features \
  --locality --profile-queries --audit --repair || code=$?
test "$code" = 1
"$cli" owners "$out/queue" --json > "$out/owners.json"
"$cli" owners "$out/queue" --html "$out/functions.html"
python3 -B evaluation/owner_events.py "$out/queue" --collect
python3 -B evaluation/owner_events.py "$out/queue"
python3 -B evaluation/verify.py "$out/queue" --replay-edits
python3 -B - "$out" <<'PY'
import json, sys
from pathlib import Path
folder = Path(sys.argv[1])
doc = json.loads((folder / "queue/report.json").read_text())
index = json.loads((folder / "owners.json").read_text())
assert index["summary"]["functions"] > 0 and index["functions"]
assert index["audit_checks"] == 16
assert (folder / "functions.html").is_file()
row, = doc["comparisons"]
witness, = row["witnesses"]
assert row["regressed"]["count"] == 1 and row["retained"]["count"] == 7
assert not row["unresolved"]["count"] and witness["features"] == ["wire"]
assert witness["feature_repair"]["request"] == {
    "package": "serde", "version": "1.0.228", "features": ["derive"]
}
print("Verified one lost derive request, seven retained requests and all 16 ordinary Cargo builds")
PY
out_diagnostic=$(cd "$out" && pwd)/witness.log
cd "$out/queue/witnesses/0000"
code=0
cargo check --offline --locked --lib --no-default-features --features wire \
  --manifest-path after/Cargo.toml > "$out_diagnostic" 2>&1 || code=$?
test "$code" = 101
grep -F 'E0433' "$out_diagnostic"
cargo check --offline --locked --lib --no-default-features --features wire \
  --manifest-path feature-after/Cargo.toml
