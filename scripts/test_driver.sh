#!/usr/bin/env bash
# Run from the extracted distribution or checkout. No downloads in this test.
set -euo pipefail
cli=$1
driver=$2
out=$3
export CARGO_NET_OFFLINE=true
if [ -e "$out" ]; then exit 2; fi
mkdir -p "$out"
"$driver" -vV > "$out/driver.txt"
grep -Fx 'commit-hash: b90dc1e597db0bbc0cab0eccb39747b1a9d7e607' "$out/driver.txt"
python3 compiler/probe.py "$driver"
code=0
"$cli" check examples/pulse/plan.json --driver "$driver" --family-cache \
  --trace-queries --observe-types --out "$out/case" || code=$?
test "$code" = 1
"$cli" values "$out/case" --json > "$out/values.json"
python3 evaluation/verify.py "$out/case" --replay
python3 - "$out" <<'PY'
import json, sys
from pathlib import Path
base=Path(sys.argv[1])
report=json.loads((base/"case/report.json").read_text())
counts=report["counts"]
assert counts["regressions"]==3 and counts["classified"]==120 and not counts["unknown_builds"]
values=json.loads((base/"values.json").read_text())
assert values["schema"]=="branchline-values/1"
assert sum(r["observed"] for r in values["items"])==291
assert sum(r["without_result"] for r in values["items"])==3
print("Verified all 120 builds, 291 observations, and three demanded results withheld after errors")
PY
