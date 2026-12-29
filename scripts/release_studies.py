"""Verify 0.5.0 compiler query experiments using the pinned independent checks."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "evaluation"
sys.path[:0] = [str(EVAL / "projects"), str(EVAL), str(ROOT / "compiler")]
import client_study  # noqa: E402
import query_values  # noqa: E402
import schedule  # noqa: E402
from inputs import CASES  # noqa: E402
from replay import require  # noqa: E402

KINDS = [f"{prefix}-{name}" for prefix in ("observed", "scheduling") for name in CASES]


def read(path):
    return json.loads(path.read_text())


def verify(tree, kind, release):
    group, case = kind.split("-", 1)
    require(group in ("observed", "scheduling") and case in CASES, "unknown compiler study")
    saved = read(tree / "summary.json")
    if group == "observed":
        data = client_study.compare(tree, case, False)
        require(
            set(data) == {"fresh", "shared", "locality"}
            and data == saved == read(release / "owners.json")[case],
            "different query or profile counts",
        )
        for mode, row in data.items():
            require(
                row["profiled"] == row["functions"]
                and row["profiled_loads"] == row["loaded"]
                and (tree / mode / "owner-events.json").is_file(),
                "incomplete profile evidence",
            )
    else:
        data = schedule.audit(tree, case)
        timing = read(release / "timing.json")[case]
        require(
            data == saved
            and data["relative_throughput"] == timing["relative_throughput"]
            and [{k: obs["cpu"] for k, obs in trial.items()} for trial in data["trials"]]
            == timing["trials"],
            "different native timing or query results",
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
