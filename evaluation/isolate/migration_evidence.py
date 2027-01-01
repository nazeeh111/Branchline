"""Rebuild client migrations from source ranges and replay both releases independently."""

import re
import tempfile
import tomllib
from pathlib import Path

from project_evidence import cargo_check, errors, trial
from sources import git, restore, snapshot, variable
from verify import require

ROLES = ["migration-original", "migration-patched", "migration-reverse"]
IDENT = r"[A-Za-z_][A-Za-z0-9_]*"


def adapter_text(item, base, package):
    a, b = item["start"], item["end"]
    name = item["name"]
    module = item["module"]
    deps = item["imports"]
    donor = base["src/lib.rs"]
    require(
        item["donor"] == "src/lib.rs"
        and 0 <= a < b <= len(donor)
        and b - a <= 16384
        and re.fullmatch(IDENT, name)
        and re.fullmatch(IDENT, item["alias"])
        and module == "__branchline_" + name
        and deps == sorted(set(deps))
        and all(
            re.fullmatch(IDENT + "(?:::" + IDENT + ")+", s)
            and s.split("::")[0] in (item["alias"], "std", "core")
            for s in deps
        ),
        "unexpected adapter source or import",
    )
    code = donor[a:b].decode()
    require(
        re.match(r"pub\s+(?:const\s+)?fn\s+" + name + r"\b", code) and code.endswith("}"),
        "unexpected function range",
    )
    body = f"\n// Adapted from {package}::{name} in the baseline. Review license and behavior.\nmod {module} {{\n"
    if deps:
        body += "".join("    use " + s + ";\n" for s in deps) + "\n"
    body += "".join(("    " + line if line else "") + "\n" for line in code.split("\n"))
    return body + "}\n"


def reconstruct(record, files, base, refs, package):
    changes = record["changes"]
    adapters = record["adapters"]
    require(changes and len(changes) <= 144 and len(adapters) <= 16, "unsupported migration size")
    diagnostics = [
        e
        for r in refs
        if r["revision"] == "candidate" and r["status"] == "fail"
        for e in r["diagnostics"]
    ]
    require(diagnostics, "missing failed consumer")
    suffix = {}
    by_key = {}
    for a in adapters:
        p = a["file"]
        suffix[p] = suffix.get(p, "") + adapter_text(a, base, package)
        key = (p, a["module"])
        require(
            key not in by_key and a["module"].encode() not in files[p], "adapter name collision"
        )
        by_key[key] = a
    added = set()
    used = set()
    bound = set()
    result = files.copy()
    offsets = {}
    for c in sorted(changes, key=lambda c: (c["path"], c["start"]), reverse=True):
        file = c["path"]
        a, b = c["start"], c["end"]
        src = files[file]
        require(
            variable(file)
            and file.endswith(".rs")
            and 0 <= a <= b <= offsets.get(file, len(src))
            and src[a:b] == c["original"].encode(),
            "changed or overlapping migration range",
        )
        offsets[file] = a
        replacement = c["replacement"]
        if c["kind"] == "adapter":
            require(
                a == b == len(src) and file not in added and replacement == suffix.get(file),
                "incorrect appended module",
            )
            added.add(file)
        else:
            require(a < b, "empty edit")
            line = src[:a].count(b"\n") + 1
            sites = [
                (j, e)
                for j, e in enumerate(diagnostics)
                if e.get("source_path") == file and e["line"] == line
            ]
            if c["kind"] == "redirect":
                key = (file, replacement)
                require(key in by_key, "missing adapter provenance")
                item = by_key[key]
                name = item["name"]
                token = re.match(
                    rb"[ \t]*::[ \t]*(" + re.escape(name.encode()) + rb")\s*\(", src[b:]
                )
                require(c["original"] == item["alias"] and token, "wrong redirected function")
                column = len(src[: b + token.start(1)].rsplit(b"\n", 1)[-1].decode()) + 1
                found = {
                    j
                    for j, e in sites
                    if e["code"] == "E0425"
                    and "`" + name + "`" in e["message"]
                    and e["column"] == column
                }
                for run in refs:
                    if run["revision"] != "candidate" or not any(
                        diagnostics[j] in run["diagnostics"] for j in found
                    ):
                        continue
                    require(
                        f" -> {item['alias']} (" in run["dependency_edge"],
                        "wrong dependency spelling",
                    )
                    (old,) = [
                        r
                        for r in refs
                        if r["client"] == run["client"] and r["revision"] == "baseline"
                    ]
                    require(set(item["features"]) <= set(old["resolved"]), "inactive donor feature")
                used.add(key)
            else:
                require(c["kind"] == "qualify", "unrecognized client edit")
                parsed = re.fullmatch(
                    r"((?:r#)?" + IDENT + r")\.(" + IDENT + r")\(\)", c["original"]
                )
                require(parsed, "wrong receiver")
                receiver, method = parsed.groups()
                column = len(src[:a].rsplit(b"\n", 1)[-1].decode()) + len(receiver) + 2
                found = {
                    j
                    for j, e in sites
                    if e["code"] == "E0034"
                    and e["column"] == column
                    and f"`{method}`" in e["label"]
                    and any(
                        replacement == f"{t}::{method}(&{receiver})" for t in e["trait_candidates"]
                    )
                }
            require(found, "unbound downstream edit")
            bound.update(found)
        result[file] = result[file][:a] + replacement.encode() + result[file][b:]
    require(
        added == set(suffix) and used == set(by_key) and len(bound) == len(diagnostics),
        "incomplete source provenance",
    )
    return result


