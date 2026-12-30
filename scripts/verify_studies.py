#!/usr/bin/env python3
"""Check the identities of pinned data, optionally attaching to a matching owner draft."""

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

import distribution

ROOT = Path(__file__).resolve().parents[1]
REPO = "nazeeh111/Branchline"
TAG = "v0.5.0"  # Historical evidence is tied to its original release.


def require(condition, explanation):
    if not condition:
        raise ValueError(explanation)


def run(*cmd):
    return subprocess.check_output(cmd, timeout=180)


def api(path):
    return json.loads(run("gh", "api", f"repos/{REPO}/" + path))


def draft():
    d = json.loads(
        run(
            "gh", "release", "view", TAG, "--repo", REPO, "--json", "isDraft,targetCommitish,assets"
        )
    )
    require(
        d["isDraft"]
        and d["targetCommitish"] == os.environ["GITHUB_SHA"]
        and os.environ["GITHUB_REF"] == "refs/heads/main"
        and os.environ["GITHUB_REPOSITORY"] == REPO
        and os.environ["GITHUB_ACTOR"] == REPO.split("/")[0],
        "different or published release",
    )
    return {r["name"]: r["digest"] for r in d["assets"]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--attach", action="store_true")
    args = p.parse_args()
    manifest = json.loads((ROOT / "releases" / TAG / "studies.json").read_text())["studies"]
    require(sorted(manifest) == sorted(distribution.KINDS), "wrong study inventory")
    runs = {}
    with tempfile.TemporaryDirectory(prefix="bl-pinned-") as t:
        folder = Path(t)
        for name, spec in sorted(manifest.items()):
            source = spec["run"]
            if source not in runs:
                runinfo = api(f"actions/runs/{source}")
                require(
                    runinfo["head_repository"]["full_name"] == REPO
                    and runinfo["conclusion"] == "success"
                    and runinfo["status"] == "completed"
                    and runinfo["event"] in ("push", "workflow_dispatch"),
                    "unsuccessful or foreign data source",
                )
                artifacts = api(f"actions/runs/{source}/artifacts?per_page=100")
                require(
                    artifacts["total_count"] == len(artifacts["artifacts"]),
                    "truncated artifact list",
                )
                runs[source] = (runinfo, artifacts["artifacts"])
            info, archives = runs[source]
            require(
                info["head_sha"] == spec["commit"]
                and info["path"] == spec["workflow"]
                and info["head_branch"] == spec["branch"] == "studies/owner-proof",
                "different data source",
            )
            (item,) = [a for a in archives if a["name"] == name == spec["name"]]
            require(
                item["id"] == spec["artifact"]
                and item["digest"] == "sha256:" + spec["sha256"]
                and not item["expired"],
                "different study artifact",
            )
            path = folder / f"branchline-{TAG[1:]}-{name}.zip"
            payload = run("gh", "api", f"repos/{REPO}/actions/artifacts/{item['id']}/zip")
            require(
                hashlib.sha256(payload).hexdigest() == spec["sha256"]
                and len(payload) == spec["bytes"],
                "study download drift",
            )
            path.write_bytes(payload)
            distribution.evidence(name, path, spec["commit"])
            print("Validated", name, flush=True)
        if args.attach:
            # Validate every input before the first upload. Never replace a file.
            for file in sorted(folder.glob("*.zip")):
                existing = draft()
                digest = "sha256:" + distribution.digest(file)
                if file.name not in existing:
                    subprocess.run(
                        ["gh", "release", "upload", TAG, "--repo", REPO, str(file)],
                        timeout=180,
                        check=True,
                    )
                require(draft().get(file.name) == digest, "draft evidence digest mismatch")
                print("Verified draft file", file.name, digest, flush=True)


if __name__ == "__main__":
    main()
