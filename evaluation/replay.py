"""Check trusted witness projects with ordinary Cargo in fresh target directories."""

import json
import os
import shutil
import subprocess
import tempfile
import tomllib
from functools import lru_cache
from pathlib import Path

LIBRARY = {"lib", "rlib", "dylib", "proc-macro"}


def require(ok, explanation):
    if not ok:
        raise ValueError(explanation)


def signature(d):
    return (d["code"], d["message"], d["label"], tuple(d.get("trait_candidates", [])))


def trait_candidates(msg):
    names = []
    for child in msg.get("children", []):
        note = child["message"]
        if child["level"] == "note" and note.startswith("candidate #"):
            _, marker, trait = note.partition(" is defined in the trait `")
            if not marker or not trait.endswith("`"):
                return ()
            names.append(trait[:-1].split("::")[-1])
    return tuple(sorted(names))


@lru_cache(maxsize=1)
def host():
    info = subprocess.check_output([os.environ.get("RUSTC") or "rustc", "-vV"], text=True)
    return next(s.split(": ", 1)[1] for s in info.splitlines() if s.startswith("host: "))


def paths(folder, name):
    manifest = tomllib.loads((folder / "Cargo.toml").read_text())
    if "patch" in manifest:
        api = manifest["patch"]["crates-io"][name]
        client = (folder / manifest["dependencies"]["client"]["path"]).resolve()
    else:
        (api,) = [item for item in manifest["dependencies"].values() if item.get("package") == name]
        client = folder
    return (folder / api["path"]).resolve(), client


def library_key(event):
    target = event["target"]
    if LIBRARY.isdisjoint(target.get("kind", [])):
        return None
    return (
        Path(event["manifest_path"]).resolve(),
        target["name"],
        Path(target["src_path"]).resolve(),
    )


def library(package):
    targets = [
        (Path(package["manifest_path"]).resolve(), t["name"], Path(t["src_path"]).resolve())
        for t in package["targets"]
        if LIBRARY.intersection(t["kind"])
    ]
    require(len(targets) == 1, "expected one library target")
    return targets[0]


def normal(node, dest):
    return next(
        (
            edge
            for edge in node["deps"]
            if edge["pkg"] == dest["id"] and any(k["kind"] is None for k in edge["dep_kinds"])
        ),
        None,
    )


def resolve(cargo, folder, expected, flags, target, name, api_path, client_path):
    triple = host() if target == "host" else target
    meta = json.loads(
        cargo("metadata", "--format-version", "1", "--filter-platform", triple, *flags)
    )
    packages = {Path(p["manifest_path"]).resolve().parent: p for p in meta["packages"]}
    nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
    root, api, client = packages[folder], packages[api_path], packages[client_path]
    require(
        meta["resolve"]["root"] == root["id"]
        and root["name"] == "branchline_subject"
        and api["name"] == name,
        "wrong witness root or dependency",
    )
    edge = normal(nodes[client["id"]], api)
    require(edge is not None, "selected API package is not a direct library dependency")
    if expected.get("dependency_edge"):
        require(normal(nodes[root["id"]], client) is not None, "harness selects a different client")
        desc = f"{client['name']} {client['version']} -> {edge['name']} ({name} {api['version']})"
        require(desc == expected["dependency_edge"], "the replay changed the selected project edge")
        tree = (
            cargo(
                "tree",
                "--edges",
                "normal",
                "--target",
                triple,
                "--prefix",
                "depth",
                "--format",
                "{p}",
                "--no-dedupe",
                "--depth",
                "2",
                *flags,
            )
            .decode()
            .splitlines()
        )
        require(
            f"1{client['name']} v{client['version']} ({client_path})" in tree
            and f"2{name} v{api['version']} ({api_path})" in tree,
            "normal target edge is inactive",
        )
    else:
        require(client_path == folder, "unexpected external project")
    return library(root), library(client), library(api)


def check(folder, run, target, name, diagnostic, target_dir, api_path, client_path):
    target_dir.mkdir()
    env = dict(
        os.environ,
        CARGO_TARGET_DIR=str(target_dir),
        CARGO_NET_OFFLINE="true",
        RUSTC_WRAPPER="",
        RUSTC_WORKSPACE_WRAPPER="",
        CARGO_ENCODED_RUSTFLAGS="",
        CARGO_TERM_COLOR="never",
    )
    for key in ("CARGO_BUILD_TARGET", "CARGO_BUILD_BUILD_DIR", "BRANCHLINE_COMPILER_REQUEST"):
        env.pop(key, None)

    def cargo(command, *args, code=0):
        proc = subprocess.run(
            ["cargo", command, "--locked", "--offline", *args],
            cwd=folder,
            capture_output=True,
            env=env,
            timeout=900,
        )
        require(
            proc.returncode == code,
            f"unexpected cargo {command} result {proc.returncode} at {folder}: {proc.stderr[-1400:]!r}",
        )
        require(
            b"internal compiler error" not in proc.stderr and b"signal:" not in proc.stderr,
            "compiler crash reported during replay",
        )
        return proc.stdout

    flags = ["--no-default-features"]
    if run["local"]:
        flags.extend(["--features", ",".join(run["local"])])
    root, client, api = resolve(cargo, folder, run, flags, target, name, api_path, client_path)
    if target != "host":
        flags.extend(["--target", target])
    passing = run["status"] == "pass"
    require(passing or run["status"] == "fail", "cannot replay an unknown run as a witness")
    raw = cargo("check", "--lib", "--message-format=json", *flags, code=0 if passing else 101)
    messages = [json.loads(line) for line in raw.splitlines() if line.startswith(b"{")]
    require(
        [m["success"] for m in messages if m["reason"] == "build-finished"] == [passing],
        "missing build completion or unexpected verdict",
    )
    artifacts = [m for m in messages if m["reason"] == "compiler-artifact"]
    api_features = {tuple(sorted(m["features"])) for m in artifacts if library_key(m) == api}
    require(
        api_features == {tuple(sorted(run["resolved"]))},
        "selected dependency did not compile with the recorded features",
    )
    if passing:
        done = {library_key(m) for m in artifacts}
        require({client, root} <= done, "missing successful client or replay artifact")
        return
    expected = signature(diagnostic)
    observed = []
    for event in messages:
        if event["reason"] != "compiler-message" or library_key(event) != client:
            continue
        msg = event["message"]
        if msg["level"] == "error" and msg.get("code"):
            observed += [
                (
                    msg["code"]["code"],
                    msg["message"],
                    span.get("label") or "",
                    trait_candidates(msg) if diagnostic.get("trait_candidates") else (),
                )
                for span in msg["spans"]
                if span.get("is_primary")
            ]
    require(expected in observed, f"downstream diagnostic changed: {observed[:5]}")


