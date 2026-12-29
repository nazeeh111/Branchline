#!/usr/bin/env python3
"""Check every guard and every observation of recorded query results by enumeration."""

import argparse
import hashlib
import json
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

import observed_cases
from query_graph import check_all, crosscheck, provider_events, read
from verify import expression, require, validate


def save(path, data):
    with path.open("x") as f:
        print(json.dumps(data, sort_keys=True, indent=2), file=f)


def masks(data, root):
    nodes = data["decision_nodes"]
    for mask in range(1 << len(data["features"])):
        p = root
        while p >= 2:
            node = nodes[p - 2]
            p = node["on" if mask & (1 << node["var"]) else "off"]
        if p:
            yield mask


def region(data, record):
    result = set(masks(data, record["root"]))
    least = min(result, key=lambda m: (m.bit_count(), m))
    expected = [v for i, v in enumerate(data["features"]) if least & (1 << i)]
    require(
        record["count"] == len(result) and record["minimum"] == expected,
        "incorrect region size or representative",
    )
    return result


def domain(plan, q, target):
    active = set()
    for m in range(1 << len(plan["features"])):
        flags = [n for i, n in enumerate(plan["features"]) if m & (1 << i)]
        for client in plan["consumers"]:
            if not (expression(plan["support"], flags) and expression(client["support"], flags)):
                continue
            if any(
                p["body"] == q["body"]
                and p["id"] in client["probes"]
                and expression(p["when"], flags)
                for p in plan["probes"]
            ):
                for revision in plan["revisions"]:
                    active.add((q["id"], target, client["id"], revision["id"], m))
    return active


def verify(root, report, result):
    p = report["family"]["plan"]
    names = p["features"]
    require(
        len(names) <= 12
        and result["schema"] == "branchline-values/1"
        and result["features"] == names
        and result["toolchain"] == report["toolchain"],
        "wrong compiler or inputs",
    )
    expected = {}
    provenance = Counter()
    by_body = report["family"]["queries"]
    demands = {(q["id"], target): domain(p, q, target) for q in by_body for target in p["targets"]}
    for run in report["runs"]:
        if not run.get("query_graph"):
            continue
        graph = read(root / "query-graphs" / (str(run["id"]) + ".json"))
        require(graph["schema"] == "branchline-dependencies/2", "missing native result evidence")
        for d in run["compiler_reads"]:
            qi = d["query"]
            client = p["consumers"][d["client"]]["id"]
            (owner,) = [g for g in graph["roots"] if g["query"] == qi]
            for kind, index in (("typeck", "typeck"), ("mir_borrowck", "borrowck")):
                k = graph["nodes"][owner[index]]["key"]
                value = owner[index + "_result"]
                for mask in masks(result, d["guard"]):
                    point = (qi, run["target"], client, run["revision"], mask)
                    key = (kind, point)
                    require(
                        key not in expected and point in demands[point[:2]],
                        "overlap or inadmissible observation",
                    )
                    expected[key] = (k, value)
                provenance[
                    (
                        kind,
                        qi,
                        run["target"],
                        client,
                        run["revision"],
                        k,
                        value,
                        run["id"],
                        owner[index],
                        d["guard"],
                    )
                ] += 1
    observed = {}
    used = Counter()
    stats = Counter()
    for row in result["items"]:
        qi, target = row["query"], row["target"]
        active = demands.pop((qi, target))
        require(
            row["aliases"] == by_body[qi]["aliases"] and row["requested"] == len(active),
            "incorrect query aliases or demand",
        )
        missing = set()
        for gap in row["unobserved"]:
            for rev in gap["revisions"]:
                for m in region(result, gap["condition"]):
                    point = (qi, target, gap["client"], rev, m)
                    require(point not in missing and point in active, "overlapping or inactive gap")
                    missing.add(point)
        require(
            row["without_result"] == len(missing) and row["observed"] == len(active - missing),
            "gap count",
        )
        for kind in ("typeck", "mir_borrowck"):
            seen = set()
            groups = set()
            for group in row[kind]:
                ident = group["key"], group["result"]
                require(ident not in groups, "equivalent group was split")
                groups.add(ident)
                count = 0
                for member in group["members"]:
                    key = (qi, target, member["client"], member["revision"])
                    scope = region(result, member["condition"])
                    merged = set()
                    for source in member["reads"]:
                        merged.update(masks(result, source["guard"]))
                        used[
                            (kind, *key, *ident, source["run"], source["node"], source["guard"])
                        ] += 1
                    require(merged == scope, "wrong union of demand conditions")
                    for m in scope:
                        point = (*key, m)
                        require(point not in seen, "overlapping answer")
                        observed[kind, point] = ident
                        seen.add(point)
                    count += len(scope)
                require(count and count == group["count"], "wrong bucket count")
            require(seen == active - missing, "lost a supported query demand")
            stats[kind] += len(groups)
        stats["observed"] += len(active - missing)
        stats["missing"] += len(missing)
    require(
        not any(demands.values()) and expected == observed and used == provenance,
        "altered result or link to a compiler event",
    )
    return dict(stats)


