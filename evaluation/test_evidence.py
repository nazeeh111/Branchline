#!/usr/bin/env python3
"""Adversarial evidence checks. Run from the repository root with the CLI path."""

import json
import subprocess
import sys
import tempfile
from copy import deepcopy
from pathlib import Path

from replay import replay
from verify import check_control, require, validate

HERE = Path(__file__).resolve().parent


def reject(reason, action):
    try:
        action()
    except ValueError as exc:
        require(reason in str(exc), f"expected {reason!r}, received {exc!r}")
        print("Rejected", reason)
    else:
        raise AssertionError(f"accepted invalid evidence: {reason}")


def trial(binary, directory, plan, name, code, *options):
    folder = directory / name
    src = directory / (name + ".json")
    src.write_text(json.dumps(plan))
    proc = subprocess.run([binary, "check", src, "--out", folder, *options], capture_output=True)
    require(proc.returncode == code, str(proc.stdout + proc.stderr))
    validate(folder, [], False)
    return folder, json.loads((folder / "report.json").read_text())


def mutated(path, data, reason):
    original = (path / "report.json").read_bytes()
    try:
        (path / "report.json").write_text(json.dumps(data))
        reject(reason, lambda: validate(path, [], False))
    finally:
        (path / "report.json").write_bytes(original)


def joint_checks(binary, temp, base):
    initial = "#[derive(Default)] pub struct Label;\n"
    (temp / "old/src/lib.rs").write_text(initial)
    (temp / "new/src/lib.rs").write_text(
        initial
        + "impl From<u8> for Label { fn from(_:u8)->Self{Label} }\n"
        + "impl From<u16> for Label { fn from(_:u16)->Self{Label} }\n"
    )
    plan = dict(
        base, probes=[dict(id="from", body="let _: api::Label=From::from(Default::default());")]
    )
    folder, data = trial(binary, temp, plan, "combined", 1, "--attribute", "--audit")
    validate(folder, [], True, edits=True)

    def joint(report):
        (record,) = [c for c in report["comparisons"][0]["witnesses"][0]["causes"] if c["verified"]]
        return record

    proof = joint(data)
    sites = proof["impl_set"]["sites"]
    require(
        len(sites) == 2 and all(s["retained"] for s in sites), "missing individual reproductions"
    )
    for index, reason in enumerate(
        [
            "invalid retained control index",
            "invalid implementation or overlapping range",
            "no separately reproduced implementation",
            "implementation edit disagrees",
            "individual restoration changed the client",
        ]
    ):
        altered = deepcopy(data)
        record = joint(altered)
        selected = record["impl_set"]["sites"]
        if index == 0:
            selected[1]["retained"] = selected[0]["retained"]
        elif index == 1:
            selected[1]["range"] = selected[0]["range"]
        elif index == 2:
            for s in selected:
                s["retained"] = None
        elif index == 3:
            del record["impl_set"]
        else:
            altered["runs"][selected[0]["retained"]]["diagnostics"][0]["label"] = "other error"
        mutated(folder, altered, reason)
    changed = deepcopy(data)
    joint(changed)["impl_set"]["sites"][1]["key"] = "From < u32 > for Label"
    original = (folder / "report.json").read_bytes()
    try:
        (folder / "report.json").write_text(json.dumps(changed))
        reject(
            "selected source is not the indicated implementation",
            lambda: validate(folder, [], True, edits=True),
        )
    finally:
        (folder / "report.json").write_bytes(original)


