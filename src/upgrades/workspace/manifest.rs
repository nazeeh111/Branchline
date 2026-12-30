//! Choose the declaration that actually reaches the error. Ask Cargo to
//! edit TOML, then compare its parsed result to the exact requested change.
use super::{detail, ensure, text, Context, Package, Problem, Result};
use crate::{
    compiler::{cargo_command, execute_at, Scratch},
    model::valid_name,
    upgrades::lock::REGISTRY,
};
use serde::Serialize;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque},
    path::{Path, PathBuf},
};

#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize)]
pub(super) struct Edit {
    pub member: String,
    pub manifest: PathBuf,
    pub package: Package,
    pub alias: Option<String>,
    pub introduced: bool,
    pub features: Vec<String>,
}

fn normal(dep: &Value) -> bool {
    dep["kind"].is_null() && dep["target"].is_null()
}

fn direct<'a>(item: &'a Value, package: &Package) -> Result<Option<&'a Value>> {
    let mut entries = item["dependencies"]
        .as_array()
        .ok_or("invalid member dependencies")?
        .iter()
        .filter(|d| d["name"] == package.name && d["kind"].is_null());
    let Some(d) = entries.next() else {
        return Ok(None);
    };
    ensure(
        entries.next().is_none() && normal(d) && d["source"] == REGISTRY && d["optional"] == false,
        "need an unambiguous, nonoptional normal declaration",
    )?;
    Ok(Some(d))
}

fn reachable<'a>(
    nodes: &BTreeMap<&'a str, &'a Value>,
    start: &'a str,
    goal: &str,
) -> Option<usize> {
    let mut seen = BTreeSet::new();
    let mut todo = VecDeque::from([(start, 0)]);
    while let Some((id, depth)) = todo.pop_front() {
        if id == goal {
            return Some(depth);
        }
        if !seen.insert(id) {
            continue;
        }
        for dep in nodes.get(id)?["deps"].as_array()? {
            if dep["dep_kinds"]
                .as_array()?
                .iter()
                .any(|kind| kind["kind"].is_null())
            {
                todo.push_back((dep["pkg"].as_str()?, depth + 1));
            }
        }
    }
    None
}

pub(super) fn owner(
    data: &Value,
    root: &Path,
    errors: &[Problem],
    package: &Package,
) -> Result<Edit> {
    let nodes = data["resolve"]["nodes"]
        .as_array()
        .ok_or("missing graph")?
        .iter()
        .map(|n| Ok((text(n, "id")?, n)))
        .collect::<Result<BTreeMap<_, _>>>()?;
    let packages = data["packages"].as_array().ok_or("missing packages")?;
    let source = packages
        .iter()
        .find(|p| {
            p["source"] == REGISTRY && p["name"] == package.name && p["version"] == package.version
        })
        .ok_or("missing feature donor")?;
    let donor = text(source, "id")?;
    let mut origins = vec![];
    for p in packages {
        if errors.iter().any(|e| {
            p["name"] == e.package
                && p["version"] == e.version
                && e.registry != p["source"].is_null()
        }) {
            let id = text(p, "id")?;
            if reachable(&nodes, id, donor).is_some() {
                origins.push(id);
            }
        }
    }
    let members = data["workspace_members"]
        .as_array()
        .ok_or("missing members")?;
    let mut choices = vec![];
    for p in packages.iter().filter(|p| members.contains(&p["id"])) {
        let id = text(p, "id")?;
        let Some(distance) = origins
            .iter()
            .filter_map(|f| reachable(&nodes, id, f))
            .min()
        else {
            continue;
        };
        let Ok(existing) = direct(p, package) else {
            continue;
        };
        if existing.is_some()
            && !nodes.get(id).is_some_and(|n| {
                n["dependencies"]
                    .as_array()
                    .is_some_and(|ids| ids.contains(&source["id"]))
            })
        {
            continue;
        }
        let name = text(p, "name")?;
        let alias = existing.and_then(|d| d["rename"].as_str());
        if !valid_name(name) || alias.is_some_and(|s| !valid_name(s)) {
            continue;
        }
        let manifest = Path::new(text(p, "manifest_path")?)
            .strip_prefix(root)
            .map_err(|_| "member outside copied workspace")?
            .to_owned();
        choices.push((
            distance,
            existing.is_none(),
            Edit {
                member: name.into(),
                manifest,
                package: package.clone(),
                alias: alias.map(str::to_owned),
                introduced: existing.is_none(),
                features: vec![],
            },
        ));
    }
    choices.sort();
    choices
        .into_iter()
        .next()
        .map(|(_, _, e)| e)
        .ok_or_else(|| "no supported manifest reaches this error".into())
}

