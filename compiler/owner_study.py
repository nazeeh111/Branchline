#!/usr/bin/env python3
"""Cross-check compiler function results on the complete, original client libraries."""

import json
import os
import sys
import tempfile
from pathlib import Path


def wrapper():
    rustc, *cmd = sys.argv[1:]
    source = Path(os.environ["BL_OWNER_CLIENT"])
    if (
        os.environ.get("CARGO_MANIFEST_DIR") == str(source)
        and "--crate-type" in cmd
        and cmd[cmd.index("--crate-type") + 1] == "lib"
        and "--emit=dep-info,metadata" in cmd
        and str(source / "src/lib.rs") in cmd
    ):
        # Keep the original Cargo file names and source bytes. Only the
        # isolated client, a dependency of an empty check root, is instrumented.
        (pos,) = [
            i for i, a in enumerate(cmd) if i and cmd[i - 1] == "-C" and a.startswith("metadata=")
        ]
        cmd[pos] = "metadata=branchline_observed_client"
        assert not any("incremental=" in a for a in cmd)
        cmd.extend(["-C", "incremental=" + os.environ["BL_OWNER_CACHE"]])
        rustc = os.environ["BL_OWNER_DRIVER"]
        os.environ["BRANCHLINE_QUERY_DIR"] = os.environ["BL_OWNER_RECEIPT"]
    os.execvp(rustc, [rustc, *cmd])


if __name__ == "__main__" and "BL_OWNER_CLIENT" in os.environ:
    wrapper()

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evaluation/projects"))
import control  # noqa: E402
from check import verdict  # noqa: E402
from inputs import CASES, prepare, require, source_hashes, write  # noqa: E402


def record(root):
    lines = (root / "owners.tsv").read_text().splitlines()
    assert lines.pop(0) == "branchline-owners-v1"
    footer, *values = lines.pop().split("\t")
    assert (
        footer == "T" and int(values[0]) == len(lines) and len(values) == 4 and not int(values[3])
    )
    units = {}
    for line in lines:
        category, key, *fields = line.split("\t")
        assert category == "O" and len(fields) == 13 and key not in units
        units[key] = fields
    return units


def measure(case, work, out, driver):
    name = CASES[case]
    paths = [control.project(work, name, i) for i, _ in enumerate(name["versions"])]
    mapping = control.observe(work, name, paths)
    write(out / "mapping.json", mapping)
    builds = []
    for i, path in enumerate(paths):
        choices, owners = control.groups(name, i, mapping[i])
        for mask in sorted(set(owners)):
            builds.append((i, mask, path, choices[mask]))
    summary = {}
    previous = None
    reference = {}
    for mode in ("fresh", "shared", "stock"):
        totals = dict(
            functions=0,
            computed=0,
            loaded=0,
            green=0,
            borrowck=0,
            feature_loads=0,
            revision_loads=0,
            unpaired=0,
            failed=0,
        )
        for step, (ri, mask, path, resolution) in enumerate(builds):
            folder = out / mode / str(step)
            folder.mkdir(parents=True)
            if mode != "stock":
                for flag in ("trace-queries", "project-owners"):
                    (folder / flag).touch()
                cache = work / ("cache" if mode == "shared" else f"cache-{step}")
                os.environ.update(
                    BL_OWNER_CACHE=str(cache),
                    BL_OWNER_DRIVER=str(driver),
                    BL_OWNER_CLIENT=str(path[1]),
                    BL_OWNER_RECEIPT=str(folder),
                    RUSTC_WRAPPER=str(Path(__file__).resolve()),
                )
            else:
                os.environ.update(RUSTC_WRAPPER="")
            cmd = ["cargo", *control.CHECK, *control.flags(name, mask)]
            p, t = control.invoke(path[0], cmd, work / ("target-" + mode), (0, 101))
            events = control.events(p.stdout, path)
            control.bind_commands(name, p.stderr, events, "grouped", path[1])
            (event,) = events
            errors = verdict(name, mask, resolution, event)
            write(
                folder / "check.json",
                dict(ri=ri, mask=mask, errors=errors, features=resolution, events=event, timing=t),
            )
            if mode == "fresh":
                reference[step] = (errors, folder)
            require(reference[step][0] == errors, "stock and instrumented compilation differ")
            if errors:
                assert not (folder / "owners.tsv").exists()
                totals["failed"] += 1
                previous = None
                continue
            if mode == "stock":
                continue
            raw = record(folder)
            if mode == "shared":
                compare = record(reference[step][1])
                require(raw.keys() == compare.keys(), "missing or different compiler owner")
                for key in raw:
                    require(raw[key][:7] == compare[key][:7], f"different answers for {key}")
            for key, v in raw.items():
                totals["functions"] += 1
                totals["computed"] += int(v[7])
                totals["green"] += int(v[8] == "green")
                totals["loaded"] += int(v[9])
                totals["borrowck"] += int(v[10])
                if v[9] == "1":
                    assert mode == "shared" and v[7] == "0"
                    if previous is None or key not in previous[0]:
                        totals["unpaired"] += 1
                    else:
                        assert previous[0][key][5] == v[5]
                        totals["feature_loads"] += int(previous[1][0] != resolution[0])
                        totals["revision_loads"] += int(previous[2] != ri)
            previous = (raw, resolution, ri)
        summary[mode] = totals
        print(
            "::notice title="
            + case
            + " "
            + mode
            + "::"
            + json.dumps(totals, separators=(",", ":")),
            flush=True,
        )
    write(out / "summary.json", summary)


def main():
    _, case, binary, output = sys.argv
    out = Path(output).resolve()
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="bl-project-query-") as tmp:
        work = Path(tmp).resolve()
        sources = prepare(work, CASES[case], None, None)
        measure(case, work, out, Path(binary).resolve())
        require(sources == source_hashes(work), "project source changed")


if __name__ == "__main__":
    main()
