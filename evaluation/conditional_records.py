"""Check the recorded source observation classes without executing a compiler."""

from pathlib import PurePosixPath


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def validate(report):
    """Return the exact set of permitted (origin run, destination revision, query)."""
    mode = report["mode"]
    study = report["study"]
    record = study.get("revisions")
    if not record:
        return set()
    plan = report["family"]["plan"]
    require(
        mode.get("share_revisions")
        and mode["native_driver"]
        and not mode["incremental"]
        and not mode["family_cache"]
        and not mode["direct"],
        "incompatible source reuse",
    )
    indices = range(len(plan["revisions"]))
    partition = {}
    for group in record["cohorts"]:
        require(len(group) > 1, "singleton source group")
        for item in group:
            require(item in indices and item not in partition, "overlapping revision groups")
            partition[item] = group
    rest = {int(i) for i in record["excluded"]}
    require(
        partition.keys() | rest == set(indices) and not partition.keys() & rest, "unbound revision"
    )
    grants = set()
    seen = set()
    for item in record["observations"]:
        i = item["run"]
        origin = item["revision"]
        require(
            i not in seen and type(i) is int and 0 <= i < len(report["runs"]), "repeated origin run"
        )
        seen.add(i)
        run = report["runs"][i]
        require(
            origin in partition
            and run["revision"] == plan["revisions"][origin]["id"]
            and run["target"] == plan["targets"][item["target"]]
            and run["role"] == "batch"
            and run["status"] == "pass"
            and isinstance(run.get("compiler_reads"), list),
            "ineligible batch origin",
        )
        require(
            type(item["mask"]) is int and 0 <= item["mask"] < 1 << len(plan["features"]),
            "invalid origin mask",
        )
        paths = item["inputs"]
        require(
            set(paths) == {"text", "binary", "present", "missing", "missing_library"}
            and "src/lib.rs" in paths["text"],
            "missing Rust input",
        )
        for entries in paths.values():
            require(entries == sorted(set(entries)), "duplicate or unsorted source event")
            for name in entries:
                path = PurePosixPath(name)
                require(
                    name
                    and name == str(path)
                    and not path.is_absolute()
                    and ".." not in path.parts
                    and not any(ord(c) < 32 for c in name),
                    "invalid event path",
                )
        require(
            all(
                p.endswith(".rs") and p.isascii() and all(c.isalnum() or c in "/_.-" for c in p)
                for p in paths["missing_library"]
            ),
            "invalid remapped library path",
        )
        opened = set(paths["text"] + paths["binary"] + paths["present"])
        require(
            not opened.intersection(paths["missing"]), "inconsistent positive and negative queries"
        )
        all_events = opened | set(paths["missing"])
        changed = {int(j) for j in item["changed"]}
        valid = set(item["valid"])
        require(
            origin in valid
            and not valid & changed
            and valid | changed == set(partition[origin])
            and sorted(valid) == item["valid"]
            and set(item["changed"].values()) <= all_events,
            "invalid source partition",
        )
        require(
            item["queries"] and len(set(item["queries"])) == len(item["queries"]),
            "empty or repeated source demand",
        )
        for q in item["queries"]:
            require(q is None or q in run["items"], "foreign query in input trace")
            for j in valid:
                if j > origin:
                    grants.add((i, j, q))
    uses = set()
    for world in study["worlds"]:
        ri = world["revision"]
        target = plan["revisions"][ri]
        for fact in world["facts"]:
            if fact["run"] is None or fact["status"] == "unknown":
                continue
            run = report["runs"][fact["run"]]
            origin = next(v for v in plan["revisions"] if v["id"] == run["revision"])
            if target["path"] != origin["path"]:
                require(
                    (run["id"], ri, fact["query"]) in grants and fact["kind"] in ("item", "empty"),
                    "missing observed read permission",
                )
                uses.add((run["id"], target["path"], fact["query"]))
    require(len(uses) == record["reused"], "revision reuse count")
    return grants
