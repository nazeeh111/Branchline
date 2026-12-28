#!/usr/bin/env python3
"""Check wide, isolated-probe reports without enumerating assignments.

This verifier binds the external input plan and checks the guard algebra and
projection/replay evidence. It cannot authenticate a compiler process or prove
the absence of interactions outside the isolated item model.
"""

import argparse
import itertools
import json
import re
from collections import Counter
from pathlib import Path

from family_sets import Sets
from replay import replay, require, signature, witness_dir


def normalized(path):
    plan = json.loads(path.read_text())
    plan.setdefault("features", [])
    plan.setdefault("targets", ["host"])
    plan.setdefault("support", "true")
    plan.setdefault("forward", {})
    plan.setdefault("default_features", True)
    for p in plan["probes"]:
        p.setdefault("when", "true")
    if not plan.get("consumers"):
        plan["consumers"] = [dict(id="consumer", probes=[p["id"] for p in plan["probes"]])]
    for c in plan["consumers"]:
        c.setdefault("support", "true")
        c.setdefault("probes", [])
        require("project" not in c and "source" not in c, "expected isolated probes")
    return plan


def unique(values):
    require(len(values) == len(set(values)), "duplicate input identity")
    return values


class Proof:
    def __init__(self, root, plan_path, report):
        self.root = root
        self.d = report
        self.family = report["family"]
        self.study = report["study"]
        self.runs = report["runs"]
        self.plan = p = normalized(plan_path)
        require(
            report["schema"] == "branchline/1"
            and report["evidence_version"] == 2
            and self.family["plan"] == p
            and p["schema"] == 1,
            "different report version or external plan",
        )
        require(
            not any(
                report["mode"].get(k)
                for k in (
                    "audit",
                    "direct",
                    "native_driver",
                    "observe_types",
                    "incremental",
                    "attribute",
                    "repair",
                    "share_features",
                )
            )
            and not self.study["audit"]
            and not self.study["skipped_audits"]
            and not self.study["disagreements"],
            "use verify.py for non-projecting, audited, instrumented or edited builds",
        )
        self.revs = unique([r["id"] for r in p["revisions"]])
        self.targets = unique(p["targets"])
        self.clients = unique([c["id"] for c in p["consumers"]])
        require(
            1 <= len(self.clients) <= 256
            and 1 <= len(self.targets) <= 16
            and 2 <= len(self.revs) <= 64
            and len(p["features"]) <= 48,
            "invalid dimensions",
        )
        require(
            [(root / path).resolve() for path in report["inputs"]["revisions"]]
            == [(plan_path.parent / r["path"]).resolve() for r in p["revisions"]]
            and report["inputs"]["clients"]
            == [{"project": None, "source": None}] * len(self.clients),
            "different checkout paths",
        )
        require(
            all(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_+.-]{0,127}", key) for key in p["features"]),
            "invalid feature name",
        )
        self.sets = Sets(p["features"])
        self.table = self.sets.translate(self.family["decision_nodes"])
        self.totals = Counter()
        self.support = {}
        self.demands = {}
        self.contexts = {}
        self.worlds = {}
        self.paths = set()
        self.bind_plan()

    def node(self, idx):
        require(type(idx) is int and 0 <= idx < len(self.table), "invalid decision reference")
        return self.table[idx]

    def run(self, idx):
        require(type(idx) is int and 0 <= idx < len(self.runs), "invalid run reference")
        return self.runs[idx]

    def region(self, given, expected):
        count, mask = self.sets.stats(expected)
        require(
            self.node(given["root"]) == expected and given["count"] == count,
            "wrong region or count",
        )
        require(
            (
                given["minimum"] is None
                if mask is None
                else sorted(given["minimum"]) == self.sets.flags(mask)
            ),
            "wrong minimum witness",
        )
        require(self.sets.formula(given["when"], self.table) == expected, "wrong region formula")
        return mask

    def bind_plan(self):
        s = self.sets
        p = self.plan
        self.forward = {k: s.formula(v) for k, v in p["forward"].items()}
        require(
            {k: self.node(v) for k, v in self.family["forward"].items()} == self.forward,
            "incorrect upstream feature formulas",
        )
        indices = {}
        aliases = []
        self.queries = self.family["queries"]
        bindings = {}
        for probe in p["probes"]:
            q = indices.setdefault(probe["body"], len(indices))
            if q == len(aliases):
                aliases.append([])
            aliases[q].append(probe["id"])
            require(probe["id"] not in bindings, "duplicated probe")
            bindings[probe["id"]] = (q, s.formula(probe["when"]))
        require(len(aliases) == len(self.queries), "wrong query count")
        for q, item in enumerate(self.queries):
            require(
                item["id"] == q
                and indices[item["body"]] == q
                and item["barrier"] is None
                and sorted(item["aliases"]) == sorted(aliases[q]),
                "unbound or non-isolated query",
            )
        global_support = s.formula(p["support"])
        require(len(self.family["clients"]) == len(self.clients), "wrong client count")
        for ci, c in enumerate(p["consumers"]):
            self.support[ci] = scope = s.intersect(global_support, s.formula(c["support"]))
            internal = self.family["clients"][ci]
            require(
                scope
                and internal["id"] == self.clients[ci]
                and not internal["source"]
                and not internal["project"],
                "invalid client",
            )
            self.region(internal["support"], scope)
            self.region(internal["needs_direct"], 0)
            needs = {}
            for name in unique(c["probes"]):
                q, when = bindings[name]
                needs[q] = s.union(needs.get(q, 0), s.intersect(when, scope))
            require(
                {str(q): g for q, g in needs.items()}
                == {k: self.node(g) for k, g in internal["demands"].items()},
                "wrong demand",
            )
            needs[None] = s.minus(scope, s.union(*needs.values()))
            self.demands[ci] = needs
        all_clients = s.union(*self.support.values())
        self.region(self.family["supported"], all_clients)
        remaining = all_clients
        for ref in self.study["contexts"]:
            region = self.node(ref)
            require(region and s.minus(region, remaining) == 0, "overlapping or empty context")
            first = s.stats(region)[1]
            exact = all_clients
            names = []
            for name, gate in sorted(self.forward.items()):
                if s.contains(gate, first):
                    exact = s.intersect(exact, gate)
                    names.append(name)
                else:
                    exact = s.minus(exact, gate)
            require(exact == region, "incomplete context")
            self.contexts[region] = names
            remaining = s.minus(remaining, region)
        require(
            len(self.contexts) <= self.d["mode"]["max_contexts"]
            and (not remaining or len(self.contexts) == self.d["mode"]["max_contexts"]),
            "unaccounted context budget",
        )
        self.pending = remaining

    def check_runs(self):
        for i, r in enumerate(self.runs):
            require(
                r["id"] == i
                and r["revision"] in self.revs
                and r["target"] in self.targets
                and r["role"] in ("batch", "replay", "reduce")
                and r["status"] in ("pass", "fail", "unknown")
                and not r.get("compiler_reads")
                and (r["status"] != "fail" or r["diagnostics"]),
                "invalid compiler record",
            )
            parent = r.get("compiler_parent")
            if parent is not None:
                prev = self.run(parent)
                require(
                    parent < i
                    and not r["wrapper"]
                    and prev["wrapper"]
                    and prev["role"] == "batch"
                    and prev["status"] != "unknown"
                    and r["role"] in ("batch", "reduce")
                    and all(
                        r[k] == prev[k] for k in ("revision", "target", "requested", "resolved")
                    )
                    and set(r["items"]) <= set(prev["items"])
                    and (r["role"] == "reduce" or len(r["items"]) < len(prev["items"])),
                    "invalid refinement parent",
                )
            elif r["role"] == "batch" and r["status"] != "unknown":
                require(r["wrapper"], "missing wrapper receipt")
            elif r["role"] == "replay":
                require(not r["wrapper"], "instrumented replay")
        require(len(self.runs) <= self.d["mode"]["max_checks"], "exceeded compiler budget")

    def world(self, w):
        s = self.sets
        ci, ri, ti = w["client"], w["revision"], w["target"]
        support = self.support[ci]
        require(
            self.node(w["support"]) == support and not w["quarantined"] and not w["direct"],
            "unmodeled world",
        )
        unvisited = s.intersect(support, self.pending)
        expected = {}
        for context, names in self.contexts.items():
            for q, need in self.demands[ci].items():
                zone = s.intersect(context, need)
                if zone:
                    expected[q, zone] = names
        if unvisited:
            expected[None, unvisited] = None
        failed = unknown = 0
        origins = {}
        for fact in w["facts"]:
            q = fact["query"]
            g = self.node(fact["guard"])
            require((q, g) in expected, "missing, duplicated or mis-scoped fact")
            names = expected.pop((q, g))
            if names is None:
                require(
                    fact["kind"] == "unresolved"
                    and fact["run"] is None
                    and fact["status"] == "unknown",
                    "unvisited context was credited",
                )
            else:
                require(fact["kind"] == ("item" if q is not None else "empty"), "wrong fact kind")
            if fact["status"] == "unknown":
                require(fact.get("reason"), "unexplained gap")
                unknown = s.union(unknown, g)
                continue
            r = self.run(fact["run"])
            src = self.revs.index(r["revision"])
            require(
                r["role"] == "batch"
                and r["status"] == fact["status"]
                and r["target"] == self.targets[ti]
                and not r["local"]
                and self.plan["revisions"][src]["path"] == self.plan["revisions"][ri]["path"]
                and r["requested"] == names
                and set(names) <= set(r["resolved"])
                and (q is None or q in r["items"]),
                "compiler result outside its validity context",
            )
            if r["status"] == "fail":
                require(
                    q is not None
                    and r["items"] == [q]
                    and any(e["query"] == q for e in r["diagnostics"]),
                    "failure was not isolated",
                )
                failed = s.union(failed, g)
            origins[q, g] = r
        require(not expected, "incomplete demand coverage")
        unknown = s.minus(unknown, failed)
        passed = s.minus(support, s.union(unknown, failed))
        require(
            all(
                self.node(w[k]) == v
                for k, v in [("passed", passed), ("failed", failed), ("unresolved", unknown)]
            ),
            "incorrect world partition",
        )
        self.totals["builds"] += s.stats(support)[0]
        self.totals["unknown_builds"] += s.stats(unknown)[0]
        self.worlds[ci, ri, ti] = (passed, failed, origins)

    def compare(self, row, execute):
        s = self.sets
        ci = self.clients.index(row["client"])
        ri = self.revs.index(row["candidate"])
        ti = self.targets.index(row["target"])
        require(ri and not row.get("observation"), "unexpected comparison")
        support = self.support[ci]
        self.region(row["support"], support)
        x, y, left = self.worlds[ci, 0, ti]
        a, b, right = self.worlds[ci, ri, ti]
        raw = s.intersect(x, b)
        confirmed = 0
        for w in row["witnesses"]:
            q = w["query"]
            condition = self.node(w["condition"]["root"])
            mask = self.region(w["condition"], condition)
            require(
                mask is not None
                and mask == w["mask"]
                and sorted(w["features"]) == s.flags(mask)
                and q is not None
                and not w["causes"]
                and not w.get("slice")
                and not w.get("repair")
                and w["path"] not in self.paths
                and re.fullmatch(r"witnesses/[0-9]+", w["path"]),
                "invalid minimum witness",
            )
            self.paths.add(w["path"])
            hits = [
                (zone, r)
                for (item, zone), r in right.items()
                if q == item and r["status"] == "fail" and s.intersect(zone, raw) == condition
            ]
            require(
                len(hits) == 1 and (q, hits[0][0]) in left,
                "unsupported replay region",
            )
            zone, error = hits[0]
            origin = left[q, zone]
            old = self.run(w["before"])
            new = self.run(w["after"])
            require(
                w["before"] < w["after"]
                and origin["status"] == "pass"
                and old["status"] == "pass"
                and new["status"] == "fail"
                and w["diagnostic"] in new["diagnostics"]
                and w["diagnostic"]["query"] == q
                and any(
                    d["query"] == q and signature(d) == signature(w["diagnostic"])
                    for d in error["diagnostics"]
                ),
                "wrong replay diagnostic",
            )
            for run, original, revision in [(old, origin, 0), (new, error, ri)]:
                require(
                    run["role"] == "replay"
                    and run["items"] == [q]
                    and run["client"] == ci
                    and sorted(run["local"]) == s.flags(mask)
                    and run["target"] == self.targets[ti]
                    and run["revision"] == self.revs[revision]
                    and run["requested"] == original["requested"]
                    and run["resolved"] == original["resolved"],
                    "wrong replay context",
                )
            if execute:
                case = witness_dir(self.root, w["path"])
                src = [(case / side / "src/lib.rs").read_bytes() for side in ("before", "after")]
                require(src[0] == src[1], "paired client changed")
                if not w["reductions"]:
                    body = self.family["queries"][q]["body"]
                    require(
                        src[0] == f"pub fn __bl_q{q}() {{\n{body}\n}}\n".encode(),
                        "different witness body",
                    )
                replay(self.root, w, row["target"], self.d, ci)
            confirmed = s.union(confirmed, condition)
        retained = s.intersect(x, a)
        repaired = s.intersect(y, a)
        both = s.intersect(y, b)
        missing = s.minus(support, s.union(retained, repaired, both, confirmed))
        for name, value in [
            ("retained", retained),
            ("repaired", repaired),
            ("still_failing", both),
            ("regressed", confirmed),
            ("unconfirmed", s.minus(raw, confirmed)),
            ("unresolved", missing),
        ]:
            self.region(row[name], value)
        require(
            s.intersect(s.formula(row["within_support"], self.table), support) == confirmed,
            "incorrect condition relative to support",
        )
        self.totals["regressions"] += s.stats(confirmed)[0]
        self.totals["unresolved_comparisons"] += s.stats(missing)[0]
        return ci, ri, ti

    def verify(self, execute):
        self.check_runs()
        keys = set(
            itertools.product(
                range(len(self.clients)), range(len(self.revs)), range(len(self.targets))
            )
        )
        pairs = {key for key in keys if key[1]}
        for world in self.study["worlds"]:
            key = (world["client"], world["revision"], world["target"])
            require(key in keys, "unexpected world")
            keys.remove(key)
            self.world(world)
        require(not keys, "missing world")
        for row in self.d["comparisons"]:
            key = self.compare(row, execute)
            require(key in pairs, "duplicate comparison")
            pairs.remove(key)
        require(not pairs, "missing comparison")
        t = self.totals
        t["classified"] = t["projected"] = t["builds"] - t["unknown_builds"]
        t["audit_checks"] = t["direct"] = 0
        t["cargo_checks"] = sum(r.get("compiler_parent") is None for r in self.runs)
        t["rustc_refinements"] = len(self.runs) - t["cargo_checks"]
        require(dict(t) == self.d["counts"], "incorrect coverage counts")
        code = (
            1
            if t["regressions"]
            else 3
            if t["unresolved_comparisons"] or not t["classified"]
            else 0
        )
        require(code == self.d["exit"], "incorrect release gate")
        return dict(
            status="verified",
            flags=len(self.plan["features"]),
            clients=len(self.clients),
            revisions=len(self.revs),
            checks=len(self.runs),
            witnesses=len(self.paths),
            counts=dict(t),
            decision_nodes=len(self.table) - 2,
            reverse_nodes=len(self.sets.nodes),
        )


def validate(root, plan, execute=False):
    return Proof(root, plan, json.loads((root / "report.json").read_text())).verify(execute)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--replay", action="store_true", help="execute trusted Cargo witnesses")
    args = parser.parse_args()
    print(json.dumps(validate(args.report, args.plan, args.replay), indent=2))
