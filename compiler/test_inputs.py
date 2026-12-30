#!/usr/bin/env python3
"""Check what rustc actually read at two settings, including an absent alternative."""

import argparse
import os
import subprocess
import tempfile
from pathlib import Path


def require(ok, why):
    if not ok:
        raise ValueError(why)


def run(driver, root, name, *flags, success=True):
    dest = root.parent / name
    dest.mkdir()
    log = dest / "inputs.tsv"
    env = dict(os.environ, BRANCHLINE_INPUT_LOG=str(log), BRANCHLINE_INPUT_ROOT=str(root))
    cmd = [
        driver,
        "--edition",
        "2021",
        "--crate-type",
        "lib",
        "--emit=metadata",
        "--out-dir",
        str(dest),
        str(root / "lib.rs"),
        *flags,
    ]
    proc = subprocess.run(cmd, cwd=root, env=env, text=True, capture_output=True, timeout=120)
    require((proc.returncode == 0) == success, proc.stderr[-540:])
    if not success:
        require(not log.exists(), "published evidence on failure")
        return set()
    lines = log.read_text().splitlines()
    print(name, lines)
    require(lines[0] == "branchline-inputs-v1", "wrong header")
    rows = {tuple(row.split("\t")) for row in lines[1:-1]}
    require(len(rows) == len(lines) - 2, "duplicate read")
    require(
        lines[-1] == ("opaque" if name == "outside" else "complete") + "\t" + str(len(rows)),
        "wrong footer",
    )
    return rows


def check(driver):
    with tempfile.TemporaryDirectory(prefix="read set ") as t:
        base = Path(t).resolve()
        root = base / "package"
        root.mkdir()
        (root / "lib.rs").write_text(
            "mod always;\n#[cfg(enabled)] mod optional;\npub fn read()->usize { always::VALUE.len() }\n"
        )
        (root / "always.rs").write_text('pub const VALUE:&[u8]=include_bytes!("data.bin");\n')
        (root / "optional.rs").write_text('pub const NOTE:&str=include_str!("data.txt");\n')
        (root / "data.bin").write_bytes(b"\x80\x00\xfe")
        (root / "data.txt").write_text("input\n")
        disabled = run(driver, root, "disabled")
        enabled = run(driver, root, "enabled", "--cfg", "enabled")
        require(
            {("T", "lib.rs"), ("T", "always.rs"), ("B", "data.bin"), ("-", "always/mod.rs")}
            <= disabled,
            "missing dependency",
        )
        require(
            not any(n in ("optional.rs", "data.txt") for _, n in disabled), "read inactive module"
        )
        require(
            disabled <= enabled
            and ("T", "optional.rs") in enabled
            and any(n == "data.txt" for _, n in enabled),
            "missing conditional reads",
        )
        (root / "always").mkdir()
        (root / "always/mod.rs").write_text("")
        run(driver, root, "ambiguous", success=False)
        (root / "lib.rs").write_text('pub const X:&str=include_str!("../outside.txt");\n')
        (base / "outside.txt").write_text("external\n")
        run(driver, root, "outside")
        print(
            "Verified a gated module, binary and text reads, a negative lookup, an external read and a failed compilation."
        )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("driver", type=Path)
    check(ap.parse_args().driver.resolve(strict=True))
