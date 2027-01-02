#!/usr/bin/env python3
"""Reconstruct dispatch reports from native receipts and optionally recompile with Cargo."""

import argparse
import itertools
import json
import re
import subprocess
import tempfile
import tomllib
from collections import defaultdict
from pathlib import Path

from project_evidence import cargo_check
from sources import git, restore, snapshot
from verify import require


def expression(s, selected):
    # Independent two-stack parser. No eval or command interpolation.
    tokens = re.findall(r"[A-Za-z0-9_+.-]+|&&|\|\||[()!]", s)
    require("".join(tokens) == "".join(s.split()), f"bad guard {s}")
    values, ops = [], []
    priority = {"(": 0, "||": 1, "&&": 2, "!": 3}

    def reduce():
        op = ops.pop()
        if op == "!":
            values.append(not values.pop())
        else:
            a, b = values.pop(), values.pop()
            require(op in ("&&", "||"), "unbalanced guard")
            values.append((a and b) if op == "&&" else (a or b))

    for token in tokens:
        if token == ")":
            while ops[-1] != "(":
                reduce()
            ops.pop()
        elif token in ("(", "!"):
            ops.append(token)
        elif token in priority:
            while ops and priority[ops[-1]] >= priority[token]:
                reduce()
            ops.append(token)
        else:
            values.append(token == "true" or token in selected)
    while ops:
        reduce()
    require(len(values) == 1, "malformed guard")
    return values[0]


def location(site):
    return site["file"], site["line"], site["column"], site["method"]


def raw_table(path, files):
    raw = path.read_bytes()
    require(raw.endswith(b"\n"), "truncated trace")
    lines = raw.decode().splitlines()
    require(lines[0] == "branchline-dispatch-v2", "trace version")
    mark, n, a, b = lines[-1].split("\t")
    require(mark == "T" and int(n) == len(lines) - 2, "receipt count")
    skipped, duplicates = int(a), int(b)
    by_site = defaultdict(list)

    def point(v, i):
        return [v[i], int(v[i + 1]), int(v[i + 2])] if v[i] else None

    for line in lines[1:-1]:
        v = line.split("\t")
        require(
            len(v) == 20 and v[3] in ("dot", "qualified", "reference") and v[5] in ("0", "1"),
            "invalid observation",
        )
        site = (v[0], int(v[1]), int(v[2]), v[4])
        source = files.get(v[0], b"").decode().splitlines()
        if not (
            0 < site[1] <= len(source)
            and site[2] > 0
            and source[site[1] - 1][site[2] - 1 :].startswith(v[4])
        ):
            skipped += 1
            continue
        by_site[site].append(
            dict(
                form=v[3],
                local=v[5] == "1",
                krate=v[6],
                path=v[7],
                trait_name=v[8],
                declaration=point(v, 9),
                receiver=v[12],
                adjusted=v[13],
                output=v[14],
                arguments=v[15],
                instance=v[16],
                implementation=point(v, 17),
            )
        )
    calls = []
    for (file, ln, c, m), items in sorted(by_site.items()):
        if len(items) != 1:
            duplicates += 1
        else:
            calls.append([dict(file=file, line=ln, column=c, method=m), items[0]])
    return dict(
        skipped=skipped,
        duplicates=duplicates,
        unresolved=sum(not c["instance"] for _, c in calls),
        calls=calls,
    )


def category(a, b):
    if any(a[k] != b[k] for k in ("local", "krate", "path", "trait_name", "declaration")):
        return (
            "shadow"
            if a["local"] and a["trait_name"] and not b["local"] and not b["trait_name"]
            else "destination"
        )
    if a["arguments"] != b["arguments"] or (
        a["instance"]
        and b["instance"]
        and (a["instance"], a["implementation"]) != (b["instance"], b["implementation"])
    ):
        return "instance"
    if a["receiver"] != b["receiver"] or a["adjusted"] != b["adjusted"]:
        return "receiver"
    if a["output"] != b["output"]:
        return "result"
    return None


def calls(row):
    return {location(s): call for s, call in row["methods"]["calls"]}


