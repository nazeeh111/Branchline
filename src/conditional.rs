//! Exact source observations for a restricted family of alternative library
//! trees. A private, stable package location fixes path-sensitive rustc inputs.
//! The compiler, never a source scanner, determines which reads are required.
use crate::{
    compiler::{cargo_command, execute, Runner, Scratch, Status},
    model::Family,
    Result,
};
use serde::Serialize;
use serde_json::Value;
use std::{
    collections::{BTreeMap as Map, BTreeSet as Set},
    fs,
    path::{Component, Path, PathBuf},
    sync::Arc,
};

pub(crate) const PER_TREE: u64 = 64 * 1024 * 1024;
const FAMILY: u64 = 256 * 1024 * 1024;
pub(crate) type Files = Map<String, Arc<[u8]>>;

/// Compare bytes, not hash guesses. Alternative versions of an unchanged
/// file share one allocation. Account for every path on every revision.
#[derive(Default)]
struct Storage {
    by_path: Map<String, Vec<Arc<[u8]>>>,
    bytes: u64,
}

impl Storage {
    fn admit(&mut self, tree: &mut Files) -> Result<()> {
        let mut cost = 0u64;
        let mut new = Vec::new();
        for (name, data) in tree {
            cost += 256 + name.len() as u64;
            if let Some(prior) = self
                .by_path
                .get(name)
                .and_then(|versions| versions.iter().find(|x| x.as_ref() == data.as_ref()))
            {
                *data = Arc::clone(prior);
            } else {
                cost += data.len() as u64;
                new.push((name.clone(), Arc::clone(data)));
            }
        }
        if self.bytes + cost > FAMILY {
            return Err("revision family storage limit reached".into());
        }
        for (name, data) in new {
            self.by_path.entry(name).or_default().push(data);
        }
        self.bytes += cost;
        Ok(())
    }
}

fn collect(
    root: &Path,
    rel: &Path,
    files: &mut Files,
    limit: &mut u64,
    script: bool,
) -> Result<()> {
    if rel.components().count() > 48 {
        return Err("revision tree too deep".into());
    }
    let prior = files.len();
    for item in fs::read_dir(root.join(rel))? {
        let item = item?;
        let name = item.file_name();
        let s = name.to_str().ok_or("non UTF-8 path")?;
        if matches!(s, ".git" | ".branchline") || (rel.as_os_str().is_empty() && s == "target") {
            continue;
        }
        if matches!(s, ".env" | ".cargo")
            || s.starts_with(".env.")
            || s.chars().any(char::is_control)
        {
            return Err("unsupported package configuration or path".into());
        }
        let path = rel.join(name);
        let kind = item.file_type()?;
        *limit = limit
            .checked_sub(256)
            .ok_or("revision snapshot limit reached")?;
        if kind.is_dir() {
            collect(root, &path, files, limit, script)?;
        } else if kind.is_file() {
            let size = item.metadata()?.len();
            *limit = limit
                .checked_sub(size)
                .ok_or("revision snapshot limit reached")?;
            let bytes = fs::read(item.path())?;
            if bytes.len() as u64 != size {
                return Err("revision changed during snapshot".into());
            }
            files.insert(
                path.to_str().ok_or("non UTF-8 path")?.to_owned(),
                bytes.into(),
            );
        } else {
            return Err("symlink or special revision input".into());
        }
    }
    if script && !rel.as_os_str().is_empty() && files.len() == prior {
        return Err(format!(
            "empty directory {} cannot be represented for a build script",
            rel.display()
        )
        .into());
    }
    Ok(())
}

pub(crate) fn snapshot(root: &Path) -> Result<Files> {
    isolation_snapshot(root, false)
}

pub(crate) fn isolation_snapshot(root: &Path, allow_script: bool) -> Result<Files> {
    let mut limit = PER_TREE;
    let mut files = Files::new();
    collect(root, Path::new(""), &mut files, &mut limit, allow_script)?;
    if !files.contains_key("src/lib.rs") || !files.contains_key("Cargo.toml") {
        return Err("requires Cargo.toml and a library at src/lib.rs".into());
    }
    if files.contains_key("build.rs") && !allow_script {
        return Err("build.rs needs explicit trust. For a trusted library use isolate --allow-build-script for individual checks.".into());
    }
    Ok(files)
}

