"""Check the complete input and direct dependency edge of each feature intervention."""

import re
import tomllib

from catalog import DATA, read
from other_causes import CASES, packages, subset
from registry import CRATES, IMAGE
from resolve import require


def expected(name):
    (case,) = [c for c in read(DATA)["cases"] if c["id"] == name]
    return case


def inputs(folder, name):
    case = expected(name)
    client = name + "-" + case["version"]
    dependency, version, flags = CASES[name]
    original = packages(folder / "after/Cargo.lock")
    if not version:
        (version,) = [v for k, v in original if k == dependency]
    extra = dependency + "-" + version
    data = read(folder / "summary.json")
    require(
        data["client"] == client and data["intervention"] == extra and data["image"] == IMAGE,
        "wrong intervention identity",
    )
    choices = {"before": [], "after": [], "withdraw": []}
    choices.update({f"request-{i}": opts for i, opts in enumerate(subset(flags)[1:])})
    require(data["checks"].keys() == choices.keys(), "different intervention set")
    baseline = data["checks"]["before"]["libraries"][client]
    for key, features in choices.items():
        project = folder / key
        record = data["checks"][key]
        api = case["releases"][int(key != "before")]
        api_name, api_version = api.rsplit("-", 1)
        wanted = {
            "package": dict(
                name="branchline_subject", version="0.0.0", edition="2021", publish=False
            ),
            "workspace": {},
            "dependencies": {name: "=" + case["version"]},
        }
        if features:
            wanted["dependencies"][dependency] = {
                "version": "=" + version,
                "features": features,
                "default-features": False,
            }
        require(
            tomllib.loads((project / "Cargo.toml").read_text()) == wanted
            and (project / "src/lib.rs").read_bytes() == b""
            and record["features"] == features,
            "changed intervention manifest or source",
        )
        inventory = packages(project / "Cargo.lock")
        entries = tomllib.loads((project / "Cargo.lock").read_text())["package"]
        (selected,) = [p for p in entries if p["name"] == name]
        (root,) = [p for p in entries if "source" not in p]
        require(
            root["name"] == "branchline_subject"
            and root["version"] == "0.0.0"
            and sorted(k.split()[0] for k in root["dependencies"]) == sorted(wanted["dependencies"])
            and selected["version"] == case["version"]
            and selected["source"] == CRATES
            and selected["checksum"] == original[name, case["version"]]
            and [v for k, v in inventory if k == api_name] == [api_version]
            and any(s in (api_name, f"{api_name} {api_version}") for s in selected["dependencies"])
            and api in record["libraries"],
            "wrong client or selected API edge",
        )
        if key != "before":
            require(original.items() <= inventory.items(), "changed existing package")
        if key == "withdraw":
            for f in ("Cargo.toml", "Cargo.lock"):
                require(
                    (project / f).read_bytes() == (folder / "after" / f).read_bytes(),
                    "withdrawal inputs differ",
                )
        if record["status"] == "pass":
            require(record["libraries"][client] == baseline, "different active client features")
        else:
            require(client not in record["libraries"], "failed client had a successful artifact")
    return data


def validate_edges(data, case, trials):
    """Check verbose target rustc evidence retained for failed and successful cells."""
    client = data["client"]
    flags = data["checks"]["before"]["libraries"][client]
    require(trials.keys() == data["checks"].keys(), "incomplete compiler input records")
    for label, record in data["checks"].items():
        trial = trials[label]
        api = case["releases"][int(label != "before")]
        require(
            trial["lock"] == record["lock"]
            and trial["status"] == record["status"]
            and trial["client"] == client
            and trial["features"] == flags
            and trial["api"] == api
            and trial["api_features"] == record["libraries"][api]
            and trial["extern"] == trial["artifact"]
            and re.fullmatch(r"lib[\w]+-[0-9a-f]+\.rmeta", trial["extern"]),
            "client compiler input or API artifact drift",
        )
        if case["id"] == "ghapi" and label != "before":
            require(
                trial["reexport"] == trial["reqwest_artifact"]
                and re.fullmatch(r"libreqwest-[0-9a-f]+\.rmeta", trial["reexport"])
                and trial["reqwest_features"] == record["libraries"]["reqwest-0.13.1"],
                "different reqwest edge",
            )
    return len(trials)
