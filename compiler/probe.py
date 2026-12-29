#!/usr/bin/env python3
"""Exercise the pinned rustc hook in isolation before using it under Cargo."""

import argparse
import os
import subprocess
import tempfile
from pathlib import Path

DEMANDS = "0\t0\t1\n0\t1\t2\n1\t0\t3\n"


def run(driver, root):
    source = root / "lib.rs"
    cache = root / "cache"
    first = {}
    for i, value in enumerate(["1", "1", "2", "1", "1", "false"]):
        ty = "u64" if i == 3 else "u32"
        trace = root / f"run-{i}"
        trace.mkdir()
        (trace / "demands.tsv").write_text(DEMANDS)
        (trace / "trace-queries").touch()
        source.write_text(
            f"pub fn __bl_q0() {{\nlet _:{ty}={value};\n}}\npub fn __bl_q1() {{\nlet _:u32=3;\n}}\n"
        )
        status = subprocess.run(
            [
                driver,
                "--crate-name",
                "probe",
                "--emit=metadata",
                "--crate-type=lib",
                "--edition=2021",
                f"-Cincremental={cache}",
                "lib.rs",
            ],
            env=dict(os.environ, BRANCHLINE_QUERY_DIR=str(trace)),
            cwd=root,
        )
        file = trace / "graph.tsv"
        if value == "false":
            assert (
                status.returncode == 1
                and not file.exists()
                and not (trace / "answers.tsv").exists()
            )
            print("Failed analysis withheld the graph")
            continue
        assert status.returncode == 0 and file.is_file()
        rows = [r.split("\t") for r in file.read_text().splitlines()]
        assert rows[0] == ["branchline-graph-v2"]
        owners = rows[1:3]
        nodes = rows[3:]
        assert [r[:2] for r in owners] == [["O", "0"], ["O", "1"]]
        for n, r in enumerate(nodes):
            assert r[:2] == ["N", str(n)] and all(0 <= int(k) < n for k in r[6:])
        for _, q, t, b, tc, bc, result, borrow in owners:
            a, z = nodes[int(t)], nodes[int(b)]
            assert (a[2], z[2]) == ("typeck", "mir_borrowck") and a[3] == z[3]
            print(
                "PROVIDER",
                i,
                q,
                tc,
                bc,
                a[3:6],
                z[3:6],
                len(nodes),
                sum(len(n) - 6 for n in nodes),
                flush=True,
            )
            expected_load = i > 0 and (q == "1" or i == 1)
            assert bc == "1" and z[5] == "0"
            assert tc == str(int(not expected_load)) and a[5] == str(int(expected_load))
            initial = first.setdefault(q, (a[3], result, borrow))
            changed = q == "0" and i == 3
            assert initial[0] == a[3] and (initial[1] != result) == changed and initial[2] == borrow
            if i > 0:
                expected = "red" if q == "0" and i in (3, 4) else "green"
                assert a[4] == expected, (i, q, a[4], expected)
            print("::notice title=Result::", i, q, ty, a[3], result, borrow, a[4], a[5])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("driver", type=Path)
    args = p.parse_args()
    with tempfile.TemporaryDirectory(prefix="bl-provider-probe-") as tmp:
        run(args.driver.resolve(), Path(tmp).resolve())
