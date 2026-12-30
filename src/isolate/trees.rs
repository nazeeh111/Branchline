//! A revision is a set of complete file choices on a fixed package
//! boundary. The compiler always sees the same private library path.
use super::region::Region;
use crate::{
    compiler::Scratch,
    conditional::{self, Files, Reads},
    Result,
};
use serde::Serialize;
use std::{
    collections::BTreeSet,
    fs,
    io::Write,
    path::{Path, PathBuf},
};

pub(super) const MAX_EDITS: usize = 512;

#[derive(Serialize)]
pub(super) struct Edit {
    pub path: String,
    pub before_bytes: Option<usize>,
    pub after_bytes: Option<usize>,
}

pub(super) struct Trees {
    pub edits: Vec<Edit>,
    old: Files,
    new: Files,
    checkout: Scratch,
    selected: Vec<usize>,
    pub package: String,
    pub targets: BTreeSet<String>,
}

fn copy_file(root: &Path, path: &str, bytes: &[u8]) -> Result<()> {
    let dest = root.join(path);
    fs::create_dir_all(dest.parent().ok_or("missing parent")?)?;
    // Also reject distinct names that alias on the current filesystem.
    fs::File::create_new(&dest)?.write_all(bytes)?;
    Ok(())
}

pub(super) fn write(root: &Path, tree: &Files) -> Result<()> {
    fs::create_dir(root)?;
    for (path, data) in tree {
        copy_file(root, path, data)?;
    }
    Ok(())
}

impl Trees {
    pub fn open(before: &Path, after: &Path, timeout: u64) -> Result<Self> {
        let old = conditional::snapshot(before)?;
        let new = conditional::snapshot(after)?;
        if !conditional::boundary(&old, &new) {
            let names: BTreeSet<_> = old
                .keys()
                .chain(new.keys())
                .filter(|s| !conditional::variable(s) && old.get(*s) != new.get(*s))
                .collect();
            return Err(format!("isolate requires identical package inputs outside library sources. Differing paths include {:?}. Compare complete releases with 'branchline check'.", names.iter().take(4).collect::<Vec<_>>()).into());
        }
        let package = conditional::standalone(before, timeout)?.ok_or(
            "isolate needs a standalone library without active external dependencies or build scripts"
        )?;
        if conditional::standalone(after, timeout)?.as_ref() != Some(&package) {
            return Err("expected a matching standalone library".into());
        }
        let names: BTreeSet<_> = old.keys().chain(new.keys()).collect();
        let mut edits = vec![];
        for name in &names {
            let a = old.get(*name);
            let b = new.get(*name);
            if a != b {
                if Path::new(name)
                    .ancestors()
                    .skip(1)
                    .any(|p| p.to_str().is_some_and(|s| names.contains(&s.to_string())))
                {
                    return Err("file/directory swaps are not independent file choices".into());
                }
                edits.push(Edit {
                    path: (*name).clone(),
                    before_bytes: a.map(|v| v.len()),
                    after_bytes: b.map(|v| v.len()),
                });
            }
        }
        if edits.is_empty() || edits.len() > MAX_EDITS {
            return Err(format!(
                "expected 1 to {MAX_EDITS} changed library files, found {}",
                edits.len()
            )
            .into());
        }
        let checkout = Scratch::new()?;
        let root = checkout.0.join("api");
        write(&root, &old)?;
        // Test the whole union in the same filesystem. Do not let alternate
        // paths shadow one another on a case-insensitive volume.
        for edit in &edits {
            if edit.before_bytes.is_none() {
                copy_file(&root, &edit.path, &[])?;
            }
        }
        for edit in &edits {
            if edit.before_bytes.is_none() {
                remove(&root, &edit.path)?;
            }
        }
        Ok(Self {
            edits,
            old,
            new,
            checkout,
            selected: vec![],
            package: package.name,
            targets: package.targets,
        })
    }

    pub fn width(&self) -> usize {
        self.edits.len()
    }

    pub fn assert_unchanged(&self, before: &Path, after: &Path, out: &Path) -> Result<()> {
        // The lease is the only output written before this check. Permit
        // --out inside a checkout without suppressing any user file there.
        let current = |root: &Path| -> Result<Files> {
            let mut files = conditional::snapshot(root)?;
            if let Some(owned) = out
                .join(".branchline-running")
                .strip_prefix(root)
                .ok()
                .and_then(Path::to_str)
            {
                files.remove(owned);
            }
            Ok(files)
        };
        if self.old != current(before)? || self.new != current(after)? {
            return Err("source inputs changed during the investigation".into());
        }
        Ok(())
    }

    pub fn select(&mut self, next: &[usize]) -> Result<PathBuf> {
        let root = self.checkout.0.join("api");
        for (i, edit) in self.edits.iter().enumerate() {
            let is_new = next.binary_search(&i).is_ok();
            let was_new = self.selected.binary_search(&i).is_ok();
            if is_new == was_new {
                continue;
            }
            let first = if was_new { &self.new } else { &self.old };
            let second = if is_new { &self.new } else { &self.old };
            if first.contains_key(&edit.path) {
                remove(&root, &edit.path)?;
            }
            if let Some(data) = second.get(&edit.path) {
                copy_file(&root, &edit.path, data)?;
            }
        }
        self.selected = next.to_vec();
        Ok(root)
    }

    // A changed byte can be ignored only when rustc did not request it.
    // Pin all additions/removals even on a negative lookup. This also
    // preserves directory shape, aliases and alternate module candidates.
    pub fn guard(&self, inputs: &Reads) -> Option<Region> {
        let root = self.checkout.0.join("api");
        let available = |name: &String| {
            let source = if self.selected.iter().any(|&i| &self.edits[i].path == name) {
                &self.new
            } else {
                &self.old
            };
            source.contains_key(name) && root.join(name).is_file()
        };
        if !inputs.library_unchanged()
            || !inputs
                .text
                .iter()
                .chain(&inputs.binary)
                .chain(&inputs.present)
                .chain(&inputs.dependencies)
                .all(available)
            || !inputs
                .missing
                .iter()
                .all(|p| matches!(root.join(p).try_exists(), Ok(false)))
        {
            return None;
        }
        let mut region = Region::any(self.width());
        for (i, e) in self.edits.iter().enumerate() {
            if e.before_bytes.is_none()
                || e.after_bytes.is_none()
                || inputs.text.contains(&e.path)
                || inputs.binary.contains(&e.path)
                || inputs.dependencies.contains(&e.path)
            {
                region.fix(i, self.selected.binary_search(&i).is_ok());
            }
        }
        Some(region)
    }

    pub fn materialize(&self, selected: &[usize]) -> Files {
        let mut files = self.old.clone();
        for &i in selected {
            let p = &self.edits[i].path;
            if let Some(v) = self.new.get(p) {
                files.insert(p.clone(), v.clone());
            } else {
                files.remove(p);
            }
        }
        files
    }
}

fn remove(root: &Path, name: &str) -> Result<()> {
    let file = root.join(name);
    fs::remove_file(&file)?;
    for parent in file.ancestors().skip(1) {
        if parent == root || fs::read_dir(parent)?.next().is_some() {
            break;
        }
        fs::remove_dir(parent)?;
    }
    Ok(())
}
