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
    #[serde(skip_serializing_if = "Option::is_none")]
    pub hunk: Option<super::hunks::Hunk>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub declaration: Option<String>,
}

pub(super) struct Trees {
    pub edits: Vec<Edit>,
    pub frozen: Vec<String>,
    pub original: Files,
    old: Files,
    new: Files,
    checkout: Scratch,
    selected: Vec<usize>,
    pub package: String,
    pub can_share: bool,
    pub allow_script: bool,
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

pub(super) struct Alignment<'a> {
    pub source_only: bool,
    pub items: bool,
    pub hunks: bool,
    pub split: &'a [String],
    pub allow_script: bool,
    pub timeout: u64,
}

impl Trees {
    pub fn open(opt: &super::options::Options) -> Result<Self> {
        Self::align(
            &opt.before,
            &opt.after,
            Alignment {
                source_only: opt.source_only,
                items: opt.items,
                hunks: opt.hunks,
                split: &opt.split,
                allow_script: opt.allow_script,
                timeout: opt.timeout,
            },
        )
    }

    pub fn align(before: &Path, after: &Path, opt: Alignment<'_>) -> Result<Self> {
        let (timeout, source_only) = (opt.timeout, opt.source_only);
        let mut split: BTreeSet<_> = opt.split.iter().collect();
        let old = conditional::isolation_snapshot(before, opt.allow_script)?;
        let original = conditional::isolation_snapshot(after, opt.allow_script)?;
        let mut new = original.clone();
        let mut frozen = vec![];
        if !conditional::boundary(&old, &new) {
            let names: BTreeSet<_> = old
                .keys()
                .chain(new.keys())
                .filter(|s| !conditional::variable(s) && old.get(*s) != new.get(*s))
                .cloned()
                .collect();
            if !source_only {
                return Err(format!("package inputs differ outside the library. Examples {:?}. Use --source-only to freeze the baseline manifest and non-library files, or 'branchline check' to compare full releases.", names.iter().take(4).collect::<Vec<_>>()).into());
            }
            frozen = names.into_iter().collect();
            new.retain(|name, _| conditional::variable(name));
            for (name, data) in &old {
                if !conditional::variable(name) {
                    new.insert(name.clone(), data.clone());
                }
            }
        }
        let package = conditional::isolation_package(before, timeout,opt.allow_script)?.ok_or(
            "isolate needs a package-root library with registry dependencies. Only a trusted root build.rs is supported with --allow-build-script.",
        )?;
        let other = conditional::isolation_package(after, timeout, opt.allow_script)?
            .ok_or("expected a standalone library as the donor")?;
        if other.name != package.name || (!source_only && other != package) {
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
                let mut add = |hunk, declaration| {
                    edits.push(Edit {
                        path: (*name).clone(),
                        before_bytes: a.map(|v| v.len()),
                        after_bytes: b.map(|v| v.len()),
                        hunk,
                        declaration,
                    })
                };
                let explicit = split.remove(*name);
                let modified = name.ends_with(".rs") && a.is_some() && b.is_some();
                if opt.items && modified {
                    let (Some(a), Some(b)) = (a, b) else {
                        unreachable!()
                    };
                    if let Some(parts) = super::items::split(a, b)? {
                        for (h, declaration) in parts {
                            add(Some(h), declaration);
                        }
                    } else {
                        add(None, None);
                    }
                } else if explicit || opt.hunks && modified {
                    let (Some(a), Some(b)) = (a, b) else {
                        return Err(format!(
                            "splitting requires an existing file on both sides: {name}"
                        )
                        .into());
                    };
                    if !name.ends_with(".rs") {
                        return Err("only changed Rust source files can be split".into());
                    }
                    for h in super::hunks::split(a, b)? {
                        add(Some(h), None);
                    }
                } else {
                    add(None, None);
                }
                if edits.len() > MAX_EDITS {
                    return Err(
                        "more than 512 independent edits, select fewer files with --split".into(),
                    );
                }
            }
        }
        if !split.is_empty() {
            return Err(format!(
                "--split expects changed relative paths under src/. Unmatched paths {split:?}"
            )
            .into());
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
            frozen,
            original,
            old,
            new,
            checkout,
            selected: vec![],
            can_share: package.can_share,
            allow_script: opt.allow_script,
            package: package.name,
            targets: package.targets,
        })
    }

    // Limit the text inspected for scheduling. This never affects what we
    // send to rustc or use as evidence.
    pub fn fragments(&self, i: usize) -> [&[u8]; 2] {
        let e = &self.edits[i];
        fn part<'a>(tree: &'a Files, path: &str, span: Option<super::hunks::Lines>) -> &'a [u8] {
            let Some(file) = tree.get(path) else {
                return &[];
            };
            let data = span.map_or(&file[..], |r| &file[r.start..r.end]);
            &data[..data.len().min(65536)]
        }
        [
            part(&self.old, &e.path, e.hunk.map(|h| h.before)),
            part(&self.new, &e.path, e.hunk.map(|h| h.after)),
        ]
    }

    pub fn width(&self) -> usize {
        self.edits.len()
    }

    pub fn assert_unchanged(&self, before: &Path, after: &Path, out: &Path) -> Result<()> {
        // The lease is the only output written before this check. Permit
        // --out inside a checkout without suppressing any user file there.
        let current = |root: &Path| -> Result<Files> {
            let mut files = conditional::isolation_snapshot(root, self.allow_script)?;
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
        if self.old != current(before)? || self.original != current(after)? {
            return Err("source inputs changed during the investigation".into());
        }
        Ok(())
    }

    pub fn select(&mut self, next: &[usize]) -> Result<PathBuf> {
        let root = self.checkout.0.join("api");
        let changed: BTreeSet<_> = self
            .edits
            .iter()
            .enumerate()
            .filter(|(i, _)| {
                next.binary_search(i).is_ok() != self.selected.binary_search(i).is_ok()
            })
            .map(|(_, e)| e.path.as_str())
            .collect();
        for path in changed {
            if root.join(path).is_file() {
                remove(&root, path)?;
            }
            if let Some(data) = self.contents(path, next) {
                copy_file(&root, path, &data)?;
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

    fn contents(&self, name: &str, selected: &[usize]) -> Option<std::sync::Arc<[u8]>> {
        let mut chosen = selected
            .iter()
            .map(|&i| &self.edits[i])
            .filter(|e| e.path == name)
            .peekable();
        match chosen.peek() {
            None => self.old.get(name).cloned(),
            Some(edit) if edit.hunk.is_none() => self.new.get(name).cloned(),
            Some(_) => Some(
                super::hunks::apply(
                    &self.old[name],
                    &self.new[name],
                    chosen.map(|e| e.hunk.expect("one edit granularity per path")),
                )
                .into(),
            ),
        }
    }

    pub fn materialize(&self, selected: &[usize]) -> Files {
        let mut files = self.old.clone();
        let paths: BTreeSet<_> = selected
            .iter()
            .map(|&i| self.edits[i].path.as_str())
            .collect();
        for path in paths {
            if let Some(v) = self.contents(path, selected) {
                files.insert(path.to_owned(), v);
            } else {
                files.remove(path);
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
