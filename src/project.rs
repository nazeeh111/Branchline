//! Whole downstream libraries. Cargo owns feature resolution. A [patch]
//! alone is never evidence that the expected dependency was actually used.
use crate::{
    compiler::{cargo_command, execute, path_string, quoted},
    model::{Family, Project},
    Result,
};
use serde_json::Value;
use std::{
    fs,
    path::{Path, PathBuf},
};

/// Prefer relocatable references in saved, ordinary Cargo projects.
pub fn relative(base: &Path, target: &Path) -> PathBuf {
    if !target.is_absolute() {
        return target.to_owned();
    }
    let a = base.components().collect::<Vec<_>>();
    let b = target.components().collect::<Vec<_>>();
    let common = a.iter().zip(&b).take_while(|(x, y)| x == y).count();
    if common == 0 {
        return target.to_owned();
    }
    let mut path = PathBuf::new();
    for _ in common..a.len() {
        path.push("..");
    }
    for component in &b[common..] {
        path.push(component.as_os_str());
    }
    if path.as_os_str().is_empty() {
        path.push(".");
    }
    path
}

pub fn manifest(
    f: &Family,
    package: &Path,
    project: &Project,
    requested: &[String],
    base: Option<&Path>,
) -> Result<String> {
    let display = |p: &Path| -> Result<String> {
        let dest = base
            .map(|b| relative(b, p))
            .unwrap_or_else(|| p.to_path_buf());
        Ok(quoted(path_string(&dest)?))
    };
    let mut toml=format!(
        "[workspace]\n\n[package]\nname = \"branchline_subject\"\nversion = \"0.0.0\"\nedition = \"2021\"\npublish = false\n\n[dependencies]\nclient = {{ path = {}, package = {}, default-features = {} }}\n\n[patch.crates-io]\n{} = {{ path = {} }}\n\n[features]\n",
        display(&project.path)?,quoted(&project.package),project.default_features,quoted(&f.plan.package),display(package)?);
    // Cargo validates feature references even when their flags are off.
    // A sibling project may not declare any of this client's flags.
    // Give each saved harness exactly the requests in the witnessed build.
    for name in requested {
        toml.push_str(&format!(
            "{} = [{}]\n",
            quoted(name),
            quoted(&format!("client/{name}"))
        ));
    }
    Ok(toml)
}

fn metadata(
    dir: &Path,
    target_dir: &Path,
    flags: &[String],
    target: &str,
    online: bool,
    timeout: u64,
) -> Result<Value> {
    let mut cmd = cargo_command(online, target_dir, dir)?;
    cmd.args(["metadata", "--format-version", "1", "--no-default-features"]);
    if !flags.is_empty() {
        cmd.arg("--features").arg(flags.join(","));
    }
    // Unfiltered metadata includes normal edges from inactive platforms.
    // The caller resolves "host" to the concrete compiler target.
    cmd.args(["--filter-platform", target]);
    if execute(&mut cmd, dir, timeout)? != Some(0) {
        let err = fs::read_to_string(dir.join("stderr"))?;
        return Err(format!(
            "project resolution: {}",
            err.chars().take(700).collect::<String>()
        )
        .into());
    }
    Ok(serde_json::from_slice(&fs::read(dir.join("stdout"))?)?)
}

pub struct Selected {
    pub edge: String,
    pub(crate) library: Option<crate::compiler::owners::Library>,
    pub closure: Option<crate::closure::Closure>,
    pub(crate) features: Option<crate::feature_repair::Observation>,
    normal_client: String,
    normal_api: String,
}

fn direct_edge(data: &Value, project: &Project, dep: &Path) -> Option<Selected> {
    let packages = data["packages"].as_array()?;
    let package = |p: &Path| {
        packages.iter().find(|v| {
            v["manifest_path"]
                .as_str()
                .is_some_and(|s| Path::new(s) == p.join("Cargo.toml"))
        })
    };
    let client = package(&project.path)?;
    let actual = package(dep)?;
    let node = data["resolve"]["nodes"]
        .as_array()?
        .iter()
        .find(|n| n["id"] == client["id"])?;
    let edge = node["deps"].as_array()?.iter().find(|e| {
        e["pkg"] == actual["id"]
            && e["dep_kinds"]
                .as_array()
                .is_some_and(|kinds| kinds.iter().any(|d| d["kind"].is_null()))
    })?;
    let package_line = |p: &Value, path: &Path| -> Option<String> {
        let path = path.to_str()?;
        if path.contains(['\n', '\r']) {
            return None;
        }
        Some(format!(
            "{} v{} ({path})",
            p["name"].as_str()?,
            p["version"].as_str()?
        ))
    };
    Some(Selected {
        library: crate::compiler::owners::library(client, edge),
        features: None,
        normal_client: package_line(client, &project.path)?,
        normal_api: package_line(actual, dep)?,
        closure: crate::closure::Closure::new(client, node, project.default_features),
        edge: format!(
            "{} {} -> {} ({} {})",
            client["name"].as_str()?,
            client["version"].as_str()?,
            edge["name"].as_str()?,
            actual["name"].as_str()?,
            actual["version"].as_str()?
        ),
    })
}

