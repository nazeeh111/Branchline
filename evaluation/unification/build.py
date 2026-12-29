#!/usr/bin/env python3
"""Run unmodified historical library checks in separate, offline, disposable containers."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from resolve import candidates, identity, inputs, manifest, outcome, require, write

HERE = Path(__file__).resolve().parent
COMMIT = "a2ea0a3279f345ccfc4fbb3d29891703ae39acf9"
SNAPSHOT = json.loads((HERE / "resolutions.json").read_text())
PHASES = ("before", "after", "request", "withdraw")


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def verify(folder, shard):
    require((folder / "commit.txt").read_text().strip() == COMMIT, "unexpected resolution source")
    expected = [r for r in SNAPSHOT["states"] if r[0] % 4 == shard]
    rows = candidates()
    require(
        json.loads((folder / "states.json").read_text()) == expected, "different resolution cohort"
    )
    selected = []
    for n, stage in expected:
        dest = folder / f"{n:03d}"
        d = json.loads((dest / "resolution.json").read_text())
        entry = rows[n]
        require(
            d["index"] == n and d["client"] == identity(entry["client"]) and d["state"] == stage,
            "different client",
        )
        if "sides" in d:
            require(outcome(entry, d["sides"]) == stage, "unexpected feature selection")
            for side, r in zip(("before", "after"), d["sides"], strict=True):
                if r["state"] == "selected":
                    require(
                        r["sha256"] == digest(dest / (side + ".lock")), "different dependency lock"
                    )
        else:
            require(stage == "no-library", "missing decision")
        if stage == "lost":
            selected.append((n, entry, d, dest))
    return selected


def cargo(root, *args):
    p = subprocess.run(["cargo", *args], cwd=root, capture_output=True, text=True, timeout=300)
    require(not p.returncode, "Cargo " + args[0] + " failed. " + p.stderr[-480:])
    return p.stdout


def pair(base, entry, d, locks, cache):
    paths = inputs(entry, base / "source", cache)
    vendor = base / "vendor"
    vendor.mkdir()
    for side in ("before", "after"):
        dest = base / side
        manifest(entry, side, paths, dest)
        shutil.copyfile(locks / (side + ".lock"), dest / "Cargo.lock")
        cargo(dest, "vendor", "--quiet", "--locked", "--versioned-dirs", "--no-delete", str(vendor))
        require(
            digest(dest / "Cargo.lock") == digest(locks / (side + ".lock")), "changed registry lock"
        )
    (base / ".cargo").mkdir()
    (base / ".cargo/config.toml").write_text(
        '[source.crates-io]\nreplace-with="frozen"\n[source.frozen]\ndirectory="vendor"\n'
    )
    for side in ("before", "after"):
        dest = base / side
        file = dest / "Cargo.toml"
        file.write_text(file.read_text().replace(str(base) + "/", "../"))
        cargo(dest, "tree", "--offline", "--locked", "-e", "normal", "--depth", "2")
    version = d["sides"][1]["version"]
    require(re.fullmatch(r"\d+\.\d+\.\d+[-A-Za-z0-9+.]*", version), "unusual shared version")
    return version


def prepare(base, entry, d, locks, cache):
    version = pair(base, entry, d, locks, cache)
    require(entry["shared"] == "serde" and entry["feature"] == "derive", "wrong control")
    request = base / "request"
    shutil.copytree(base / "after", request)
    p = request / "Cargo.toml"
    text = p.read_text()
    p.write_text(
        text.replace(
            "[dependencies]\n",
            '[dependencies]\nserde={version="='
            + version
            + '",default-features=false,features=["derive"]}\n',
        )
    )
    cargo(request, "tree", "--offline", "-e", "normal", "--depth", "2")
    # The post-intervention negative control uses the original manifest and lock.
    shutil.copytree(base / "after", base / "withdraw")
    return version


def container(base, phase):
    # Some published source files are owner-readable only. Give the isolated process
    # read access under the unprivileged UID that prepared its read-only inputs.
    require(os.getuid() != 0 and os.getgid() != 0, "use an unprivileged account")
    return [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--read-only",
        "--network=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        f"--user={os.getuid()}:{os.getgid()}",
        "--pids-limit=512",
        "--cpus=2",
        "--memory=5g",
        "--tmpfs",
        "/tmp:rw,exec,nosuid,size=3g,mode=1777",
        "--mount",
        f"type=bind,src={base},dst=/input,readonly",
        "-w",
        "/input/" + phase,
        "-e",
        "CARGO_TARGET_DIR=/tmp/target",
        "-e",
        "CARGO_HOME=/tmp/cargo",
        "-e",
        "HOME=/tmp",
        "-e",
        "CARGO_INCREMENTAL=0",
        "-e",
        "CARGO_NET_OFFLINE=true",
        "-e",
        "CARGO_BUILD_JOBS=2",
        "-e",
        "CARGO_PROFILE_DEV_DEBUG=0",
    ]


def run(image, base, phase):
    cmd = container(base, phase) + [
        image,
        "cargo",
        "check",
        "--offline",
        "--locked",
        "--lib",
        "--message-format=json",
    ]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=600)


def parse(p, entry, phase, version, *, directory="source"):
    side = "before" if phase == "before" else "after"
    names = {
        f"/input/{directory}/{identity(entry[k])}/Cargo.toml": key
        for k, key in (("client", "client"), (side, "api"))
    }
    names[f"/input/{phase}/Cargo.toml"] = "root"
    shared = entry["shared"]
    alias = "serde" if shared == "serde" else "shared"
    artifacts = {}
    messages = []
    external = []
    completed = []
    warnings = 0
    for line in p.stdout.splitlines():
        item = json.loads(line)
        reason = item["reason"]
        if reason == "build-finished":
            completed.append(item["success"])
            continue
        if reason not in ("compiler-message", "compiler-artifact"):
            continue
        where = item["manifest_path"]
        role = names.get(where)
        if where.endswith(f"/vendor/{shared}-{version}/Cargo.toml"):
            role = alias
        if reason == "compiler-artifact" and role and "lib" in item["target"]["kind"]:
            require(role not in artifacts, "duplicate library unit")
            artifacts[role] = sorted(item["features"])
        if reason == "compiler-message":
            msg = item["message"]
            if msg["level"] == "warning" and role == "client":
                warnings += 1
            if msg["level"] != "error":
                continue
            if role != "client" or "lib" not in item["target"]["kind"]:
                external.append((msg.get("code") or {}).get("code", "uncoded"))
                continue
            for span in msg["spans"]:
                if not span["is_primary"]:
                    continue
                file = Path(span["file_name"])
                if file.is_absolute():
                    file = file.relative_to(Path(where).parent)
                messages.append(
                    dict(
                        code=(msg.get("code") or {}).get("code"),
                        message=msg["message"][:300],
                        file=str(file),
                        line=span["line_start"],
                        column=span["column_start"],
                        label=span.get("label"),
                    )
                )
    complete = "internal compiler error" not in p.stderr and "signal:" not in p.stderr
    ordinary = complete and all(key in artifacts for key in (alias, "api")) and not external
    if (
        p.returncode == 0
        and completed == [True]
        and ordinary
        and not messages
        and all(k in artifacts for k in ("root", "client"))
    ):
        verdict = "pass"
    elif (
        p.returncode == 101
        and completed == [False]
        and ordinary
        and messages
        and "client" not in artifacts
    ):
        verdict = "fail"
    else:
        verdict = "unknown"
    record = dict(
        exit=p.returncode,
        events=completed,
        artifacts=artifacts,
        diagnostics=sorted(messages, key=lambda e: json.dumps(e, sort_keys=True)),
        upstream=external,
        client_warnings=warnings,
        verdict=verdict,
    )
    if verdict == "unknown":
        record["detail"] = p.stderr[-560:]
    return record


def classify(data, d):
    first, change, repaired, control = (data[k] for k in PHASES)
    for phase in PHASES:
        r = data[phase]
        if r["verdict"] == "unknown":
            return "unknown"
        expected = d["sides"][int(phase != "before")]
        features = r["artifacts"]
        if (
            features["api"] != expected["api"]
            or features.get("client", expected["client"]) != expected["client"]
            or ("derive" in features["serde"]) != (phase in ("before", "request"))
        ):
            return "different-features"
    if change != control:
        return "inconsistent"
    if first["verdict"] != "pass":
        return "baseline-failed"
    if change["verdict"] == "pass":
        return "retained"
    if repaired["verdict"] != "pass":
        return "not-repaired"
    return "reproduced"


def build(n, entry, d, locks, root, cache, image):
    dest = root / f"{n:03d}"
    dest.mkdir()
    with tempfile.TemporaryDirectory(prefix="bl-unification-") as temp:
        base = Path(temp).resolve()
        version = prepare(base, entry, d, locks, cache)
        records = {}
        for phase in PHASES:
            print(n, phase, flush=True)
            p = run(image, base, phase)
            records[phase] = parse(p, entry, phase, version)
            for name in ("Cargo.toml", "Cargo.lock"):
                output = dest / phase / name
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(base / phase / name, output)
            if records[phase]["verdict"] == "unknown":
                print("Incomplete", n, phase, p.returncode, p.stderr[-200:].replace("\n", " "))
        require(
            digest(dest / "after/Cargo.lock") == digest(dest / "withdraw/Cargo.lock")
            and digest(dest / "after/Cargo.toml") == digest(dest / "withdraw/Cargo.toml"),
            "wrong control",
        )
        status = classify(records, d)
        result = dict(index=n, client=identity(entry["client"]), state=status, results=records)
        write(dest / "record.json", result)
        errors = records["after"]["diagnostics"]
        if errors:
            print(
                "::notice title=Diagnostic::"
                + json.dumps([n, errors[0]], separators=(",", ":")).replace("%", "%25")[:650]
            )
        return [n, status, len(errors), sorted({e["code"] or "uncoded" for e in errors})]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("resolutions", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--image", required=True)
    p.add_argument("--shard", required=True, type=int, choices=range(4))
    args = p.parse_args()
    require(
        re.fullmatch(r"rust@sha256:[a-f0-9]{64}", args.image), "expected digest-pinned rust image"
    )
    subset = verify(args.resolutions, args.shard)
    version = subprocess.check_output(
        [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--pull=never",
            "--user=65534:65534",
            args.image,
            "rustc",
            "-vV",
        ],
        text=True,
    )
    require(
        version.startswith("rustc 1.94.0 ") and "host: x86_64-unknown-linux-gnu" in version,
        "unexpected compiler",
    )
    args.output.mkdir(parents=True)
    table = []
    with tempfile.TemporaryDirectory(prefix="bl-cache-") as tmp:
        for item in subset:
            table.append(build(*item, args.output, Path(tmp), args.image))
    write(args.output / "summary.json", dict(image=args.image, toolchain=version, cases=table))
    print("::notice title=Trial::" + json.dumps(table, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(
            "::error title=Trial::"
            + str(exc).replace("%", "%25").replace("\r", " ").replace("\n", " ")[:800]
        )
        raise