pub(super) fn change(ctx: &Context<'_>, root: &Path, edits: &[Edit]) -> Result<()> {
    for e in edits {
        let dir = Scratch::new()?;
        let mut cmd = cargo_command(ctx.options.online, &dir.0.join("target"), root)?;
        let spec = if e.introduced {
            format!("{}@={}", e.package.name, e.package.version)
        } else {
            e.package.name.clone()
        };
        cmd.args([
            "add",
            "--package",
            &e.member,
            &spec,
            "--features",
            &e.features.join(","),
        ]);
        if e.introduced {
            cmd.arg("--no-default-features");
        }
        if let Some(alias) = &e.alias {
            cmd.args(["--rename", alias]);
        }
        if execute_at(&mut cmd, root, &dir.0, ctx.options.timeout)? == Some(0) {
            continue;
        }
        // A workspace-inherited rename is already defined by the workspace.
        // Cargo forbids overriding it with --rename. Its local key selects
        // the inherited declaration, including the original version range.
        let error = detail(&dir.0);
        if let Some(alias) = e
            .alias
            .as_deref()
            .filter(|_| error.contains("cannot override workspace dependency"))
        {
            let mut inherited = cargo_command(false, &dir.0.join("target"), root)?;
            inherited.args([
                "add",
                "--package",
                &e.member,
                alias,
                "--features",
                &e.features.join(","),
            ]);
            if execute_at(&mut inherited, root, &dir.0, ctx.options.timeout)? == Some(0) {
                continue;
            }
        }
        return Err(format!("cargo add failed. {}", detail(&dir.0)).into());
    }
    Ok(())
}

fn member<'a>(data: &'a Value, path: &Path) -> Result<&'a Value> {
    data["packages"]
        .as_array()
        .ok_or("incomplete metadata")?
        .iter()
        .find(|p| {
            p["manifest_path"]
                .as_str()
                .is_some_and(|s| Path::new(s) == path)
        })
        .ok_or_else(|| "missing edited member".into())
}

fn sorted(values: &Value) -> Result<Vec<String>> {
    let mut items = values
        .as_array()
        .ok_or("missing dependency list")?
        .iter()
        .map(Value::to_string)
        .collect::<Vec<_>>();
    items.sort();
    Ok(items)
}

/// Both metadata snapshots refer to the same private directory. Deliberately
/// ignore declaration order while comparing every parsed dependency field.
pub(super) fn validate(before: &Value, after: &Value, root: &Path, edits: &[Edit]) -> Result<()> {
    ensure(
        sorted(&before["workspace_members"])? == sorted(&after["workspace_members"])?,
        "workspace membership drift",
    )?;
    let manifests = edits.iter().map(|e| &e.manifest).collect::<BTreeSet<_>>();
    for manifest in manifests {
        let path = root.join(manifest);
        let old = member(before, &path)?;
        let new = member(after, &path)?;
        let mut predicted = old.clone();
        for e in edits.iter().filter(|e| e.manifest == *manifest) {
            let prior = direct(old, &e.package)?;
            let now = direct(new, &e.package)?.ok_or("missing edited dependency")?;
            ensure(
                e.introduced == prior.is_none(),
                "wrong kind of dependency change",
            )?;
            let mut flags = prior
                .map(|p| serde_json::from_value::<BTreeSet<String>>(p["features"].clone()))
                .transpose()?
                .unwrap_or_default();
            let n = flags.len();
            flags.extend(e.features.iter().cloned());
            ensure(
                flags.len() == n + e.features.len()
                    && sorted(&now["features"])? == sorted(&json!(flags))?,
                "feature request drift",
            )?;
            let deps = predicted["dependencies"]
                .as_array_mut()
                .ok_or("missing declarations")?;
            if let Some(original) = prior {
                let wanted = deps
                    .iter_mut()
                    .find(|d| *d == original)
                    .ok_or("missing original edge")?;
                wanted["features"] = now["features"].clone();
            } else {
                ensure(
                    now["uses_default_features"] == false
                        && now["rename"].is_null()
                        && now["req"] == format!("={}", e.package.version),
                    "unexpected new dependency",
                )?;
                deps.push(now.clone());
            }
        }
        ensure(
            sorted(&predicted["dependencies"])? == sorted(&new["dependencies"])?,
            "unrelated dependency change",
        )?;
        predicted["dependencies"] = new["dependencies"].clone();
        ensure(predicted == *new, "unrelated manifest change")?;
    }
    Ok(())
}
