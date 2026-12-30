#!/usr/bin/env python3
"""Check lockfile interactions from saved projects independently of Branchline's Rust search."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def package(item):
    n, v, c = (item[k] for k in ("name", "version", "checksum"))
    require(
        re.fullmatch(r"[0-9A-Za-z_-]+", n)
        and re.fullmatch(r"[0-9A-Za-z.+-]+", v)
        and re.fullmatch(r"[a-f0-9]{64}", c),
        "bad registry coordinate",
    )
    return n, v, c


def records(items):
    values = {package(item) for item in items}
    require(len(items) == len(values) == len({(n, v) for n, v, _ in values}), "duplicate package")
    return values


def coverage(doc, table):
    d = doc["coverage"]
    width = len(d["names"])
    full = (1 << width) - 1
    levels = [width, width]
    counts = [0, 1]
    seen = set()
    for index, node in enumerate(d["nodes"], start=2):
        v, a, b = (node[k] for k in ("var", "off", "on"))
        require(
            all(type(x) is int for x in (v, a, b))
            and 0 <= a < index
            and 0 <= b < index
            and a != b
            and 0 <= v < min(levels[a], levels[b])
            and (v, a, b) not in seen,
            "bad decision node",
        )
        seen.add((v, a, b))
        counts.append(sum(counts[k] << (levels[k] - v - 1) for k in (a, b)))
        levels.append(v)

    def holds(node, mask):
        while node >= 2:
            current = d["nodes"][node - 2]
            node = current["on" if mask >> current["var"] & 1 else "off"]
        return node == 1

    good = {m for m, r in table.items() if r["status"] == "pass"}
    bad = {m for m, r in table.items() if r["status"] == "fail"}
    remaining = full + 1 - len(good) - len(bad)
    for field, verdict, count in [
        ("passed", "pass", len(good)),
        ("failed", "fail", len(bad)),
        ("unresolved", "unknown", remaining),
    ]:
        root = d[field]["guard"]
        require(
            type(root) is int
            and 0 <= root < len(counts)
            and (counts[root] << levels[root]) == d[field]["count"] == count,
            "different coverage count",
        )
        require(
            all(holds(root, m) == (r["status"] == verdict) for m, r in table.items()),
            "different verdict guard",
        )

    # A proper subchange can be nonadjacent. Count all witnessed subchanges.
    for rollback in [False, True]:
        passed, failed = (bad, good) if rollback else (good, bad)
        minima = []
        pending = []
        if 0 in good and (not rollback or full in bad):

            def delta(m, reverse=rollback):
                return m ^ full if reverse else m

            for mask in sorted(failed):
                point = delta(mask)
                if any(v != mask and (delta(v) & point) == delta(v) for v in failed):
                    continue
                need = (1 << point.bit_count()) - 1
                known = sum((delta(v) & point) == delta(v) for v in passed)
                (minima if need == known else pending).append(mask)
            minima.sort(key=lambda m, rev=rollback: ((full ^ m if rev else m).bit_count(), m))
        kind = "rollbacks" if rollback else "failures"
        require(
            d["minimal_" + kind] == minima and d["possible_" + kind] == pending,
            "unjustified minimal " + kind,
        )
    nxt = d["next"]
    require(
        (nxt is None and len(table) == full + 1)
        or (type(nxt) is int and 0 <= nxt <= full and nxt not in table),
        "bad next combination",
    )
    expected = 1 if 0 in good and bad else 3 if 0 not in good or remaining else 0
    require(doc["exit"] == expected, "incorrect gate")


def project(root, doc, row, name, packages, request=None):
    require(row["project"] == name, "project identity drift")
    p = root / name
    require(
        p.resolve().is_relative_to(root.resolve()) and not p.is_symlink(), "project escaped report"
    )
    for f in ["Cargo.lock", "Cargo.toml", "src/lib.rs"]:
        q = p / f
        require(
            q.is_file() and not q.is_symlink() and q.resolve().is_relative_to(p.resolve()),
            "untrusted project file",
        )
    require((p / "src/lib.rs").read_bytes() == b"", "changed probe")
    client = doc["client"]
    dependencies = {
        "client": {
            "package": client["name"],
            "version": "=" + client["version"],
            "features": doc["features"],
            "default-features": doc["defaults"],
        }
    }
    if request:
        dependencies["branchline_restore"] = {
            "package": request["package"],
            "version": "=" + request["version"],
            "features": request["features"],
            "default-features": False,
        }
    manifest = tomllib.loads((p / "Cargo.toml").read_text())
    require(
        manifest
        == dict(
            dependencies=dependencies,
            workspace={},
            package=dict(name="branchline_isolate", version="0.0.0", edition="2021", publish=False),
        ),
        "altered intervention manifest",
    )
    lock = tomllib.loads((p / "Cargo.lock").read_text())
    require(
        lock.keys() == {"version", "package"} and lock["version"] in [3, 4], "unexpected lockfile"
    )
    rows = [r for r in lock["package"] if r.get("source") == REGISTRY]
    local = [r for r in lock["package"] if "source" not in r]
    require(
        len(rows) + 1 == len(lock["package"])
        and len(local) == 1
        and local[0]["name"] == "branchline_isolate"
        and local[0]["version"] == "0.0.0"
        and sorted(k.split()[0] for k in local[0]["dependencies"])
        == sorted(q["package"] for q in dependencies.values())
        and records(rows) == packages
        and package(client) in packages,
        "wrong project inventory",
    )
    return p


def verdict(row):
    state = row["status"]
    require(state in ("pass", "fail", "unknown"), "unknown status tag")
    if state == "unknown":
        require(bool(row["reason"]), "missing unresolved reason")
        return
    require(row["reason"] is None and (state == "fail") == bool(row["errors"]), "wrong diagnostics")
    for site in row["errors"]:
        require(
            re.fullmatch(r"E[0-9]{4}", site["code"])
            and site["file"]
            and site["line"] > 0
            and site["column"] > 0
            and site["message"],
            "invalid diagnostic",
        )


def validate(root, doc):
    require(doc["schema"] == "branchline-diagnose/1", "unknown diagnosis format")
    require("groups" in doc, "no resolved graph to verify")
    names = doc["coverage"]["names"]
    require(
        names == [g["name"] for g in doc["groups"]]
        and 1 <= len(names) <= 60
        and len(set(names)) == len(names),
        "wrong group names",
    )
    fixed = records(doc["fixed"])
    axes = [(records(g["before"]), records(g["after"])) for g in doc["groups"]]
    all_sets = [fixed] + [parts for axis in axes for parts in axis]
    require(
        len(set().union(*all_sets)) == sum(map(len, all_sets)),
        "an identity belongs to multiple groups",
    )
    full = (1 << len(axes)) - 1

    def inventory(mask):
        return fixed.union(*(axis[mask >> i & 1] for i, axis in enumerate(axes)))

    table = {r["mask"]: r for r in doc["trials"]}
    require(
        len(table) == len(doc["trials"]) == min(full + 1, doc["budget"])
        and list(table)[:2] == [0, full][: len(table)],
        "changed trial count or endpoints",
    )
    cases = []
    for m, r in table.items():
        require(
            type(m) is int
            and 0 <= m <= full
            and r["changed"] == [k for i, k in enumerate(names) if m >> i & 1],
            "invalid release assignment",
        )
        verdict(r)
        if r["status"] != "unknown":
            require(
                r["paired"] == (doc["audit"] or m == 0 or r["status"] == "fail"),
                "clean check missing",
            )
            require(set(doc["features"]) <= set(r["client_features"]), "absent requested feature")
            cases.append((project(root, doc, r, f"cases/{m:04x}", inventory(m)), r))
    coverage(doc, table)
    investigation = doc.get("investigation")
    if not investigation:
        return cases
    require(
        table[0]["status"] == "pass" and table[full]["status"] == "fail", "unjustified intervention"
    )
    attempts = {}
    for trial in investigation["attempts"]:
        verdict(trial)
        key = json.dumps(trial["request"], sort_keys=True)
        require(key not in attempts, "duplicate probe")
        attempts[key] = trial["status"]
    require(len(attempts) <= doc["repair_budget"], "exceeded feature budget")
    proof = investigation.get("repair")
    if not proof:
        return cases
    request = proof["request"]
    flags = request["features"]
    require(
        sorted(set(flags)) == flags
        and flags
        and set(flags).isdisjoint(proof["original"])
        and (request["package"], request["version"], proof["checksum"]) in inventory(full),
        "new feature request or package is wrong",
    )
    require(
        set(flags) == {h["feature"] for h in proof["hints"]}
        and all(h["basis"] in ("source", "lost") for h in proof["hints"]),
        "unsupported repair origin",
    )
    require(
        len(proof["omissions"]) == (0 if len(flags) == 1 else len(flags)),
        "missing omission control",
    )
    want = {k: table[full][k] for k in ("status", "errors", "reason")}
    require(proof["withdrawal"] == want, "withdrawal did not restore the original failure")
    controls = [("updated", proof["updated"], full, "pass", flags)]
    if proof["baseline"]:
        controls.append(("baseline", proof["baseline"], 0, "pass", flags))
    for i, v in enumerate(proof["omissions"]):
        controls.append((f"without-{i}", v, full, "fail", flags[:i] + flags[i + 1 :]))
    for name, r, mask, state, wanted in controls:
        verdict(r)
        test = dict(request, features=wanted)
        require(
            r["status"] == state
            and r["client_features"] == table[mask]["client_features"]
            and set(wanted) <= set(r["enabled"]),
            "wrong feature check or client flags",
        )
        require(
            not mask or attempts.get(json.dumps(test, sort_keys=True)) == state,
            "control absent from discovery",
        )
        cases.append((project(root, doc, r, "repair/" + name, inventory(mask), test), r))
    return cases


def primary_error(event, span):
    msg = event["message"]
    full = Path(span["file_name"])
    path = full.relative_to(Path(event["manifest_path"]).parent) if full.is_absolute() else full
    require(".." not in path.parts, "diagnostic outside client")
    return (
        msg["code"]["code"],
        path.as_posix(),
        span["line_start"],
        span["column_start"],
        msg["message"],
    )


def saved_errors(row):
    return {(d["code"], d["file"], d["line"], d["column"], d["message"]) for d in row["errors"]}


def replay(root, doc, cases):
    """Run ordinary Cargo independently, without using any Branchline binary."""
    env = dict(
        os.environ,
        CARGO_NET_OFFLINE="true",
        CARGO_INCREMENTAL="0",
        RUSTC_WRAPPER="",
        RUSTC_WORKSPACE_WRAPPER="",
        CARGO_ENCODED_RUSTFLAGS="",
        CARGO_TERM_COLOR="never",
    )
    for key in (
        "CARGO_BUILD_TARGET",
        "CARGO_BUILD_BUILD_DIR",
        "CARGO_RESOLVER_LOCKFILE_PATH",
        "RUSTFLAGS",
        "BRANCHLINE_PROJECT_REQUEST",
        "BRANCHLINE_COMPILER_REQUEST",
    ):
        env.pop(key, None)
    for p, row in cases:
        with tempfile.TemporaryDirectory(prefix="stock-replay-") as t:
            case = Path(t)
            (case / "src").mkdir()
            for f in ("Cargo.toml", "Cargo.lock", "src/lib.rs"):
                (case / f).write_bytes((p / f).read_bytes())
            env["CARGO_TARGET_DIR"] = env["CARGO_BUILD_BUILD_DIR"] = str(case / "target")
            for tool in ("rustc", "cargo"):
                exe = (env.get("RUSTC") or "rustc") if tool == "rustc" else "cargo"
                ver = subprocess.check_output([exe, "-Vv"], env=env, cwd=case, text=True).strip()
                require(
                    ver == doc["toolchain"][tool].strip(),
                    "use recorded " + tool + " version and host",
                )
            cargo = ["cargo", "--config", 'resolver.lockfile-path="Cargo.lock"']
            metadata = json.loads(
                subprocess.check_output(
                    [*cargo, "metadata", "--format-version", "1", "--locked", "--offline"],
                    env=env,
                    cwd=case,
                    timeout=300,
                )
            )
            who = doc["client"]
            (client,) = [
                x["id"]
                for x in metadata["packages"]
                if x["source"] == REGISTRY
                and x["name"] == who["name"]
                and x["version"] == who["version"]
            ]
            args = [*cargo, "check", "--lib", "--locked", "--offline", "--message-format=json"]
            if doc["target"]:
                args.extend(["--target", doc["target"]])
            result = subprocess.run(
                args, cwd=case, env=env, timeout=1200, text=True, capture_output=True
            )
            errors = set()
            client_ok = []
            finished = []
            for line in result.stdout.splitlines():
                event = json.loads(line)
                role = event["reason"]
                if role == "build-finished":
                    finished.append(event["success"])
                if (
                    role == "compiler-artifact"
                    and event["package_id"] == client
                    and set(event["target"]["kind"]) & {"lib", "rlib"}
                ):
                    client_ok.append(sorted(event["features"]))
                if role == "compiler-message" and event["message"]["level"] == "error":
                    require(
                        event["package_id"] == client
                        and set(event["target"]["kind"]) & {"lib", "rlib"},
                        "error outside client",
                    )
                    msg = event["message"]
                    for span in msg["spans"]:
                        if span["is_primary"] and (msg.get("code") or {}).get("code"):
                            errors.add(primary_error(event, span))
            passed = row["status"] == "pass"
            require(
                result.returncode == (0 if passed else 101)
                and finished == [passed]
                and client_ok == ([row["client_features"]] if passed else [])
                and errors == saved_errors(row),
                f"stock replay disagrees at {p.name} {result.stderr[-380:]}",
            )
            print("Replayed", p.relative_to(root), row["status"])


def verify(root, execute=False):
    doc = json.loads((root / "diagnosis.json").read_text())
    cases = validate(root, doc)
    if execute:
        replay(root, doc, cases)
    return doc, len(cases)


def saved():
    from archive import FROZEN, HERE, unpack

    expected = {
        "archive": "654a23fde96ba8cd6dda1ad447f308230947c957d5d1ffadc611e2b70f834184",
        "repairs": "dffa59bedcdd80ad1745c43106d082df58e4395361b33036965b3280971e2198",
    }
    with tempfile.TemporaryDirectory(prefix="locked-records-") as t:
        results = {}
        for name in expected:
            source = FROZEN if name == "archive" else HERE / "repairs.json.xz"
            require(
                hashlib.sha256(source.read_bytes()).hexdigest() == expected[name],
                "different data snapshot",
            )
            spec = HERE / ("archive-runs.json" if name == "archive" else "repair-runs.json")
            files = unpack(source, json.loads(spec.read_text()))
            for k, v in files.items():
                path = Path(t) / k
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(v)
            ledger = {}
            for k in sorted(files):
                if not k.endswith("/diagnosis.json"):
                    continue
                p = Path(t) / k
                doc, n = verify(p.parent)
                key = tuple(p.parts[-3:-1])
                ledger[key] = (doc, n)
            results[name] = ledger
        a, b = results.values()
        require(a.keys() == b.keys() and len(a) == 19, "missing replicated outcome")
        comparisons = 0
        for key in a:
            first = a[key][0]
            second = b[key][0]
            require(
                all(
                    first[k] == second[k]
                    for k in (
                        "client",
                        "coverage",
                        "groups",
                        "fixed",
                        "trials",
                        "target",
                        "audit",
                        "exit",
                    )
                ),
                "different results after feature testing",
            )
            comparisons += len(second["trials"])
        print(
            f"Verified {len(a)} paired comparisons and {comparisons} release selections in each run."
        )
        print("Independent projects in follow-up reports", sum(n for _, n in b.values()))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("report", nargs="?", type=Path)
    cli.add_argument("--replay", action="store_true", help="execute only trusted local examples")
    args = cli.parse_args()
    if args.report:
        _, n = verify(args.report, args.replay)
        print("Verified", n, "ordinary Cargo projects")
    else:
        require(not args.replay, "give an extracted report for replay")
        saved()
