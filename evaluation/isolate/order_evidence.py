#!/usr/bin/env python3
"""Rebuild the offline ordering explorer's data directly from Cargo stdout and rustc receipts."""

import argparse
import json
import re
from pathlib import Path

from dispatch_verify import verify
from verify import require

PAGE = Path(__file__).with_name("ordering.html")


def load(path):
    return json.loads(path.read_bytes())


def materialize(history, intervention):
    evidence = {}
    pairs = None
    for root, title in ((history, "client"), (intervention, "library")):
        folder = root / ("semver" if title == "client" else "comparison")
        report = load(folder / "dispatch.json")
        verify(folder, report)
        rows = report["cells"].copy()
        if title == "client":
            rows.extend(report["patches"][0]["trials"])
        require(all(not r["reason"] for r in rows), "gaps in the example")
        results = load(root / "runtime/runtime.json")
        for item, cell in zip(results, rows, strict=True):
            require(
                all(item[k] == cell[k] for k in ("client", "release", "phase")),
                "wrong runtime unit",
            )
            file = item["folder"]
            require(re.fullmatch(r"case-\d{3}", file), "bad case path")
            stdout = (root / "runtime" / file / "stdout").read_text()
            points = [s.split() for s in stdout.splitlines()]
            keys = [(a, b) for a, b, _ in points]
            if pairs is None:
                pairs = keys
            require(pairs == keys and len(set(pairs)) == len(pairs) == 25, "input drift")
            output = [v for _, _, v in points]
            require(all(v in ("Less", "Equal", "Greater") for v in output), "unexpected ordering")
            (entry,) = [
                (s, c) for s, c in cell["methods"]["calls"] if s["method"] == "cmp_precedence"
            ]
            site, call = entry
            stage = cell["phase"]
            if title == "library":
                if cell["release"] < 2:
                    stage = "baseline" if cell["release"] == 0 else "original"
                else:
                    stage = "renamed" if cell["release"] == 2 else "restored"
            elif cell["release"] == 0:
                stage = "baseline"
            result = dict(
                output=output,
                path=call["path"],
                instance=call["instance"],
                result=call["output"],
                line=site["line"],
                column=site["column"],
                form=call["form"],
            )
            by_stage = evidence.setdefault(str(cell["client"]), {})
            if stage == "baseline" and cell["phase"] == "patched":
                require(
                    by_stage[stage]["output"] == result["output"], "baseline changed after patch"
                )
                continue
            require(by_stage.setdefault(stage, result) == result, "duplicate evidence disagrees")
    axis = list(dict.fromkeys(a for a, _ in pairs))
    require(
        pairs == [(a, b) for a in axis for b in axis] and len(axis) == 5, "expected full product"
    )
    require(set(evidence) == {"0", "1"}, "client feature requests")
    for flag, rows in evidence.items():
        require(
            set(rows) == {"baseline", "original", "patched", "reversed", "renamed", "restored"},
            "missing intervention",
        )
        for state, r in rows.items():
            changed = flag == "1" and state in ("original", "reversed", "restored")
            expected_path = (
                "semver::Version::cmp_precedence" if changed else "Priority::cmp_precedence"
            )
            require(r["path"] == expected_path, "method disagrees with experiment")
            diffs = sum(a != b for a, b in zip(rows["baseline"]["output"], r["output"]))
            require(diffs == (6 if changed else 0), "unexpected mismatch count")
    return {"axis": axis, "cases": evidence}


def check(history, intervention, write=False):
    payload = json.dumps(
        materialize(history, intervention), separators=(",", ":"), sort_keys=True
    ).replace("<", "\\u003c")
    original = PAGE.read_text()
    marker = '<script type="application/json" id="evidence">'
    head, tail = original.split(marker)
    previous, suffix = tail.split("</script>", 1)
    if write:
        PAGE.write_text(head + marker + payload + "</script>" + suffix)
    else:
        require(previous == payload, "recorded inputs or compiler results differ from the explorer")
    print("Matched the viewer to 20 executable builds and both dispatch reports.")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("history", type=Path)
    p.add_argument("intervention", type=Path)
    p.add_argument("--write", action="store_true")
    options = p.parse_args()
    check(options.history, options.intervention, options.write)