pub struct Selection<'a> {
    pub dir: &'a Path,
    pub target_dir: &'a Path,
    pub flags: &'a [String],
    pub target: &'a str,
    pub online: bool,
    pub timeout: u64,
    pub record_features: bool,
}

impl Selection<'_> {
    // An active build dependency can leave an *inactive* normal dep_kind in
    // cargo metadata even with --filter-platform. Independently demand the
    // two edges in the normal-only tree of the exact same locked harness.
    fn confirm_normal(&self, mut selected: Selected, data: &Value) -> Result<Selected> {
        let mut cmd = cargo_command(self.online, self.target_dir, self.dir)?;
        cmd.args([
            "tree",
            "--locked",
            "--edges",
            "normal",
            "--prefix",
            "depth",
            "--format",
            "{p}\t{f}|",
            "--no-default-features",
            "--no-dedupe",
            "--depth",
            "2",
            "--target",
            self.target,
        ]);
        if !self.flags.is_empty() {
            cmd.arg("--features").arg(self.flags.join(","));
        }
        if execute(&mut cmd, self.dir, self.timeout)? != Some(0) {
            return Err("could not verify the active Cargo dependency tree".into());
        }
        let tree = fs::read_to_string(self.dir.join("stdout"))?;
        let mut in_client = false;
        let mut found = false;
        let mut active = vec![];
        let mut client_features = None;
        for line in tree.lines() {
            let (unit, labels) = line
                .strip_suffix('|')
                .and_then(|s| s.rsplit_once('\t'))
                .ok_or("unexpected cargo tree output")?;
            if let Some(name) = unit.strip_prefix('1') {
                in_client = name == selected.normal_client;
                if in_client && client_features.replace(labels).is_some() {
                    return Err("ambiguous client unit in the active tree".into());
                }
            } else if in_client {
                if let Some(name) = unit.strip_prefix('2') {
                    found |= name == selected.normal_api;
                    active.push((name, labels));
                }
            }
        }
        if !found {
            return Err(
                "the patched package is absent from the active normal dependency tree".into(),
            );
        }
        if self.record_features {
            selected.features = crate::feature_repair::Observation::new(
                data,
                client_features.ok_or("client absent from tree")?,
                active,
            );
        }
        Ok(selected)
    }
    pub fn verify(&self, project: &Project, dep: &Path, name: &str) -> Result<Selected> {
        let resolve = || {
            metadata(
                self.dir,
                self.target_dir,
                self.flags,
                self.target,
                self.online,
                self.timeout,
            )
        };
        let initial = resolve()?;
        if let Some(edge) = direct_edge(&initial, project, dep) {
            return self.confirm_normal(edge, &initial);
        }
        // Pin only our disposable harness lock. The consumer's own manifest,
        // lockfile and dependency constraints remain untouched.
        let mut cmd = cargo_command(self.online, self.target_dir, self.dir)?;
        cmd.args([
            "metadata",
            "--format-version",
            "1",
            "--no-deps",
            "--manifest-path",
        ])
        .arg(dep.join("Cargo.toml"));
        if execute(&mut cmd, self.dir, self.timeout)? != Some(0) {
            return Err("could not identify patch version".into());
        }
        let doc: Value = serde_json::from_slice(&fs::read(self.dir.join("stdout"))?)?;
        let v = doc["packages"]
            .as_array()
            .and_then(|pkgs| pkgs.iter().find(|p| p["name"] == name))
            .and_then(|p| p["version"].as_str())
            .ok_or("patch version not found")?;
        let mut update = cargo_command(self.online, self.target_dir, self.dir)?;
        update.args(["update", "-p", name, "--precise", v]);
        if execute(&mut update, self.dir, self.timeout)? != Some(0) {
            return Err(format!(
                "Cargo did not select the proposed {name} {v} in the isolated lockfile"
            )
            .into());
        }
        let final_graph = resolve()?;
        let selected = direct_edge(&final_graph, project, dep).ok_or_else(|| {
            format!("Cargo did not resolve a direct normal dependency on the proposed {name}")
        })?;
        self.confirm_normal(selected, &final_graph)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sibling_relative_reference() {
        assert_eq!(
            relative(Path::new("/repos/out/old"), Path::new("/repos/lib")),
            PathBuf::from("../../lib")
        );
    }
}
