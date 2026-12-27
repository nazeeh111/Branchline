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
    for name in &f.plan.features {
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
    let mut cmd = cargo_command(online, target_dir);
    cmd.args(["metadata", "--format-version", "1", "--no-default-features"]);
    if !flags.is_empty() {
        cmd.arg("--features").arg(flags.join(","));
    }
    if target != "host" {
        cmd.args(["--filter-platform", target]);
    }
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
    pub closure: Option<crate::closure::Closure>,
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
    Some(Selected {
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
}

impl Selection<'_> {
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
            return Ok(edge);
        }
        // Pin only our disposable harness lock. The consumer's own manifest,
        // lockfile and dependency constraints remain untouched.
        let mut cmd = cargo_command(self.online, self.target_dir);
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
        let mut update = cargo_command(self.online, self.target_dir);
        update.args(["update", "-p", name, "--precise", v]);
        if execute(&mut update, self.dir, self.timeout)? != Some(0) {
            return Err(format!(
                "Cargo did not select the proposed {name} {v} in the isolated lockfile"
            )
            .into());
        }
        direct_edge(&resolve()?, project, dep).ok_or_else(|| {
            format!("Cargo did not resolve a direct normal dependency on the proposed {name}")
                .into()
        })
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