def invoke(binary, folder, *args):
    return json.loads(
        subprocess.check_output([binary, "values", folder, *map(str, args), "--json"])
    )


def check_controls(binary, root, data):
    # A result claim must be tied to the successful session that emitted it.
    with tempfile.TemporaryDirectory(prefix="bl-value-test-") as tmp:
        out = Path(tmp)
        graphs = out / "query-graphs"
        graphs.mkdir()
        for p in (root / "query-graphs").glob("*.json"):
            (graphs / p.name).write_bytes(p.read_bytes())
        load = None
        for batch in json.loads(subprocess.check_output([binary, "trace", root, "--json"]))[
            "batches"
        ]:
            for event in (batch["previous"] or {}).get("matches", []):
                if event["loaded"]:
                    load = (batch["run"], event["item"])
                    break
            if load:
                break
        require(load, "no paired load to challenge")
        i, item = load
        sidecar = graphs / f"{i}.json"
        original = sidecar.read_bytes()
        for case in ("hash", "missing", "probe", "support", "forward", "corrupt"):
            graph = json.loads(original)
            (owner,) = [v for v in graph["roots"] if v["query"] == item]
            report = read(root / "report.json")
            if case == "hash":
                owner["typeck_result"] = "0-0"
            elif case == "missing":
                del owner["borrowck_result"]
            elif case == "corrupt":
                owner["borrowck_result"] = "not-a-hash"
            elif case == "support":
                report["family"]["plan"]["support"] = "false"
            elif case == "probe":
                report["family"]["plan"]["probes"][0]["body"] = "let _ = false;"
            elif case == "forward":
                report["family"]["plan"]["forward"]["compact"] = "false"
            sidecar.write_text(json.dumps(graph))
            (out / "report.json").write_text(json.dumps(report))
            proc = subprocess.run([binary, "values", out, "--json"], capture_output=True)
            require(proc.returncode == 2, f"accepted damaged {case} or crashed")
    # Challenge the independent checker even when the combined counts agree.
    altered = json.loads(json.dumps(data))
    altered["items"][0]["typeck"][0]["members"][0]["reads"][0]["node"] += 1
    try:
        verify(root, read(root / "report.json"), altered)
    except ValueError:
        pass
    else:
        raise ValueError("accepted a different node with equal counts")


def study(name, root, binary, driver):
    if binary:
        cmd = [
            binary,
            "check",
            observed_cases.CASES[name],
            "--out",
            root,
            "--family-cache",
            "--audit",
            "--observe-types",
            "--driver",
            driver,
            "--trace-queries",
            "--profile-queries",
        ]
        proc = subprocess.run(cmd, text=True, capture_output=True)
        require(
            proc.returncode == 0,
            "original client failure: " + proc.stderr[-220:] + proc.stdout[-220:],
        )
    observed_cases.inspect(root, name, bool(binary))
    return inspect(name, root, binary)