// Cargo can discover targets even without opening their source. The only
// permitted differences are below src/, excluding auto-discovered binaries.
pub(crate) fn variable(name: &str) -> bool {
    name.starts_with("src/") && name != "src/main.rs" && !name.starts_with("src/bin/")
}

pub(crate) fn boundary(a: &Files, b: &Files) -> bool {
    let fixed = |p: &&String| !variable(p);
    a.keys().filter(fixed).eq(b.keys().filter(fixed))
        && a.iter()
            .filter(|(p, _)| !variable(p))
            .all(|(p, bytes)| b.get(p) == Some(bytes))
}

#[derive(PartialEq)]
pub(crate) struct Package {
    pub name: String,
    pub features: Set<String>,
    pub targets: Set<String>,
    pub can_share: bool,
}

pub(crate) fn standalone(root: &Path, timeout: u64) -> Result<Option<Package>> {
    isolation_package(root, timeout, false)
}

pub(crate) fn isolation_package(
    root: &Path,
    timeout: u64,
    allow_script: bool,
) -> Result<Option<Package>> {
    let scratch = Scratch::new()?;
    let mut cmd = cargo_command(false, &scratch.0.join("target"), &scratch.0)?;
    cmd.args([
        "metadata",
        "--frozen",
        "--no-deps",
        "--format-version",
        "1",
        "--manifest-path",
    ])
    .arg(root.join("Cargo.toml"));
    if execute(&mut cmd, &scratch.0, timeout)? != Some(0) {
        return Ok(None);
    }
    let data: Value = serde_json::from_slice(&fs::read(scratch.0.join("stdout"))?)?;
    // Auxiliary workspace packages such as xtask can coexist with a
    // library at the workspace root. Select by manifest, never position.
    let Some(packages) = data["packages"].as_array() else {
        return Ok(None);
    };
    let root_manifest = root.join("Cargo.toml");
    let mut roots = packages
        .iter()
        .filter(|p| p["manifest_path"].as_str().map(Path::new) == Some(root_manifest.as_path()));
    let Some(pkg) = roots.next() else {
        return Ok(None);
    };
    if roots.next().is_some() {
        return Ok(None);
    }
    let Some(targets) = pkg["targets"].as_array() else {
        return Ok(None);
    };
    let Some(deps) = pkg["dependencies"].as_array() else {
        return Ok(None);
    };
    let eligible = data["workspace_root"].as_str().map(Path::new) == Some(root)
        // The isolation command can still check a registry client
        // directly. Sharing needs a leaf and two fresh compiler artifacts.
        && deps.iter().all(|d|d["kind"]=="dev" || ((d["kind"].is_null() || allow_script && d["kind"]=="build") &&
           d["source"].as_str().is_some_and(|s|s.starts_with("registry+"))))
        && targets
            .iter()
            .all(|t| t["kind"][0] != "proc-macro" && (t["kind"][0] != "custom-build" ||
                allow_script && t["src_path"].as_str().map(Path::new) == Some(root.join("build.rs").as_path())))
        && targets.iter().any(|t| {
            (t["kind"][0] == "lib" || t["kind"][0] == "rlib")
                && t["src_path"].as_str().map(Path::new) == Some(root.join("src/lib.rs").as_path())
        });
    let Some(name) = pkg["name"].as_str().filter(|_| eligible) else {
        return Ok(None);
    };
    let mut paths = Set::new();
    for member in packages {
        let Some(manifest) = member["manifest_path"]
            .as_str()
            .and_then(|s| Path::new(s).strip_prefix(root).ok())
        else {
            return Ok(None);
        };
        if manifest.starts_with("src") {
            return Ok(None);
        }
        let Some(entries) = member["targets"].as_array() else {
            return Ok(None);
        };
        for path in std::iter::once(manifest).chain(entries.iter().map(|t| {
            t["src_path"]
                .as_str()
                .and_then(|s| Path::new(s).strip_prefix(root).ok())
                .unwrap_or(Path::new(""))
        })) {
            if path.as_os_str().is_empty()
                || !path.components().all(|c| matches!(c, Component::Normal(_)))
            {
                return Ok(None);
            }
            paths.insert(path.to_str().ok_or("invalid target path")?.to_owned());
        }
    }
    Ok(Some(Package {
        name: name.to_owned(),
        features: pkg["features"]
            .as_object()
            .ok_or("missing package features")?
            .keys()
            .cloned()
            .collect(),
        targets: paths,
        can_share: !allow_script
            && deps
                .iter()
                .all(|d| d["kind"] == "dev" || d["optional"] == true),
    }))
}

