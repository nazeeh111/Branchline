#!/usr/bin/env bash
# Run with trusted checkouts and a trusted probe or generated witness.
set -euo pipefail
verified=0
publish_result() {
  local status=$?
  printf 'exit-code=%s\nverified-patches=%s\n' "$status" "$verified" >> "$GITHUB_OUTPUT"
}
trap publish_result EXIT
if [[ -n "$REVISION" && -z "$BASELINE" ]]; then
  args=("$LIBRARY" --from "$REVISION")
elif [[ -z "$REVISION" && -n "$BASELINE" ]]; then
  args=("$BASELINE" "$LIBRARY")
else
  echo 'Specify exactly one of from or baseline.' >&2
  exit 2
fi
if [[ -n "$PROBE" && -z "$WITNESS" ]]; then
  args+=(--probe "$PROBE")
elif [[ -z "$PROBE" && -n "$WITNESS" ]]; then
  args+=(--witness "$WITNESS")
else
  echo 'Specify exactly one of probe or witness.' >&2
  exit 2
fi
add_boolean() {
  case "$1" in
    true) args+=("$2") ;;
    false) ;;
    *) echo "Expected true or false for $2." >&2; exit 2 ;;
  esac
}
add_boolean "$WITHOUT_DEFAULTS" --no-default-features
add_boolean "$SOURCE_ONLY" --source-only
add_boolean "$HUNKS" --hunks
add_boolean "$ITEMS" --items
add_boolean "$BUILD_SCRIPT" --allow-build-script
add_boolean "$PATCH" --patch
add_boolean "$AUDIT" --audit
[[ -z "$FEATURES" ]] || args+=(--features "$FEATURES")
[[ -z "$VARY" ]] || args+=(--vary "$VARY")
[[ -z "$SUPPORT" ]] || args+=(--support "$SUPPORT")
[[ -z "$DRIVER" ]] || args+=(--driver "$DRIVER")
[[ -z "$TRIPLE" ]] || args+=(--target "$TRIPLE")
while IFS= read -r line; do
  [[ -z "$line" ]] || args+=(--split "$line")
done <<< "$SPLIT"
code=0
"$BINARY" isolate "${args[@]}" --budget "$BUDGET" --out "$OUTPUT" || code=$?
case "$code" in
  0|1|3|4)
    python3 -B "$GITHUB_ACTION_PATH/../evaluation/isolate/verify.py" "$OUTPUT" || exit 2
    count=$(python3 -B - "$OUTPUT" "$code" <<'PY'
import json
import sys
from pathlib import Path
root = Path(sys.argv[1])
report = json.loads((root / "report.json").read_text())
if report["exit"] != int(sys.argv[2]):
    raise ValueError("CLI and report disagree")
confirmed = [p for p in report["patches"] if p["file"]]
for p in confirmed:
    if (root / p["file"]).read_bytes() != p["diff"].encode():
        raise ValueError("verified rollback bytes changed")
print(len(confirmed))
PY
    ) || exit 2
    cat "$OUTPUT/summary.md" >> "$GITHUB_STEP_SUMMARY" || exit 2
    verified=$count
    ;;
esac
exit "$code"