def inspect(name, root, binary):
    if name == "pulse-broken":
        validate(root, [], False)
    report = read(root / "report.json")
    stats = check_all(root, report)
    if binary:
        save(root / "values.json", invoke(binary, root))
        if not (root / "providers.json").exists():
            save(root / "providers.json", provider_events(root))
    d = read(root / "values.json")
    require(
        crosscheck(root, report, read(root / "providers.json")) == stats["owners"],
        "missing compiler profile",
    )
    counts = verify(root, report, d)
    if binary:
        subprocess.run([binary, "trace", root, "0", "--html", root / "queries.html"], check=True)
        for item in d["items"]:
            filtered = invoke(binary, root, item["query"])
            require(
                filtered["items"][0]["query"] == item["query"]
                and filtered["items"][0]["observed"] == item["observed"],
                "filter changed coverage",
            )
    if name == "pulse":
        if binary:
            check_controls(binary, root, d)
        slot, stable = d["items"]
        widths = sorted(x["count"] for x in slot["typeck"])
        print("::notice title=Slot classes::" + json.dumps(widths))
        require(
            widths == [4, 20] and len(slot["mir_borrowck"]) == 1 and len(stable["typeck"]) == 1,
            "inferred slot classes changed",
        )
        (narrow,) = [x for x in slot["typeck"] if x["count"] == 4]
        for member in narrow["members"]:
            require(
                member["revision"] == "narrow"
                and member["condition"]["count"] == 2
                and all(mask & 1 for mask in region(d, member["condition"])),
                "wrong compact region",
            )
        require(counts["observed"] == 36 and not counts["missing"], "wrong Pulse demand count")
    if name == "pulse-broken":
        require(counts["missing"] == 3, "failed body got a fingerprint")
    if name == "once_cell":
        require(
            [[x["count"] for x in row["typeck"]] for row in d["items"]] == [[2, 2], [4]],
            "clone result did not split exactly once",
        )
    page = (root / "queries.html").read_text()
    content = json.loads(page.split('id="data">')[1].split("</script>")[0])
    require(verify(root, report, content["values"]) == counts, "web view differs from CLI")
    return dict(
        **counts,
        owners=stats["owners"],
        loaded=stats["typeck_loaded"],
        groups=[sorted(c["count"] for c in row["typeck"]) for row in d["items"]],
        output=hashlib.sha256((root / "values.json").read_bytes()).hexdigest(),
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("--binary", type=Path)
    p.add_argument("--driver", type=Path)
    args = p.parse_args()
    require(bool(args.binary) == bool(args.driver), "need both tools to regenerate")
    empty = args.folder / "exhausted"
    if args.binary:
        proc = subprocess.run(
            [
                args.binary,
                "check",
                observed_cases.CASES["pulse"],
                "--family-cache",
                "--driver",
                args.driver,
                "--trace-queries",
                "--max-checks",
                "0",
                "--out",
                empty,
            ],
            capture_output=True,
        )
        require(proc.returncode == 3, "budget zero produced a classification")
        save(empty / "values.json", invoke(args.binary, empty))
    empty_report = read(empty / "report.json")
    missing = verify(empty, empty_report, read(empty / "values.json"))
    require(
        missing["missing"] == 36 and not missing["observed"] and not empty_report["runs"],
        "unexecuted probes received results",
    )
    summary = {}
    for name in ("pulse", "once_cell", "pulse-broken"):
        if name == "pulse-broken":
            summary[name] = inspect(name, args.folder / "pulse/family", args.binary)
        else:
            summary[name] = study(name, args.folder / ("typed-" + name), args.binary, args.driver)
        print(
            "::notice title=Verified values::"
            + json.dumps(dict(name=name, **summary[name]), separators=(",", ":")),
            flush=True,
        )
    if args.binary:
        save(args.folder / "values-summary.json", summary)
    require(read(args.folder / "values-summary.json") == summary, "different result summary")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("::error title=Result check::" + str(e).replace("\n", " ")[:800], flush=True)
        raise
