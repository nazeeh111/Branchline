//! Construct a reviewable family from Cargo's declarations. Discovery reads
//! metadata only. Selection of each actual normal edge is checked at build time.
use crate::{
    compiler::{cargo_command, execute, Scratch},
    model::{Consumer, Family, Plan, Project, Revision},
    output::Lease,
    project::relative,
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
};

#[derive(Deserialize)]
struct Workspace {
    workspace_root: PathBuf,
    packages: Vec<Package>,
}

#[derive(Deserialize)]
struct Package {
    name: String,
    version: String,
    manifest_path: PathBuf,
    features: BTreeMap<String, Vec<String>>,
    dependencies: Vec<Dependency>,
    targets: Vec<Target>,
}

#[derive(Deserialize)]
struct Target {
    kind: Vec<String>,
}

#[derive(Deserialize)]
struct Dependency {
    name: String,
    kind: Option<String>,
    rename: Option<String>,
    req: String,
    optional: bool,
    target: Option<String>,
    source: Option<String>,
}

impl Package {
    fn library(&self) -> bool {
        self.targets.iter().any(|t| {
            t.kind
                .iter()
                .any(|k| matches!(k.as_str(), "lib" | "rlib" | "dylib" | "proc-macro"))
        })
    }
    fn folder(&self) -> Result<&Path> {
        self.manifest_path
            .parent()
            .ok_or_else(|| "invalid manifest path".into())
    }
}

fn packages(path: &Path, scratch: &Path, scan_workspace: bool) -> Result<Vec<Package>> {
    let manifest = if path.is_dir() {
        path.join("Cargo.toml")
    } else {
        path.to_owned()
    };
    let manifest = manifest
        .canonicalize()
        .map_err(|e| format!("{}: {e}", manifest.display()))?;
    let mut cmd = cargo_command(false, &scratch.join("target"), scratch)?;
    cmd.args([
        "metadata",
        "--no-deps",
        "--frozen",
        "--format-version",
        "1",
        "--manifest-path",
    ])
    .arg(&manifest);
    if execute(&mut cmd, scratch, 120)? != Some(0) {
        let log = fs::read_to_string(scratch.join("stderr"))?;
        return Err(format!(
            "Cargo metadata for {} failed. {}",
            manifest.display(),
            log.chars().take(1000).collect::<String>()
        )
        .into());
    }
    let Workspace {
        workspace_root,
        mut packages,
    } = serde_json::from_slice(&fs::read(scratch.join("stdout"))?)?;
    let root = workspace_root.join("Cargo.toml") == manifest;
    if !root || (!scan_workspace && packages.iter().any(|p| p.manifest_path == manifest)) {
        packages.retain(|p| p.manifest_path == manifest);
    }
    packages.sort_by(|a, b| a.manifest_path.cmp(&b.manifest_path));
    Ok(packages)
}

#[derive(Default)]
struct Args {
    baseline: Option<PathBuf>,
    candidates: Vec<PathBuf>,
    downstream: Vec<PathBuf>,
    package: Option<String>,
    out: Option<PathBuf>,
    targets: Vec<String>,
    powerset: bool,
    features: BTreeSet<String>,
    defaults: Option<String>,
}

fn options(mut words: impl Iterator<Item = String>) -> Result<Args> {
    let mut a = Args::default();
    while let Some(key) = words.next() {
        let mut next = || {
            words
                .next()
                .filter(|v| !v.starts_with("--") && !v.is_empty())
                .ok_or_else(|| format!("{key} needs a value"))
        };
        match key.as_str() {
            "--baseline" if a.baseline.is_none() => a.baseline = Some(next()?.into()),
            "--candidate" => a.candidates.push(next()?.into()),
            "--package" if a.package.is_none() => a.package = Some(next()?),
            "--downstream" => a.downstream.push(next()?.into()),
            "--target" => a.targets.push(next()?),
            "--out" if a.out.is_none() => a.out = Some(next()?.into()),
            "--powerset" if !a.powerset => a.powerset = true,
            "--features" => a.features.extend(next()?.split(',').map(str::to_owned)),
            "--defaults" if a.defaults.is_none() => a.defaults = Some(next()?),
            _ => return Err(format!("unknown or repeated init option {key}").into()),
        }
    }
    if a.baseline.is_none()
        || a.out.is_none()
        || a.downstream.is_empty()
        || !(1..=63).contains(&a.candidates.len())
    {
        return Err(
            "init needs --baseline, 1 to 63 --candidate paths, --downstream and --out".into(),
        );
    }
    if a.powerset && !a.features.is_empty() {
        return Err("choose --powerset or --features".into());
    }
    if !matches!(a.defaults.as_deref(), None | Some("on" | "off" | "both")) {
        return Err("--defaults must be on, off or both".into());
    }
    if a.targets.is_empty() {
        a.targets.push("host".into());
    }
    Ok(a)
}

fn label(base: String, used: &mut BTreeSet<String>) -> String {
    let mut id = base.clone();
    let mut n = 2;
    while !used.insert(id.clone()) {
        id = format!("{base}-{n}");
        n += 1;
    }
    id
}