def checks(binary, temp):
    for rev, ty in [("old", "u16"), ("new", "u8")]:
        crate = temp / rev
        (crate / "src").mkdir(parents=True)
        (crate / "Cargo.toml").write_text(
            '[package]\nname="bl_input"\nversion="1.0.0"\nedition="2021"\n'
        )
        (crate / "src/lib.rs").write_text("pub fn word()->" + ty + "{ 0 }\n")
    base = dict(
        schema=1, package="bl_input", revisions=[dict(id=r, path=r) for r in ("old", "new")]
    )
    body = "let _: u16=api::word();"
    plan = dict(base, probes=[dict(id="call", body=body)])
    path, report = trial(binary, temp, plan, "cause", 1, "--attribute")
    # Successful deletion records bind the accepted pair and the exact bytes
    # of the final program. Disturb the pair and the span independently.
    reduce_plan = dict(base, probes=[dict(id="reduced", body="let é = 9;\n" + body)])
    reduced, trace = trial(binary, temp, reduce_plan, "deletion", 1)
    validate(reduced, [], True)
    witness = trace["comparisons"][0]["witnesses"][0]
    require(witness["reductions"] == 1 and len(witness["removals"]) == 1, "no deletion receipt")
    altered = deepcopy(trace)
    altered["comparisons"][0]["witnesses"][0]["removals"][0]["before"] = witness["after"]
    mutated(reduced, altered, "missing or incorrect reduction trace")
    witness["removals"][0]["range"]["start"] = 1
    (reduced / "report.json").write_text(json.dumps(trace))
    reject("different witness body", lambda: validate(reduced, [], True))
    validate(path, [], True, edits=True)
    partial = deepcopy(report)
    w = partial["comparisons"][0]["witnesses"][0]
    cause = next(c for c in w["causes"] if c["verified"])
    cause.update(control=w["after"], intervention=w["before"], restored=w["after"])
    mutated(path, partial, "invalid intervention sequence")

    _, skipped = trial(binary, temp, plan, "skipped", 3, "--audit", "--max-direct", "0")
    require(skipped["counts"]["unresolved_comparisons"] == 1, "skipped projection was credited")

    consumers = []
    for name in ("alpha", "beta"):
        (temp / (name + ".rs")).write_text("pub fn read() { let _ = api::word(); }\n")
        consumers.append(dict(id=name, source=name + ".rs"))
    copies, substitute = trial(binary, temp, dict(base, consumers=consumers), "clients", 0)
    worlds = substitute["study"]["worlds"]
    worlds[0]["facts"][0]["run"] = worlds[1]["facts"][0]["run"]
    mutated(copies, substitute, "evidence for a different client")

    joint_checks(binary, temp, base)

    # The same ambiguous method name can come from two different traits.
    # Require both the method and the candidates when a report claims a slice.
    (temp / "old/src/lib.rs").write_text("pub trait List {}")
    (temp / "new/src/lib.rs").write_text("pub trait List { fn show(&self) {} }")
    client = temp / "catalogue"
    (client / "src").mkdir(parents=True)
    (client / "Cargo.toml").write_text(
        '[package]\nname="catalogue"\nversion="1.0.0"\nedition="2021"\n[dependencies]\nbl_input="1"\n'
    )
    (client / "src/lib.rs").write_text(
        "trait Render {fn show(&self);}\nfn demo<T:bl_input::List + Render>(x:T){x.show();}\n"
    )
    inputs = dict(
        base, consumers=[dict(id="full", project=dict(package="catalogue", path="catalogue"))]
    )
    amb, data = trial(binary, temp, inputs, "ambiguity", 1, "--attribute", "--repair")
    validate(amb, [], True, edits=True)
    witness = data["comparisons"][0]["witnesses"][0]
    require(witness["causes"][0]["verified"], "missing trait intervention")
    for field, value in (("file", "another.rs"), ("line", 99), ("column", 15)):
        shifted = deepcopy(witness)
        shifted["diagnostic"][field] = value
        reject("downstream diagnostic changed", lambda: replay(amb, shifted, "host", data, 0))
    require(witness["repair"]["replacement"] == "Render::show(&x)", "incorrect qualified call")
    swapped = deepcopy(data)
    swapped["mode"]["max_witnesses"] = 0
    mutated(amb, swapped, "witness budget")
    swapped = deepcopy(data)
    swapped["comparisons"][0]["witnesses"][0]["reductions"] = 1
    mutated(amb, swapped, "unsubstantiated reduction count")
    forged = deepcopy(data)
    forged["comparisons"][0]["witnesses"][0]["repair"]["replacement"] = "List::show(&x)"
    mutated(amb, forged, "incorrect trait call repair")
    forged = deepcopy(data)
    proof = forged["comparisons"][0]["witnesses"][0]["repair"]
    proof["checks"][-1] = proof["checks"][0]
    mutated(amb, forged, "incorrect repair order")
    patch_path = amb / witness["repair"]["patch"]
    original_patch = patch_path.read_bytes()
    try:
        patch_path.write_bytes(original_patch + b"extra\n")
        reject("repair patch drift", lambda: validate(amb, [], True, edits=True))
    finally:
        patch_path.write_bytes(original_patch)
    w_after = witness["slice"]["after"]
    data["runs"][w_after]["diagnostics"][0]["trait_candidates"] = ["List", "Other"]
    mutated(amb, data, "slice changed the diagnostic")
    # Only compiler-identified uses may move with a default method. A second,
    # unrelated type calls a method with exactly the same spelling.
    calls = (
        "pub trait List { fn show(&self) {} }\n"
        "pub fn list<T:List>(t:T){ t.show(); }\n"
        "struct Other; impl Other { fn show(&self) {} }\n"
        "pub fn other(){ Other.show(); }\n"
    )
    (temp / "new/src/lib.rs").write_text(calls)
    group, report = trial(binary, temp, inputs, "rename", 1, "--attribute")
    validate(group, [], True, edits=True)
    witness = report["comparisons"][0]["witnesses"][0]
    (rename,) = [c["rename"] for c in witness["causes"] if c["verified"]]
    (site,) = rename["calls"]
    require(site["line"] == 2, "wrong use of show")
    extra = calls.index("Other.show") + len("Other.")
    site.update(line=4, range=dict(start=extra, end=extra + 4))
    (group / "report.json").write_text(json.dumps(report))
    reject(
        "rename sites differ from compiler errors", lambda: validate(group, [], True, edits=True)
    )

    (temp / "old/src/lib.rs").write_text("pub fn word()->u16{ 0 }\n")

    # Fail in the dependency itself with exactly the downstream's former E0308.
    (temp / "new/src/lib.rs").write_text("pub fn word()->u8 { let _:u16=0u8; 0 }\n")
    reject("selected dependency did not compile", lambda: validate(path, [], True))
    hack = json.loads((HERE / "results/linux/bytes-hack-1.json").read_text())
    workspace = json.loads((HERE / "results/linux/bytes-workspace-1.json").read_text())
    reject("control identity mismatch", lambda: check_control(hack, "workspace"))
    reject(
        "unexpected workspace job count",
        lambda: check_control(dict(workspace, jobs=20), "workspace"),
    )
    hack["cargo hack --version"] = "cargo-hack 0.0.1"
    reject("unexpected cargo-hack version", lambda: check_control(hack, "hack"))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="branchline-evidence-") as work:
        checks(Path(sys.argv[1]).resolve(), Path(work))
    print("All evidence checks passed.")