#[derive(Clone, Default, Debug, Serialize)]
pub struct Reads {
    pub(crate) text: Set<String>,
    pub(crate) binary: Set<String>,
    pub(crate) present: Set<String>,
    pub(crate) missing: Set<String>,
    missing_library: Set<String>,
    #[serde(skip_serializing_if = "Set::is_empty")]
    pub(crate) dependencies: Set<String>,
}

// This is also checked when parsing the driver's receipt. Accept only an
// actual open that still fails with NotFound, not permission or encoding
// errors. No path supplied by a saved report is ever opened.
fn missing_library(name: &str) -> bool {
    const ROOT: &str = "/rustc/b90dc1e597db0bbc0cab0eccb39747b1a9d7e607/library/";
    name.ends_with(".rs")
        && !name
            .split('/')
            .any(|s| s.is_empty() || s == "." || s == "..")
        && name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"/_.-".contains(&c))
        && matches!(fs::File::open(Path::new(ROOT).join(name)), Err(e) if e.kind() == std::io::ErrorKind::NotFound)
}

impl Reads {
    pub(crate) fn from_dependencies(dependencies: Set<String>) -> Self {
        Self {
            dependencies,
            ..Self::default()
        }
    }

    pub(crate) fn library_unchanged(&self) -> bool {
        self.missing_library.iter().all(|p| missing_library(p))
    }
}

pub(crate) fn receipt(raw: &str) -> Option<Reads> {
    let mut lines = raw.lines();
    if lines.next()? != "branchline-inputs-v1" {
        return None;
    }
    let mut reads = Reads::default();
    let mut n = 0;
    while let Some(line) = lines.next() {
        let (op, path) = line.split_once('\t')?;
        if op == "complete" {
            return (path.parse::<usize>().ok()? == n
                && lines.next().is_none()
                && reads.text.contains("src/lib.rs"))
            .then_some(reads);
        }
        if path.is_empty()
            || path.chars().any(char::is_control)
            || !Path::new(path)
                .components()
                .all(|c| matches!(c, Component::Normal(_)))
        {
            return None;
        }
        let set = match op {
            "T" => &mut reads.text,
            "B" => &mut reads.binary,
            "+" => &mut reads.present,
            "-" => &mut reads.missing,
            "S" if missing_library(path) => &mut reads.missing_library,
            _ => return None,
        };
        if !set.insert(path.to_owned()) {
            return None;
        }
        n += 1;
    }
    None
}

fn changed<'a>(a: &Files, b: &Files, reads: &'a Reads, root: &Path) -> Option<&'a str> {
    for p in reads.text.iter().chain(&reads.binary) {
        if !a.contains_key(p) || a.get(p) != b.get(p) {
            return Some(p);
        }
    }
    for p in &reads.present {
        if !a.contains_key(p) || !b.contains_key(p) {
            return Some(p);
        }
    }
    for p in &reads.missing {
        // An added mod.rs can invalidate resolution even when every file
        // actually read by the representative still has identical bytes.
        if !matches!(root.join(p).try_exists(), Ok(false)) || b.contains_key(p) {
            return Some(p);
        }
    }
    None
}

