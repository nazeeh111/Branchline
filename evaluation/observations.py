"""Independent finite interpretation of guarded method result observations."""

import re

from replay import replay, require, witness_dir

SCALARS = {"bool", "char", "f32", "f64"} | {
    sign + width for sign in ("i", "u") for width in ("8", "16", "32", "64", "128", "size")
}
SHAPES = SCALARS | {"adt", "ref", "mut-ref", "other", "f16", "f128"}


def receipts(report, key):
    ci, ri, ti = key
    (world,) = [
        item
        for item in report["study"]["worlds"]
        if (item["client"], item["revision"], item["target"]) == key
    ]
    result = {}
    for fact in world["facts"]:
        if fact["kind"] != "item" or fact["status"] != "pass":
            continue
        run = report["runs"][fact["run"]]
        q = fact["query"]
        body = report["family"]["queries"][q]["body"].encode()
        (read,) = [
            r
            for r in run["compiler_reads"]
            if (r["client"], r["query"], r["guard"]) == (ci, q, fact["guard"])
        ]
        for item in read["methods"]:
            start, end = item["start"], item["end"]
            require(0 <= start < end <= len(body), "invalid call offsets")
            call = body[start:end].decode()
            require(item["name"] in call and item["shape"] in SHAPES, "invalid method observation")
            k = (q, fact["guard"], start, end, item["name"])
            require(k not in result, "duplicated method observation")
            result[k] = (run["id"], item)
    return result


def check_example(root, report, key, change, names, execute):
    ci, ri, ti = key
    sample = change["example"]
    method = change["site"]
    kind = method["shape"]
    ty = {"ref": "&_", "mut-ref": "&mut _"}.get(kind, kind)
    require(kind in SCALARS | {"ref", "mut-ref"}, "unsupported constraint")
    q = change["query"]
    src = report["family"]["queries"][q]["body"].encode()
    start, end = method["start"], method["end"]
    expression = src[start:end]
    body = (
        src[:start] + f"::core::convert::identity::<{ty}>(".encode() + expression + b")" + src[end:]
    )
    require(
        re.fullmatch(r"witnesses/observed-[0-9]+", sample["path"])
        and sample["body"].encode() == body
        and sorted(sample["features"])
        == names[sample["mask"]]
        == sorted(change["condition"]["minimum"]),
        "incorrect generated type constraint",
    )
    plan = report["family"]["plan"]
    target = plan["targets"][ti]
    for side, idx, source_run, verdict in [
        ("before", 0, change["old_run"], "pass"),
        ("after", ri, change["new_run"], "fail"),
    ]:
        run = report["runs"][sample[side]]
        origin = report["runs"][source_run]
        require(
            run["role"] == "type-probe"
            and run["client"] == ci
            and run["items"] == [q]
            and run["status"] == verdict
            and run["revision"] == plan["revisions"][idx]["id"]
            and run["target"] == target
            and run["local"] == sample["features"]
            and run["requested"] == origin["requested"]
            and run["resolved"] == origin["resolved"],
            "type probe inputs or verdicts differ",
        )
        if execute:
            saved = witness_dir(root, sample["path"]) / side / "src/lib.rs"
            require(
                saved.read_bytes() == f"pub fn __bl_q{q}() {{\n".encode() + body + b"\n}\n",
                "generated probe source drift",
            )
    diag = sample["diagnostic"]
    first = src[:start].count(b"\n") + 2
    require(
        sample["before"] < sample["after"]
        and diag["query"] == q
        and diag["code"] == "E0308"
        and first <= diag["line"] <= first + expression.count(b"\n")
        and diag in report["runs"][sample["after"]]["diagnostics"],
        "type probe diagnostic drift",
    )
    if execute:
        replay(root, sample, target, report, ci)


def verify_observations(root, report, row, key, retained, names, holds, check_region, execute):
    data = row.get("observation")
    require(bool(data) == bool(report["mode"].get("observe_types")), "missing type comparison")
    if not data:
        return
    require(report["mode"]["native_driver"], "observations require native reads")
    ci, _, ti = key
    old = receipts(report, (ci, 0, ti))
    new = receipts(report, key)
    paired, changed = set(), set()
    expected = {}
    for k in old.keys() & new.keys():
        a, site = old[k]
        b, now = new[k]
        if "other" in (site["shape"], now["shape"]):
            continue
        region = {m for m in retained if holds(k[1], m)}
        paired.update(region)
        if region and site["shape"] != now["shape"]:
            changed.update(region)
            expected[(a, b, k[0], *k[2:])] = (site, now["shape"], region)
    check_region(data["paired"], paired)
    check_region(data["changed"], changed)
    check_region(data["without_pair"], retained - paired)
    for item in data["differences"]:
        m = item["site"]
        k = (item["old_run"], item["new_run"], item["query"], m["start"], m["end"], m["name"])
        require(k in expected, "unexpected observed difference")
        before, after, region = expected.pop(k)
        require(m == before and item["now"] == after, "type categories disagree with receipts")
        check_region(item["condition"], region)
        if item["example"] is None:
            require(item["note"], "unexplained missing generated probe")
        else:
            require(
                item["example"]["mask"] in region and not item["note"], "out-of-scope type probe"
            )
            check_example(root, report, key, item, names, execute)
    require(not expected, "omitted method result change")
