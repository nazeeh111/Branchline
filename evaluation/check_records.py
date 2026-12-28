"""Resource and deletion invariants common to the two independent checkers."""

import re

from replay import byte_range, require, signature, witness_dir


def record_pairs(d, row, w):
    """Reduction attempts immediately precede the final ordinary pair."""
    runs = d["runs"]
    first = stop = w["before"]
    require(type(first) is int and 0 <= first < len(runs), "invalid replay baseline")
    while first and runs[first - 1]["role"] == "reduce":
        first -= 1
    attempts = 0
    accepted = []
    origin = runs[stop]
    for r in runs[first:stop]:
        require(
            all(r[k] == origin[k] for k in ("client", "local", "target", "items", "requested"))
            and r["items"] == [w["query"]],
            "reduction inputs changed",
        )
    while first < stop:
        after = runs[first]
        require(after["revision"] == row["candidate"], "expected reduction against candidate")
        attempts += 1
        first += 1
        if after["status"] == "fail" and any(
            signature(t) == signature(w["diagnostic"]) for t in after["diagnostics"]
        ):
            require(
                first < stop and runs[first]["revision"] == origin["revision"],
                "missing reduction baseline",
            )
            if runs[first]["status"] == "pass":
                accepted.append((after["id"], runs[first]["id"]))
            first += 1
    require(attempts <= d["mode"]["max_reductions"], "exceeded reduction budget")
    require(len(accepted) == w["reductions"], "unsubstantiated reduction count")
    return accepted


def witness_source(root, d, row, w, execute, strict):
    pairs = record_pairs(d, row, w)
    q = w["query"]
    steps = w.get("removals", [])
    if d["mode"].get("reduction_ranges") or steps or strict:
        require(
            [(r["after"], r["before"]) for r in steps] == pairs,
            "missing or incorrect reduction trace",
        )
    if q is None:
        require(not pairs, "reduction without a query")
        return
    require(type(q) is int and 0 <= q < len(d["family"]["queries"]), "invalid witness query")
    body = d["family"]["queries"][q]["body"].encode()
    for step in steps:
        a, b = byte_range(body, step["range"])
        body = (body[:a] + body[b:]).decode().strip().encode()
    if execute:
        case = witness_dir(root, w["path"])
        both = [(case / side / "src/lib.rs").read_bytes() for side in ("before", "after")]
        require(both[0] == both[1], "paired client changed")
        if not pairs or steps:
            require(
                both[0] == f"pub fn __bl_q{q}() {{\n".encode() + body + b"\n}\n",
                "different witness body",
            )


def check_records(root, d, execute, *, strict=False):
    if d.get("evidence_version", 1) < 2:
        return
    mode = d["mode"]
    runs = d["runs"]
    for key in ["max_checks", "max_contexts", "max_reductions", "max_witnesses", "max_direct"]:
        require(type(mode[key]) is int and mode[key] >= 0, "invalid check budget")
    require(
        len(runs) <= mode["max_checks"] and len(d["study"]["contexts"]) <= mode["max_contexts"],
        "exceeded execution budget",
    )
    for role in ("direct", "audit"):
        require(
            sum(r["role"] == role for r in runs) <= mode["max_direct"],
            "exceeded per-phase direct budget",
        )
    if any(r.get("compiler_parent") is not None for r in runs):
        require(
            mode["refine"]
            and not any(mode.get(k) for k in ("native_driver", "incremental", "profile_queries")),
            "refinement mode mismatch",
        )
    # Charge every attempted pair, even one that did not reproduce and
    # consequently has no witness. Require one owner per confirmed pair.
    baseline = d["family"]["plan"]["revisions"][0]["id"]
    attempts = {}
    i = 0
    while i < len(runs):
        a = runs[i]
        if a["role"] not in ("replay", "type-probe"):
            i += 1
            continue
        require(i + 1 < len(runs), "truncated replay attempt")
        b = runs[i + 1]
        require(
            b["role"] == a["role"]
            and (a["role"] == "replay" or mode.get("observe_types"))
            and a["revision"] == baseline
            and b["revision"] != baseline
            and all(a[k] == b[k] for k in ("client", "items", "local", "target", "requested")),
            "inconsistent replay attempt",
        )
        attempts[i, i + 1] = (a["role"], len(attempts))
        i += 2
    require(len(attempts) <= mode["max_witnesses"], "exceeded witness budget including attempts")

    def claim(w, role):
        pair = (w["before"], w["after"])
        require(pair in attempts, "unpaired or reused witness runs")
        actual, number = attempts.pop(pair)
        prefix = "observed-" if role == "type-probe" else ""
        require(
            actual == role and w["path"] == f"witnesses/{prefix}{number:04}",
            "witness path does not identify its replay attempts",
        )

    paths = set()
    for row in d["comparisons"]:
        for w in row["witnesses"]:
            path = w["path"]
            require(
                re.fullmatch("witnesses/[0-9]+", path)
                and path not in paths
                and int(path.split("/")[-1]) < mode["max_witnesses"],
                "invalid witness number or exceeded witness budget",
            )
            paths.add(path)
            claim(w, "replay")
            require(not w.get("causes") or mode["attribute"], "intervention mode mismatch")
            witness_source(root, d, row, w, execute, strict)
        for delta in (row.get("observation") or {}).get("differences", []):
            if example := delta.get("example"):
                path = example["path"]
                require(
                    re.fullmatch("witnesses/observed-[0-9]+", path)
                    and path not in paths
                    and int(path.rsplit("-", 1)[1]) < mode["max_witnesses"],
                    "exceeded generated witness budget",
                )
                paths.add(path)
                claim(example, "type-probe")
    require(len(paths) <= mode["max_witnesses"], "exceeded total witness budget")