#[derive(Debug, Serialize)]
pub struct Observation {
    pub run: usize,
    pub revision: usize,
    pub target: usize,
    pub mask: u64,
    pub queries: Vec<Option<usize>>,
    pub inputs: Reads,
    pub valid: Vec<usize>,
    pub changed: Map<usize, String>,
}

#[derive(Debug, Default, Serialize)]
pub struct Revisions {
    pub cohorts: Vec<Vec<usize>>,
    pub observations: Vec<Observation>,
    pub reused: usize,
    pub stored_bytes: u64,
    pub untracked: usize,
    pub excluded: Map<usize, String>,
}

pub(crate) struct Table {
    files: Vec<Option<Files>>,
    scratch: Scratch,
    installed: Option<usize>,
    pub record: Revisions,
}

impl Table {
    pub fn new(f: &Family, runner: &Runner) -> Result<Self> {
        let mut record = Revisions::default();
        let mut pool = Storage::default();
        let mut files: Vec<Option<Files>> = vec![];
        for (i, root) in f.paths.iter().enumerate() {
            let result = snapshot(root).and_then(|mut tree| {
                if standalone(root, runner.settings.timeout)?.is_some_and(|p| {
                    p.can_share
                        && p.name == f.plan.package
                        && p.targets.iter().all(|k| tree.contains_key(k))
                }) {
                    pool.admit(&mut tree)?;
                    Ok(tree)
                } else {
                    Err("not a standalone dependency-free library".into())
                }
            });
            match result {
                Ok(tree) => {
                    if let Some(group) = record
                        .cohorts
                        .iter_mut()
                        .find(|g| boundary(files[g[0]].as_ref().unwrap(), &tree))
                    {
                        group.push(i);
                    } else {
                        record.cohorts.push(vec![i]);
                    }
                    files.push(Some(tree));
                }
                Err(e) => {
                    record.excluded.insert(i, e.to_string());
                    files.push(None);
                }
            }
        }
        for group in &record.cohorts {
            if let [single] = group.as_slice() {
                record
                    .excluded
                    .insert(*single, "no matching manifest and package boundary".into());
                files[*single] = None;
            }
        }
        record.cohorts.retain(|g| g.len() > 1);
        record.stored_bytes = pool.bytes;
        Ok(Self {
            files,
            scratch: Scratch::new()?,
            installed: None,
            record,
        })
    }

    pub fn install(&mut self, revision: usize) -> Result<Option<PathBuf>> {
        let Some(files) = &self.files[revision] else {
            return Ok(None);
        };
        let root = self.scratch.0.join("leaf");
        if self.installed != Some(revision) {
            if self.installed.is_some() {
                fs::remove_dir_all(&root)?;
            }
            fs::create_dir(&root)?;
            for (name, data) in files {
                let path = root.join(name);
                fs::create_dir_all(path.parent().ok_or("missing file parent")?)?;
                fs::write(path, data)?;
            }
            self.installed = Some(revision);
        }
        Ok(Some(root))
    }

    pub fn lookup(&mut self, r: usize, t: usize, mask: u64, q: Option<usize>) -> Option<usize> {
        let proof = self.record.observations.iter().find(|o| {
            o.target == t
                && o.mask == mask
                && o.queries.contains(&q)
                && o.valid.contains(&r)
                && o.inputs.library_unchanged()
        })?;
        self.record.reused += 1;
        Some(proof.run)
    }