def verify_edit(p, base, before, after):
    old, new, expected = calls(before), calls(after), calls(base)
    edits = {location(e["site"]): e for e in p["edits"]}
    require(
        len(old) == len(new) and set(old) & edits.keys() == set(expected) & edits.keys(),
        "patch site count",
    )
    seen = set()
    for key, call in old.items():
        f, line, pos, name = key
        col = pos
        for (file, ln, c, _), edit in edits.items():
            if (f, line) == (file, ln) and c < pos:
                col += len(edit["replacement"]) - len(edit["original"])
        want = call
        if key in edits:
            edit = edits[key]
            want = expected[key].copy()
            require(
                want["instance"]
                and want["implementation"]
                and want["declaration"]
                and want["local"]
                and want["trait_name"] == edit["trait_name"],
                "unproven local method",
            )
            col += edit["column"] + len(edit["trait_name"]) + 2 - pos
            if want["form"] == "dot":
                want["form"] = "qualified"
                want["receiver"] = want["adjusted"]
        dest = (f, line, col, name)
        require(
            dest not in seen and new.get(dest) == want, "patch did not restore method selection"
        )
        seen.add(dest)


def inventory(root, data):
    plan = data["plan"]
    require(plan == json.loads((root / "plan.json").read_bytes()), "plan changed")
    cols = plan["consumers"]
    versions = plan["revisions"]
    require(
        2 <= len(versions) <= 16
        and 1 <= len(cols) <= 256
        and plan["features"] == data["vary"] + data["fixed"],
        "bad plan",
    )
    index = []
    for i, p in enumerate(data["projects"]):
        require(p["path"] == f"inputs/client-{i:03d}", "unexpected client path")
        available = set(p["declared"])
        masks = []
        for n in range(1 << len(data["vary"])):
            flags = [s for k, s in enumerate(data["vary"]) if n >> k & 1] + data["fixed"]
            if set(flags) <= available and expression(plan["support"], flags):
                masks.append(flags)
        require(len(masks) == p["requests"] and masks, "wrong request count")
        for flags in masks:
            project = cols[len(index)]
            require(
                project["project"]
                == dict(package=p["package"], path=p["path"], default_features=data["defaults"]),
                "wrong client",
            )
            require(
                [x for x in masks if expression(project["support"], x)] == [flags],
                "non-unique client mask",
            )
            index.append((i, flags))
    require(len(index) == len(cols), "wrong client count")
    for r, v in enumerate(versions):
        require(
            v["path"]
            == (
                "inputs/before"
                if r == 0
                else "inputs/after"
                if r == 1
                else f"inputs/alt-{r - 1:02d}"
            ),
            "revision location",
        )
    return index