def controls(d, comparison, item):
    plan = comparison["family"]["plan"]
    consumers = plan["consumers"]
    expected = [
        (i, side["id"])
        for i, c in enumerate(consumers)
        if c["project"]["path"] == item["client"]
        for side in plan["revisions"]
    ]
    goals = item["goals"]
    runs = item["runs"]
    require(
        len(goals) == len(expected) > 0
        and len(runs) == 3 * len(goals)
        and all(item[k] == comparison["toolchain"][k] for k in ("cargo", "rustc")),
        "missing migration check",
    )
    references = []
    for j, (g, (i, rev)) in enumerate(zip(goals, expected, strict=True)):
        r = comparison["runs"][g["reference"]]
        row = d["comparisons"][i]
        failed = (row["regressed"] if rev == "candidate" else row["repaired"]) or row[
            "still_failing"
        ]
        flags = row["features"]
        mask = sum(1 << n for n, k in enumerate(plan["features"]) if k in flags)
        require(
            r["id"] == g["reference"]
            and r["client"] == i == g["client"]
            and r["revision"] == rev
            and r["role"] == "direct"
            and not r["wrapper"]
            and r["compiler_parent"] is None
            and r["status"] == ("fail" if failed else "pass")
            and r["local"] == flags
            and r["target"] == row["target"]
            and r["dependency_edge"]
            and not r["items"]
            and g["mask"] == mask
            and g["trials"] == [j + k * len(goals) for k in range(3)],
            "wrong consumer or release in migration control",
        )
        packages = [p for p in tomllib.loads(g["lock"])["package"] if not p.get("source")]
        for package in (d["package"], row["project"]["package"]):
            (entry,) = [p for p in packages if p["name"] == package]
            require(
                package + " " + entry["version"] in r["dependency_edge"], "changed package version"
            )
        for phase, slot in enumerate(g["trials"]):
            observed = runs[slot]
            trial(observed, slot, ROLES[phase], r)
            require(
                observed["status"] == ("pass" if phase == 1 else r["status"]), "client patch failed"
            )
            if observed["status"] == "fail":
                require(errors(r) == errors(observed), "different consumer errors after reversal")
        references.append(r)
    return references


def verify_migrations(root, data, comparison, replay):
    reports = data.get("migrations", [])
    desired = []
    if data.get("migrate") and data["exit"] == 1 and not data["unresolved"]:
        require(
            data["method"] == "projects"
            and comparison["exit"] == 1
            and not comparison["study"]["disagreements"]
            and not comparison["study"]["skipped_audits"]
            and not data["discovery"]["partial"],
            "unsafe migration",
        )
        failed = {row["project"]["path"] for row in data["comparisons"] if row["regressed"]}
        desired = [i for i, p in enumerate(data["discovery"]["projects"]) if p["path"] in failed]
    require(desired == [v["index"] for v in reports], "omitted client or unexpected migration")
    files = set()
    for item in reports:
        index = item["index"]
        require(item["client"] == f"inputs/client-{index:03}", "changed client")
        if item["file"] is None:
            require(
                item.get("reason") and not item.get("diff") and not item.get("changes"),
                "withheld patch exported",
            )
            continue
        require(
            item["file"] == f"migration-{index:03}.patch" and not item.get("reason"),
            "bad migration path",
        )
        files.add(item["file"])
        diff = (root / item["file"]).read_bytes()
        require(diff == item["diff"].encode(), "client patch drift")
        refs = controls(data, comparison, item)
        orig = snapshot(root / item["client"])
        endpoints = {rev["id"]: snapshot(root / rev["path"]) for rev in data["seed"]["revisions"]}
        result = reconstruct(item, orig, endpoints["baseline"], refs, data["package"])
        with tempfile.TemporaryDirectory(prefix="migration replay ") as folder:
            tmp = Path(folder).resolve()
            dst = tmp / "client"
            restore(dst, orig)
            for name, inputs in endpoints.items():
                restore(tmp / name / "api", inputs)
            for phase, expected in enumerate([orig, result, orig]):
                if phase:
                    git(dst, diff, phase == 2)
                require(snapshot(dst) == expected, "unexpected client bytes")
                if replay:
                    for g in item["goals"]:
                        run = item["runs"][g["trials"][phase]]
                        sub = tmp / run["revision"]
                        cargo_check(
                            root, sub, comparison, g["lock"], run, client_override=snapshot(dst)
                        )
                        require(
                            snapshot(sub / "api") == endpoints[run["revision"]],
                            "migration changed upstream",
                        )
        print(
            "Verified downstream migration",
            item["client"],
            "across",
            len(item["goals"]),
            "release builds",
            flush=True,
        )
    require(files == {p.name for p in root.glob("migration-*.patch")}, "undeclared migration")