    pub fn publish(
        &mut self,
        f: &Family,
        runner: &Runner,
        run: usize,
        mask: u64,
        queries: Vec<Option<usize>>,
    ) {
        let Some(r) = self.installed else { return };
        let checked = &runner.runs[run];
        if checked.status != Status::Pass
            || checked.role != "batch"
            || checked.compiler_reads.is_none()
            || checked.revision != f.plan.revisions[r].id
        {
            return;
        }
        let Some(inputs) = runner.observed_inputs(run, &self.scratch.0.join("leaf")) else {
            self.record.untracked += 1;
            return;
        };
        let Some(group) = self.record.cohorts.iter().find(|g| g.contains(&r)) else {
            return;
        };
        let first = self.files[r].as_ref().unwrap();
        let mut valid = vec![];
        let mut differences = Map::new();
        for &v in group {
            let candidate = self.files[v].as_ref().unwrap();
            if let Some(path) = changed(first, candidate, &inputs, &f.paths[v]) {
                differences.insert(v, path.to_owned());
            } else {
                valid.push(v);
            }
        }
        if !valid.contains(&r) {
            self.record.untracked += 1;
            return;
        }
        let t = f
            .plan
            .targets
            .iter()
            .position(|t| *t == checked.target)
            .unwrap();
        self.record.observations.push(Observation {
            run,
            revision: r,
            target: t,
            mask,
            queries,
            inputs,
            valid,
            changed: differences,
        });
    }

    pub fn finish(self, f: &Family) -> Result<Revisions> {
        // Catch ordinary edits while the campaign ran. Immutability remains
        // a requirement: this cannot detect a change that has been undone.
        for (i, tree) in self.files.iter().enumerate() {
            if let Some(tree) = tree {
                if *tree != snapshot(&f.paths[i])? {
                    return Err("revision changed during conditional analysis".into());
                }
            }
        }
        if !self
            .record
            .observations
            .iter()
            .all(|o| o.inputs.library_unchanged())
        {
            return Err(
                "standard library source lookup changed during conditional analysis".into(),
            );
        }
        Ok(self.record)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn negative_lookup_is_a_dependency() {
        let dir = Scratch::new().unwrap();
        let mut tree = Files::from([
            ("src/lib.rs".into(), vec![1].into()),
            ("src/x.rs".into(), vec![2].into()),
        ]);
        let reads = receipt(
            "branchline-inputs-v1\nT\tsrc/lib.rs\nT\tsrc/x.rs\n-\tsrc/x/mod.rs\ncomplete\t3\n",
        )
        .unwrap();
        assert_eq!(changed(&tree, &tree, &reads, &dir.0), None);
        let old = tree.clone();
        tree.insert("src/x/mod.rs".into(), vec![3].into());
        assert_eq!(changed(&old, &tree, &reads, &dir.0), Some("src/x/mod.rs"));
        tree.remove("src/x/mod.rs");
        tree.insert("src/unrelated.rs".into(), vec![0].into());
        assert_eq!(changed(&old, &tree, &reads, &dir.0), None);
        tree.insert("src/x.rs".into(), vec![4].into());
        assert_eq!(changed(&old, &tree, &reads, &dir.0), Some("src/x.rs"));
    }

    #[test]
    fn exact_common_bytes_share_storage() {
        let mut storage = Storage::default();
        let make = |value: u8| {
            Files::from([
                ("a".into(), vec![7; 1000].into()),
                ("b".into(), vec![value; 10].into()),
            ])
        };
        let mut first = make(1);
        let mut other = make(2);
        storage.admit(&mut first).unwrap();
        storage.admit(&mut other).unwrap();
        assert!(Arc::ptr_eq(&first["a"], &other["a"]));
        assert!(!Arc::ptr_eq(&first["b"], &other["b"]));
        assert_eq!(storage.bytes, 4 * 257 + 1020);
    }

    #[test]
    fn require_complete_observations() {
        for name in [
            "/abs.rs",
            "../outside.rs",
            "a/../out.rs",
            "a///b.rs",
            "a.txt",
            "bad:.rs",
        ] {
            assert!(!missing_library(name));
            assert!(receipt(&format!(
                "branchline-inputs-v1\nT\tsrc/lib.rs\nS\t{name}\ncomplete\t2\n"
            ))
            .is_none());
        }
        for body in ["opaque\t1\n", "complete\t2\n", "complete\t1\nunused\n", ""] {
            assert!(receipt(&format!("branchline-inputs-v1\nT\tsrc/lib.rs\n{body}")).is_none());
        }
        assert!(receipt("branchline-inputs-v1\nT\tsrc/lib.rs\n-\t../x\ncomplete\t2\n").is_none());
    }
}