pub fn run(args: impl Iterator<Item = String>) -> Result<i32> {
    let a = options(args)?;
    let scratch = Scratch::new()?;
    let mut package = a.package;
    let mut revisions = vec![];
    let mut labels = BTreeSet::new();
    for dir in a.baseline.iter().chain(&a.candidates) {
        let mut eligible = packages(dir, &scratch.0, package.is_some())?
            .into_iter()
            .filter(|p| p.library() && package.as_ref().is_none_or(|name| name == &p.name));
        let item = eligible
            .next()
            .ok_or_else(|| format!("no matching library in {}", dir.display()))?;
        if eligible.next().is_some() {
            return Err(format!(
                "multiple upstream libraries in {}, use --package",
                dir.display()
            )
            .into());
        }
        package = Some(item.name.clone());
        revisions.push(Revision {
            id: label(format!("v{}", item.version), &mut labels),
            path: item.folder()?.to_owned(),
        });
    }
    let package = package.ok_or("missing baseline")?;
    let mut clients = BTreeMap::new();
    for dir in &a.downstream {
        for item in packages(dir, &scratch.0, true)? {
            clients.insert(item.manifest_path.clone(), item);
        }
    }
    let mut all = BTreeSet::new();
    let mut selected = vec![];
    let mut inventory = vec![];
    let output = a.out.as_deref().ok_or("missing output")?;
    let _lease = Lease::acquire(output)?;
    let out = output.canonicalize()?;
    for item in clients.into_values() {
        let edges:Vec<Value>=item.dependencies.iter().filter(|d| d.kind.is_none() && d.name==package)
            .map(|d|json!({
                "requirement":d.req, "renamed":d.rename,"optional":d.optional,"target":d.target,
                "crates_io":matches!(d.source.as_deref(),
                  Some("registry+https://github.com/rust-lang/crates.io-index"|"sparse+https://index.crates.io/"))
            })).collect();
        let skipped = if !item.library() {
            Some("no library target")
        } else if edges.is_empty() {
            Some("no direct normal dependency")
        } else {
            None
        };
        let path = relative(&out, item.folder()?);
        inventory.push(json!({"package":item.name, "version":item.version, "path":path,
            "declared_features":item.features.keys().collect::<Vec<_>>(),"normal_edges":edges,"skipped":skipped}));
        if skipped.is_none() {
            all.extend(
                item.features
                    .keys()
                    .filter(|n| n.as_str() != "default")
                    .cloned(),
            );
            selected.push((item, path));
        }
    }
    fs::write(
        out.join("inventory.json"),
        serde_json::to_vec_pretty(&json!({
            "schema":"branchline-inventory/1","upstream":package,"libraries":selected.len(),
            "packages":inventory
        }))?,
    )?;
    if selected.is_empty() {
        println!(
            "No matching downstream library. See {}",
            out.join("inventory.json").display()
        );
        return Ok(3);
    }
    if let Some(bad) = a.features.difference(&all).next() {
        return Err(format!(
            "no selected client declares feature {bad:?}. Select defaults with --defaults."
        )
        .into());
    }
    let features: Vec<_> = if a.powerset { all } else { a.features }
        .into_iter()
        .collect();
    if features.len() > 48 {
        return Err(
            "more than 48 flags. Select a smaller set with --features or split plans by client."
                .into(),
        );
    }
    let mut consumers = vec![];
    labels.clear();
    for (item, path) in selected {
        // Keep flags belonging to other clients off. Giving them free values
        // would multiply nominal coverage without exercising another build.
        let absent = features
            .iter()
            .filter(|n| !item.features.contains_key(n.as_str()))
            .map(|n| format!("!{n}"))
            .collect::<Vec<_>>();
        let support = if absent.is_empty() {
            "true".into()
        } else {
            absent.join(" && ")
        };
        let defaults: &[bool] = match a.defaults.as_deref() {
            Some("off") => &[false],
            Some("both") if item.features.contains_key("default") => &[true, false],
            _ => &[true],
        };
        for &enabled in defaults {
            let suffix = if enabled { "" } else { "-no-defaults" };
            consumers.push(Consumer {
                id: label(
                    format!("{}-{}{suffix}", item.name, item.version),
                    &mut labels,
                ),
                support: support.clone(),
                probes: vec![],
                source: None,
                project: Some(Project {
                    package: item.name.clone(),
                    path: path.clone(),
                    default_features: enabled,
                }),
            });
        }
    }
    for rev in &mut revisions {
        rev.path = relative(&out, &rev.path);
    }
    let plan = Plan {
        schema: 1,
        package,
        revisions,
        features,
        support: "true".into(),
        targets: a.targets,
        default_features: true,
        forward: BTreeMap::new(),
        probes: vec![],
        consumers,
    };
    let family = Family::compile(plan, &out)?;
    let assignments = family
        .clients
        .iter()
        .map(|c| family.bdd.count(c.support) as u128)
        .sum::<u128>();
    let builds = assignments * family.paths.len() as u128 * family.plan.targets.len() as u128;
    let temp = out.join(".plan.pending");
    fs::write(&temp, serde_json::to_vec_pretty(&family.plan)?)?;
    fs::rename(temp, out.join("plan.json"))?;
    println!(
        "{} consumer policies · {assignments} assignments · {builds} proposed checks",
        family.clients.len()
    );
    println!("{}", out.join("plan.json").display());
    Ok(0)
}