def records(root, data, check_native):
    index = inventory(root, data)
    plan = data["plan"]
    versions = plan["revisions"]
    clients = [snapshot(root / p["path"]) for p in data["projects"]]
    rows = data["cells"]
    width = len(index)
    require(len(rows) == width * len(versions), "incomplete grid")
    ids = set()

    def check(row, i, r, phase, files):
        pkg, flags = index[i]
        require(
            (row["client"], row["release"], row["phase"], row["package"], row["flags"])
            == (i, r, phase, pkg, flags)
            and row["mask"] == sum(1 << plan["features"].index(f) for f in flags),
            "wrong cell",
        )
        for key, role in (("stock", "dispatch-control"), ("traced", "dispatch")):
            k = row[key]
            if k is None:
                continue
            require(k not in ids and 0 <= k < len(data["runs"]), "reused control")
            ids.add(k)
            run = data["runs"][k]
            require(
                run["role"] == role
                and run["id"] == k
                and run["revision"] == versions[r]["id"]
                and run["client"] == i
                and run["local"] == flags
                and [run["target"]] == plan["targets"],
                "wrong run",
            )
        if row["methods"] is None:
            require(
                row["reason"]
                and (
                    row["traced"] is None or not (root / f"receipts/{row['traced']}.tsv").exists()
                ),
                "unexplained missing evidence",
            )
            return
        a, b = (data["runs"][row[k]] for k in ("stock", "traced"))
        require(
            a["status"] == b["status"] == "pass"
            and not a["wrapper"]
            and b["wrapper"]
            and a["resolved"] == b["resolved"]
            and a["dependency_edge"] == b["dependency_edge"]
            and a["dependency_edge"],
            "unconfirmed pair",
        )
        require(
            b["project_unit"]["features"] == sorted(b["feature_closure"]["resolved"])
            and set(flags) <= set(b["project_unit"]["features"]),
            "feature drift",
        )
        require(isinstance(row["lock"], str) and row["lock"], "missing Cargo lock")
        packages = tomllib.loads(row["lock"]).get("package")
        require(isinstance(packages, list) and packages, "missing locked packages")
        local = {p["name"]: p["version"] for p in packages if "source" not in p}
        name = plan["consumers"][i]["project"]["package"]
        dep = plan["package"]
        require(
            name in local
            and dep in local
            and a["dependency_edge"].startswith(f"{name} {local[name]} -> ")
            and a["dependency_edge"].endswith(f" ({dep} {local[dep]})"),
            "wrong dependency lock",
        )
        receipt = root / f"receipts/{b['id']}.tsv"
        table = raw_table(receipt, files)
        require(
            table == row["methods"]
            and bool(row["reason"])
            == any(table[k] for k in ("skipped", "duplicates", "unresolved")),
            "native method receipt mismatch",
        )
        if check_native:
            replay(root, data, row, a, b, files, receipt, check_native)

    for n, row in enumerate(rows):
        check(row, n % width, n // width, "original", clients[index[n % width][0]])
    return clients, check, ids


def recompute(data, clients):
    rows = data["cells"]
    width = len(data["plan"]["consumers"])
    revisions = range(len(data["plan"]["revisions"]))
    expected = {}
    suite = data["suite"]
    selected = suite["selected"]
    require(
        len(selected) == len(set(selected)) and set(selected) <= set(range(width)),
        "invalid suite requests",
    )
    coverage = [set() for _ in range(width)]
    pairs = []
    paired = unpaired = 0
    for a, b in itertools.combinations(revisions, 2):
        count = 0
        gaps = []
        witness = None
        for i in range(width):
            r, s = rows[a * width + i], rows[b * width + i]
            gap = bool(r["reason"] or s["reason"])
            if gap:
                gaps.append(i)
            if not (r["methods"] and s["methods"]):
                continue
            old, new = calls(r), calls(s)
            common = {k for k in old.keys() & new.keys() if old[k]["form"] == new[k]["form"]}
            mismatch = len(old.keys() | new.keys()) - len(common)
            if a == 0:
                paired += len(common)
                unpaired += mismatch
            if not gap:
                count += len(common)
                if mismatch:
                    gaps.append(i)
            for site, call in r["methods"]["calls"]:
                key = location(site)
                if key not in common:
                    continue
                after = new[key]
                kind = category(call, after)
                if not kind:
                    continue
                if not gap:
                    coverage[i].add((a, b))
                    if witness is None and i in selected:
                        witness = dict(client=i, site=site, kind=kind)
                if a == 0:
                    pkg = r["package"]
                    source = clients[pkg][key[0]].decode().splitlines()[key[1] - 1].strip()
                    event = dict(
                        package=pkg,
                        release=b,
                        site=site,
                        before=call,
                        after=after,
                        kind=kind,
                        code=source,
                    )
                    expected.setdefault(json.dumps(event, sort_keys=True), []).append(i)
        state = (
            "distinguished"
            if witness
            else "unresolved"
            if gaps or not count
            else "no-observed-change"
        )
        pairs.append(dict(left=a, right=b, state=state, witness=witness, gaps=gaps, paired=count))
    require(pairs == suite["pairs"], "incorrect pair witnesses")
    universe = set().union(*coverage)
    require(
        set().union(*(coverage[i] for i in selected)) == universe,
        "selected suite misses a distinction",
    )
    # Search all strictly smaller covers, independently of the Rust lower bound.
    best = len(selected) if suite["minimum"] else suite["lower"]
    require(
        0 <= suite["lower"] <= best <= len(selected)
        and (not suite["minimum"] or suite["lower"] == best),
        "inconsistent bound",
    )
    options = set(map(frozenset, coverage))
    steps = 0

    def cover(remaining, k):
        nonlocal steps
        if not remaining:
            return True
        if not k:
            return False
        steps += 1
        require(steps <= 250000, "independent minimum proof budget exhausted")
        pair = min(remaining, key=lambda p: sum(p in v for v in options))
        return any(cover(remaining - v, k - 1) for v in options if pair in v)

    require(not best or not cover(universe, best - 1), "smaller suite exists")
    unknown = sum(bool(c["reason"]) for c in rows)
    status = 1 if expected else 3 if unknown or not paired or unpaired else 0
    require(
        [data[k] for k in ("paired", "unpaired", "incomplete", "exit")]
        == [paired, unpaired, unknown, status],
        "invented coverage or verdict",
    )
    shadows = defaultdict(set)
    for e in data["changes"]:
        key = json.dumps(
            {k: v for k, v in e.items() if k not in ("guard", "clients", "minimum")}, sort_keys=True
        )
        group = expected.pop(key, None)
        hits = [
            i
            for i in range(width)
            if rows[i]["package"] == e["package"] and expression(e["guard"], rows[i]["flags"])
        ]
        require(group and group == hits == e["clients"], "incorrect feature guard or change")
        cheapest = min(group, key=lambda i: (len(rows[i]["flags"]), rows[i]["mask"]))
        require(e["minimum"] == rows[cheapest]["flags"], "wrong minimum")
        if e["kind"] == "shadow":
            shadows[e["package"]].add(location(e["site"]))
    require(not expected, "omitted change")
    return shadows


def patch_files(root, p, source, sites):
    require(p["file"] == f"qualify-{p['package']:03d}.patch", "invalid patch location")
    patch = p["diff"].encode()
    require((root / p["file"]).read_bytes() == patch, "patch bytes changed")
    edits = p["edits"]
    require(
        {location(e["site"]) for e in edits} == sites and len(edits) == len(sites),
        "incomplete edits",
    )
    fixed = source.copy()
    for e in reversed(edits):
        f, line, pos, method = location(e["site"])
        start, end = e["start"], e["end"]
        old = fixed[f]
        require(
            old[start:end] == e["original"].encode() and 0 <= start < end <= len(old),
            "invalid byte range",
        )
        loc = old[:start].decode().split("\n")
        require(
            line == len(loc) and e["column"] == len(loc[-1]) + 1 and pos > e["column"],
            "misplaced edit",
        )
        original = e["original"]
        replacement = e["replacement"]
        trait = e["trait_name"]
        if original.endswith("::"):
            require(
                re.fullmatch(r"\w+::", original) and replacement == trait + "::",
                "invalid associated reference",
            )
        else:
            receiver = original.split(".")[0]
            require(
                receiver.isidentifier()
                and original == f"{receiver}.{method}("
                and replacement
                in {
                    f"{trait}::{method}({prefix}{receiver}{comma}"
                    for prefix in ("", "&", "&mut ")
                    for comma in ("", ", ")
                },
                "invalid call edit",
            )
        fixed[f] = old[:start] + replacement.encode() + old[end:]
    with tempfile.TemporaryDirectory() as temp:
        dst = Path(temp).resolve() / "src"
        restore(dst, source)
        git(dst, patch)
        require(snapshot(dst) == fixed, "diff does not reconstruct")
        git(dst, patch, True)
        require(snapshot(dst) == source, "reverse patch failed")
    return fixed


def verify(root, data, driver=None):
    require(data["schema"] == "branchline-dispatch/1", "not dispatch evidence")
    clients, check, ids = records(root, data, driver)
    shadows = recompute(data, clients)
    require(
        [p["package"] for p in data["patches"]] == (sorted(shadows) if data["migrate"] else []),
        "patch decisions",
    )
    for p in data["patches"]:
        pkg = p["package"]
        controls = [r for r in data["cells"] if r["package"] == pkg]
        if not p["file"]:
            require(
                p["reason"] and not (root / f"qualify-{pkg:03d}.patch").exists(),
                "unsupported patch exported",
            )
            for trial in p["trials"]:
                for key in ("stock", "traced"):
                    n = trial[key]
                    if n is not None:
                        require(n not in ids, "reused withheld trial")
                        ids.add(n)
            continue
        updated = patch_files(root, p, clients[pkg], shadows[pkg])
        require(len(p["trials"]) == len(controls) * 2, "missing patch trials")
        for n, trial in enumerate(p["trials"]):
            orig = controls[n % len(controls)]
            i = orig["client"]
            rev = n >= len(controls)
            check(
                trial,
                i,
                orig["release"],
                "reversed" if rev else "patched",
                clients[pkg] if rev else updated,
            )
            require(
                not orig["reason"] and not trial["reason"] and orig["lock"] == trial["lock"],
                "patch gap",
            )
            for k in ("dependency_edge", "resolved"):
                require(
                    data["runs"][orig["stock"]][k] == data["runs"][trial["stock"]][k],
                    "patch resolution changed",
                )
            if rev:
                require(orig["methods"] == trial["methods"], "reversal changed a method")
            else:
                verify_edit(p, data["cells"][i], orig, trial)
    require(
        ids == set(range(len(data["runs"]))) and len(ids) <= data["budget"],
        "orphan or over-budget run",
    )


# Cargo invokes this small independent selector for rustc queries and all
# units. Only the actual downstream library goes to the observation driver.
WRAPPER = """#!/bin/sh
set -eu
if [ "${CARGO_MANIFEST_DIR:-}" = "$CLIENT" ] && [ "${CARGO_CRATE_NAME:-}" = "$LIBRARY" ]; then
    shift
    export BRANCHLINE_QUERY_DIR="$RECORD"
    exec "$DRIVER" "$@" -C "incremental=$RECORD/inc"
fi
exec "$@"
"""


def replay(root, data, row, stock, native, files, receipt, driver):
    plan = data["plan"]
    project = plan["consumers"][row["client"]]["project"]
    comparison = {"family": {"plan": plan}, "toolchain": {"rustc": data["rustc"]}}
    api = snapshot(root / plan["revisions"][row["release"]]["path"])
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d).resolve()
        restore(tmp / "api", api)
        cargo_check(root, tmp, comparison, row["lock"], stock, client_override=files)
        if driver is True:
            require(api == snapshot(tmp / "api"), "modified API")
            return
        import os

        from project_evidence import manifest

        dst = tmp / "downstream"
        restore(dst, files)
        harness = tmp / "harness"
        (harness / "src").mkdir(parents=True)
        (harness / "src/lib.rs").write_text("")
        (harness / "Cargo.toml").write_text(manifest(project, stock, plan["package"]))
        lock = harness / "Cargo.lock"
        lock.write_text(row["lock"])
        target = stock["target"]
        if target == "host":
            (target,) = [s[6:] for s in data["rustc"].splitlines() if s.startswith("host: ")]
        script = tmp / "witness"
        script.write_text(WRAPPER)
        script.chmod(0o700)
        for marker in ("project-owners", "observe-dispatch", "trace-queries"):
            (tmp / marker).touch()
        env = dict(
            os.environ,
            CLIENT=str(dst),
            LIBRARY=native["project_unit"]["name"],
            RECORD=str(tmp),
            DRIVER=str(driver),
            RUSTC_WRAPPER=str(script),
            RUSTC_WORKSPACE_WRAPPER="",
            CARGO_INCREMENTAL="0",
            CARGO_ENCODED_RUSTFLAGS="",
            CARGO_TARGET_DIR=str(tmp / "target"),
            CARGO_BUILD_BUILD_DIR=str(tmp / "target"),
        )
        for key in ("CARGO_RESOLVER_LOCKFILE_PATH", "RUSTFLAGS", "CARGO_BUILD_TARGET"):
            env.pop(key, None)
        command = [
            "cargo",
            "--config",
            "resolver.lockfile-path=" + json.dumps(str(lock)),
            "check",
            "--locked",
            "--offline",
            "--target",
            target,
            "--lib",
            "--no-default-features",
            "--message-format=json",
        ]
        if row["flags"]:
            command += ["--features", ",".join(row["flags"])]
        p = subprocess.run(
            command, cwd=harness, env=env, capture_output=True, text=True, timeout=600
        )
        require(not p.returncode and (tmp / "dispatch.tsv").is_file(), p.stderr[-700:])
        require(
            receipt.read_bytes() == (tmp / "dispatch.tsv").read_bytes(),
            "native receipt did not replay",
        )
        require(
            snapshot(tmp / "api") == api
            and snapshot(dst) == files
            and lock.read_text() == row["lock"],
            "modified replay inputs",
        )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Verify trusted Branchline method-selection evidence")
    ap.add_argument("report", type=Path)
    ap.add_argument(
        "--replay", action="store_true", help="rerun successful observations using stock Cargo"
    )
    ap.add_argument(
        "--driver",
        type=Path,
        help="also reproduce each accepted raw trace with an independent Cargo wrapper",
    )
    args = ap.parse_args()
    report = args.report.resolve()
    evidence = json.loads((report / "dispatch.json").read_bytes())
    verify(report, evidence, args.driver.resolve() if args.driver else args.replay)
    print(
        "Verified",
        len(evidence["cells"]),
        "original cells and",
        sum(bool(p["file"]) for p in evidence["patches"]),
        "exported patches",
    )
