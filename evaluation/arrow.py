#!/usr/bin/env python3
"""Post-release test. Compare two versions of Chrono on three Apache Arrow clients."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path
from unittest.mock import patch

from fetch import HERE, materialize, tree
from replay import host
from verify import require, validate

STUDY = HERE / "arrow"
CORPUS = HERE / "corpus"
CHRONO = ("0.4.39", "0.4.40")
COMPANIONS = ("arrow-array", "arrow-buffer", "arrow-data", "arrow-schema")
# An incompatible normal dependency requirement is not a Rust compilation failure.
EXPECTED = {
    "54.2.0": ("^0.4.34", "pass", "fail"),
    "54.2.1": (">= 0.4.34, < 0.4.40", "pass", "unknown"),
    "54.3.0": ("^0.4.40", "unknown", "pass"),
}


def seed(root, version, api):
    project = root / ("seed-" + api)
    (project / "src").mkdir(parents=True)
    (project / "src/lib.rs").touch()
    # Only one registry Chrono is needed for the unpatched client. The other
    # seed contributes any additional transitive packages of the proposed API.
    deps = ""
    if api == ("0.4.40" if version == "54.3.0" else "0.4.39"):
        client = CORPUS / ("arrow-arith-" + version)
        deps = "arrow-arith = { path = " + json.dumps(str(client)) + " }\n"
        deps += "".join(f'{name} = "={version}"\n' for name in COMPANIONS)
        deps += f'chrono = {{ version = "={api}", '
    else:
        path = CORPUS / ("chrono-" + api)
        deps = "chrono = { path = " + json.dumps(str(path)) + ", "
    deps += 'default-features = false, features = ["clock"] }\n'
    manifest = project / "Cargo.toml"
    manifest.write_text(
        '[workspace]\n[package]\nname="seed"\nversion="0.0.0"\nedition="2021"\n'
        "[dependencies]\n" + deps
    )
    lock = project / "Cargo.lock"
    reference = STUDY / "locks" / version / (api + ".lock")
    shutil.copyfile(reference, lock)
    return manifest


def prepare(root, version, out):
    old, new = [seed(root, version, api) for api in CHRONO]
    vendor = root / "vendor"
    subprocess.run(
        [
            "cargo",
            "vendor",
            "--quiet",
            "--locked",
            "--versioned-dirs",
            "--manifest-path",
            old,
            "--sync",
            new,
            vendor,
        ],
        cwd=root,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    for api, manifest in zip(CHRONO, [old, new], strict=True):
        dest = out / (api + ".lock")
        shutil.copyfile(manifest.with_name("Cargo.lock"), dest)
        require(
            dest.read_bytes() == (STUDY / "locks" / version / dest.name).read_bytes(),
            "vendor resolution changed",
        )
    home = root / "offline"
    home.mkdir()
    (home / "config.toml").write_text(
        '[source.crates-io]\nreplace-with = "study"\n[source.study]\ndirectory = '
        + json.dumps(str(vendor))
        + "\n"
    )
    # Do not allow a later release of any Arrow companion into the offline pool.
    names = sorted(p.name for p in vendor.iterdir() if p.name.startswith("arrow-"))
    require(names == [n + "-" + version for n in COMPANIONS], f"Arrow version drift: {names}")
    return home


def check_lock(lock, version, api):
    pkgs = tomllib.loads(lock.read_text())["package"]
    deps = sorted((p["name"], p["version"]) for p in pkgs if p["name"].startswith("arrow-"))
    expected = sorted((name, version) for name in ("arrow-arith", *COMPANIONS))
    require(deps == expected, f"wrong Arrow versions in {lock}")
    actual = [p for p in pkgs if p["name"] == "chrono"]
    require(
        len(actual) == 1 and actual[0]["version"] == api and "source" not in actual[0],
        "Chrono substitution drift",
    )
    return {(p["name"], p["version"], p["checksum"]) for p in pkgs if "source" in p}


def active_registry(folder):
    """Compare the target-filtered registry selections independently of the unfiltered locks."""
    meta = json.loads(
        subprocess.check_output(
            [
                "cargo",
                "metadata",
                "--format-version",
                "1",
                "--filter-platform",
                host(),
                "--locked",
                "--offline",
                "--no-default-features",
            ],
            cwd=folder,
        )
    )
    pkgs = {p["id"]: p for p in meta["packages"] if p["source"]}
    return sorted(
        (pkgs[n["id"]]["name"], pkgs[n["id"]]["version"], sorted(n["features"]))
        for n in meta["resolve"]["nodes"]
        if n["id"] in pkgs
    )


def verify(folder, version, code, investigate):
    d = json.loads((folder / "report.json").read_text())
    req, base, candidate = EXPECTED[version]
    data = tomllib.loads((CORPUS / f"arrow-arith-{version}/Cargo.toml").read_text())
    spec = data["dependencies"]["chrono"]["version"]
    require(spec.removeprefix("^") == req.removeprefix("^"), f"unexpected Chrono range {spec}")
    require(code == d["exit"] == (1 if candidate == "fail" else 3), "incorrect return code")
    r = [run for run in d["runs"] if run["role"] == "direct"]
    require(len(r) == 2, "expected two direct runs")
    observed = []
    for api, expected in zip(CHRONO, (base, candidate), strict=True):
        (run,) = [item for item in r if item["revision"] == "v" + api]
        edge = run["dependency_edge"]
        status = run["status"]
        require(status == expected, f"unexpected {version} + {api}: {run}")
        if expected == "unknown":
            require(
                not edge
                and not run["diagnostics"]
                and (
                    "Cargo did not select the proposed chrono" in (run["detail"] or "")
                    or "Cargo did not resolve a direct normal dependency" in (run["detail"] or "")
                ),
                f"unrelated cause of uncertainty: {run}",
            )
        else:
            require(edge == f"arrow-arith {version} -> chrono (chrono {api})", "wrong edge")
        observed.append(dict(chrono=api, status=status, edge=edge, reason=run["detail"]))
    result = dict(arrow_arith=version, requirement=spec, sides=observed, exit=code)
    (row,) = d["comparisons"]
    if candidate == "fail":
        (w,) = row["witnesses"]
        diag = w["diagnostic"]
        require(
            diag["code"] == "E0034"
            and diag["file"] == "temporal.rs"
            and diag["line"] == 92
            and "quarter"
            in (CORPUS / f"arrow-arith-{version}/src/temporal.rs").read_text().splitlines()[91],
            "unexpected failure site",
        )
        result["diagnostic"] = diag
        locks = [
            check_lock(folder / w["path"] / side / "Cargo.lock", version, api)
            for side, api in zip(("before", "after"), CHRONO, strict=True)
        ]
        before, after = [active_registry(folder / w["path"] / side) for side in ("before", "after")]
        require(before == after and before, "target-filtered registry packages or features differ")
        result["active_registry_count"] = len(before)
        result["active_registry_sha256"] = hashlib.sha256(json.dumps(before).encode()).hexdigest()
        result["registry_only_before"] = sorted(locks[0] - locks[1])
        result["registry_only_after"] = sorted(locks[1] - locks[0])
    else:
        require(row["unresolved"]["count"] == 1 and not row["witnesses"], "invented evidence")
    if investigate:
        require(version == "54.2.0", "unexpected client for attribution")
        result["project"] = explanation(w, "project", "ChronoDateExt")
        result["project"]["reduction"] = w["slice"]["call"]
        repair = w.get("repair")
        print("Downstream edit", repair or w.get("repair_note"), flush=True)
        require(
            repair
            and repair["file"] == "src/temporal.rs"
            and repair["line"] == 92
            and repair["original"] == "d.quarter()"
            and repair["replacement"] == "ChronoDateExt::quarter(&d)",
            "missing verified Arrow repair",
        )
        result["project"]["repair"] = repair
    result["independent"] = validate(folder, [], True, edits=investigate)
    result["report_sha256"] = hashlib.sha256((folder / "report.json").read_bytes()).hexdigest()
    return result


def explanation(witness, scope, extension):
    diag = witness["diagnostic"]
    print("Checking conflict", diag, witness.get("causes"), flush=True)
    require(
        diag["code"] == "E0034"
        and diag.get("trait_candidates") == sorted(["Datelike", extension])
        and "`quarter`" in diag["label"],
        "expected the two named traits in the diagnostic",
    )
    (edit,) = [c for c in witness["causes"] if c["verified"]]
    require(
        edit["edit"] == "rename default method Datelike::quarter"
        and [(s["file"], s["line"]) for s in edit["rename"]["calls"]]
        == [("src/format/formatting.rs", 188), ("src/format/parsed.rs", 723)]
        and edit["scope"] == scope
        and edit["file"] == "src/traits.rs",
        "unexpected cause or scope",
    )
    return dict(diagnostic=diag, edit=edit)


def discover(binary, folder, toolchain):
    with patch.dict(os.environ, RUSTUP_TOOLCHAIN=toolchain):
        result = subprocess.run(
            [binary, "discover", STUDY / "seed.json", "--out", folder, "--shadow"]
        )
        print((folder / "discovery.json").read_text()[:2000], flush=True)
        result.check_returncode()
        compiler = subprocess.check_output(["rustc", "-Vv"], text=True)
    plan = folder / "plan.json"
    data = json.loads(plan.read_text())
    print("Proposed symbols", [p["origin"]["symbol"] for p in data["probes"]], flush=True)
    (probe,) = [
        p
        for p in data["probes"]
        if p["origin"]["rule"] == "trait-method-collision"
        and p["origin"]["symbol"] == "api::Datelike::quarter"
    ]
    out = folder / "check"
    proc = subprocess.run([binary, "check", plan, "--attribute", "--audit", "--out", out])
    require(proc.returncode == 1, "expected a confirmed generated regression")
    report = json.loads((out / "report.json").read_text())
    print((out / "summary.md").read_text()[:3000], flush=True)
    (w,) = [
        w for row in report["comparisons"] if row["client"] == probe["id"] for w in row["witnesses"]
    ]
    verified = validate(out, [], True, edits=True)
    return dict(
        rustdoc_toolchain=compiler,
        proposals=len(data["probes"]),
        probe=probe,
        explanation=explanation(w, "witness", "Extension"),
        independent=verified,
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--cache", type=Path)
    p.add_argument(
        "--investigate",
        action="store_true",
        help="test the new reducer and trait discovery on the 54.2.0 incident",
    )
    p.add_argument("--discovery-toolchain", default="nightly-2026-09-01")
    args = p.parse_args()
    binary = args.binary.resolve(strict=True)
    records = json.loads((STUDY / "inputs.json").read_text())
    snapshots = {}
    for record in records:
        materialize(record, args.cache)
        path = CORPUS / (record["package"] + "-" + record["version"])
        snapshots[path] = tree(path)
    args.out.mkdir(exist_ok=False, parents=True)
    receipt = {
        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "rustc": subprocess.check_output(["rustc", "-vV"], text=True),
        "cargo": subprocess.check_output(["cargo", "-V"], text=True).strip(),
        "results": [],
    }
    for version in ["54.2.0"] if args.investigate else EXPECTED:
        with tempfile.TemporaryDirectory(prefix="branchline-arrow-") as tmp:
            locks = args.out / "locks" / version
            locks.mkdir(parents=True)
            home = prepare(Path(tmp), version, locks)
            folder = args.out / version
            plan = STUDY / f"plan-{version}.json"
            with patch.dict(os.environ, CARGO_HOME=str(home), CARGO_NET_OFFLINE="true"):
                opts = ["--attribute", "--repair"] if args.investigate else []
                proc = subprocess.run([binary, "check", plan, "--out", folder, *opts])
                print((folder / "summary.md").read_text()[:2500], flush=True)
                receipt["results"].append(
                    verify(folder, version, proc.returncode, args.investigate)
                )
                if args.investigate:
                    receipt["discovery"] = discover(
                        binary, args.out / "discovery", args.discovery_toolchain
                    )
    for path, original in snapshots.items():
        require(tree(path) == original, f"input changed: {path.name}")
    (args.out / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print("ARROW_RESULT " + json.dumps(receipt))


if __name__ == "__main__":
    main()