def witness_dir(root, path):
    witness = (root / path).resolve()
    require(witness.is_relative_to(root.resolve() / "witnesses"), "unexpected witness path")
    return witness


def replay(root, w, target, report, ci, *, reduced=False):
    witness = witness_dir(root, w["path"])
    plan = report["family"]["plan"]
    name = plan["package"]
    with tempfile.TemporaryDirectory(prefix="branchline-replay-") as t:
        for side in ("before", "after"):
            run = report["runs"][w[side]]
            folder = (witness / side).resolve()
            require(folder.parent == witness, "unexpected witness directory")
            api_path, client_path = paths(folder, name)
            if report.get("evidence_version", 1) >= 2:
                ri = next(
                    i for i, rev in enumerate(plan["revisions"]) if rev["id"] == run["revision"]
                )
                inputs = report["inputs"]
                require(
                    api_path == (root / inputs["revisions"][ri]).resolve(), "wrong API checkout"
                )
                client = inputs["clients"][ci]
                if client["project"] and not reduced:
                    require(
                        client_path == (root / client["project"]).resolve(),
                        "wrong downstream checkout",
                    )
                if client["source"] and not reduced:
                    manifest = tomllib.loads((folder / "Cargo.toml").read_text())
                    require(
                        (folder / manifest["lib"]["path"]).resolve()
                        == (root / client["source"]).resolve(),
                        "wrong library root",
                    )
            check(folder, run, target, name, w["diagnostic"], Path(t) / side, api_path, client_path)


def byte_range(data, location):
    a, b = location["start"], location["end"]
    require(0 <= a < b <= len(data), "invalid source range")
    data[a:b].decode("utf-8")
    return a, b


def intervene(root, w, cause, report):
    """Reconstruct the specified single edit using only bytes from the two checkouts."""
    require(report.get("evidence_version") == 2, "this archive predates replayable edit ranges")
    name = report["family"]["plan"]["package"]
    witness = witness_dir(root, w["path"])
    original, _ = paths(witness / "before", name)
    candidate, client = paths(witness / "after", name)
    file = Path(cause["file"])
    require(
        file.parts[0] == "src" and ".." not in file.parts and file.suffix == ".rs",
        "unexpected intervention path",
    )
    source = (candidate / file).read_bytes()
    a, b = byte_range(source, cause["candidate_range"])
    require(
        (source[:a].count(b"\n") + 1, source[:b].count(b"\n") + 1)
        == (cause["first"], cause["last"]),
        "source range and attribution lines differ",
    )
    replacement = b""
    if cause["baseline_range"] is not None:
        baseline = (original / file).read_bytes()
        left, right = byte_range(baseline, cause["baseline_range"])
        replacement = baseline[left:right]
    edited = source[:a] + replacement + source[b:]
    require(edited != source, "no change to apply")
    with tempfile.TemporaryDirectory(prefix="branchline-edit-") as tmp:
        temp = Path(tmp).resolve()
        copy = temp / "candidate"
        shutil.copytree(
            candidate,
            copy,
            symlinks=True,
            ignore=shutil.ignore_patterns(".*", "work", "target", "dist", "node_modules"),
        )
        require(not any(p.is_symlink() for p in copy.rglob("*")), "symlinks in candidate copy")
        harness = temp / "client"
        (harness / "src").mkdir(parents=True)
        for filename in ["Cargo.lock", "src/lib.rs"]:
            shutil.copyfile(witness / "after" / filename, harness / filename)
        text = (witness / "after/Cargo.toml").read_text()
        manifest = tomllib.loads(text)
        if "patch" in manifest:
            api = manifest["patch"]["crates-io"][name]
            deps = [(manifest["dependencies"]["client"]["path"], client), (api["path"], copy)]
        else:
            api = manifest["dependencies"]["api"]
            deps = [(api["path"], copy)]
            client = harness
        for prev, current in deps:
            old = "path = " + json.dumps(prev, ensure_ascii=False)
            require(text.count(old) == 1, "ambiguous path in witness manifest")
            text = text.replace(old, "path = " + json.dumps(str(current), ensure_ascii=False))
        (harness / "Cargo.toml").write_text(text)
        for step, prior, wanted in [
            ("control", source, source),
            ("intervention", source, edited),
            ("restored", edited, source),
        ]:
            require((copy / file).read_bytes() == prior, "source drift during intervention")
            if prior != wanted:
                (copy / file).write_bytes(wanted)
            expected = report["runs"][cause[step]]
            check(
                harness,
                expected,
                expected["target"],
                name,
                w["diagnostic"],
                temp / step,
                copy,
                client,
            )
            require((copy / file).read_bytes() == wanted, "unexpected source mutation")
