"""Offline checks of each study shipped with the 0.4 distribution."""

import json
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "evaluation"
sys.path[:0] = [str(EVAL / "projects"), str(EVAL / "intervals"), str(EVAL), str(ROOT / "compiler")]
import check as project_check  # noqa: E402
import family_study  # noqa: E402
import impl_sets  # noqa: E402
import paired_checks  # noqa: E402
import query_values  # noqa: E402
import revisions  # noqa: E402
from inputs import digest  # noqa: E402
from replay import require  # noqa: E402
from test_controls import check_arm  # noqa: E402
from verify import validate  # noqa: E402

KINDS = [
    "sweep",
    "values",
    "suite",
    *("impl-" + name for name in impl_sets.CASES),
    *("project-" + name for name in project_check.CASES),
]


def read(path):
    return json.loads(path.read_text())


def projects(tree, name, expected, directory):
    info = project_check.inspect(tree, name)
    evidence = read(tree / "summary.json")
    published = read(directory / "projects.json")[name]
    require(
        info == evidence
        and published == {k: v for k, v in info.items() if k != "raw"}
        and digest(tree / "summary.json") == expected["summary_sha256"],
        "changed project results",
    )
    meta = read(tree / "metadata.json")
    require(
        meta["toolchain"]["rustc"].startswith("rustc 1.94.0 ")
        and "host: x86_64-unknown-linux-gnu" in meta["toolchain"]["rustc"],
        "wrong study compiler",
    )
    mapping = read(tree / "graph.json")
    records = read(tree / "trial-0/measurements.json")["arms"]
    for arm in ("hack", "grouped"):
        check_arm(project_check.CASES[name], mapping, arm, records[arm])


def implementations(tree, name, base):
    # Archive paths are relative to evaluation/intervals/fresh/<crate>.
    here = base / "intervals"
    src = Path("results") / name
    shutil.copytree(impl_sets.HERE / src, here / src)
    with patch.object(impl_sets, "HERE", here):
        results = impl_sets.inspect(name, tree / name)
    require(results == read(tree / name / "receipt.json"), "changed intervention results")
    reference = read(EVAL / "intervals/impl-sets/results.json")[name]
    # The original run used a different compiler build. Compare all
    # outcomes, source lines and controls, ignoring the per-run timestamps.
    for record in (results, reference):
        for c in record["clients"]:
            del c["sha256"]
    require(results == reference, "changed first-break attribution")


def suite(tree):
    revisions.inputs(tree, False)
    result = validate(tree / "analysis", [], False)
    require(
        result["audits"] == 544 and result["comparisons"] == dict(regressed=246, retained=266),
        "missing original suite coverage",
    )
    reference = EVAL / "results/separation"
    paired_checks.check_selection()
    for name in ("summary.json", "suite.json", "checks.json"):
        require(
            read(tree / "selection" / name) == read(reference / name),
            "replayed suite changed " + name,
        )


def values(tree):
    family_study.study("pulse", tree / "pulse", None, None)
    observed = {"pulse-broken": query_values.inspect("pulse-broken", tree / "pulse/family", None)}
    for name in ("pulse", "once_cell"):
        observed[name] = query_values.study(name, tree / ("typed-" + name), None, None)
    empty = tree / "exhausted"
    report = read(empty / "report.json")
    validate(empty, [], False)
    missing = query_values.verify(empty, report, read(empty / "values.json"))
    require(
        missing["missing"] == 36 and not missing["observed"] and not report["runs"],
        "incorrect result for the zero-budget control",
    )
    require(observed == read(tree / "values-summary.json"), "changed outcome records")
    reference = read(EVAL / "results/query-values/results.json")["cases"]
    require(
        reference == {name: dict(name=name, **r) for name, r in observed.items()},
        "observations differ from independent runs",
    )


def demo_results(root):
    suite = read(root / "selected/suite.json")
    require(
        suite["minimum_proven"]
        and len(suite["tests"]) == 1
        and suite["tests"][0]["features"] == ["compact", "metrics"]
        and suite["same_outcomes"] == [["published", "preserve"]]
        and len(suite["distinguished"]) == 2
        and (root / "selected/case-0000.json").is_file(),
        "changed test selection",
    )
    typed = root / "typed"
    data = read(typed / "report.json")
    records = read(typed / "values.json")
    page = (typed / "queries.html").read_text()
    viewer = json.loads(page.split('id="data">', 1)[1].split("</script>", 1)[0])
    counts = query_values.verify(typed, data, records)
    require(
        query_values.verify(typed, data, viewer["values"]) == counts
        and counts["observed"] == 36
        and not counts["missing"]
        and sorted(c["count"] for c in records["items"][0]["typeck"]) == [4, 20],
        "changed query result table",
    )
    query_values.observed_cases.inspect(typed, "pulse", False)
