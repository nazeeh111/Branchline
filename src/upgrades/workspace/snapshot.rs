//! A bounded copy of the current sources, including uncommitted files.
//! Git is used only for a textual delta and round trip inside private storage.
use super::{ensure, Result};
use crate::compiler::Scratch;
use std::{
    collections::BTreeMap,
    fs,
    path::{Component, Path, PathBuf},
    process::Command,
};

const LIMIT: u64 = 96 * 1024 * 1024;

#[derive(PartialEq, Eq)]
struct File {
    data: Vec<u8>,
    #[cfg(unix)]
    mode: u32,
}

#[derive(PartialEq, Eq, Default)]
pub(super) struct Snapshot(BTreeMap<PathBuf, File>);

impl Snapshot {
    pub fn read(root: &Path, out: &Path) -> Result<Self> {
        let mut tree = Self::default();
        let mut budget = LIMIT;
        tree.collect(root, Path::new(""), out, &mut budget)?;
        for file in ["Cargo.toml", "Cargo.lock"] {
            ensure(
                tree.0.contains_key(Path::new(file)),
                "missing workspace input",
            )?;
        }
        Ok(tree)
    }

    fn collect(&mut self, root: &Path, rel: &Path, out: &Path, budget: &mut u64) -> Result<()> {
        ensure(
            rel.components().count() < 64,
            "workspace too deep for patch verification",
        )?;
        for entry in fs::read_dir(root.join(rel))? {
            let entry = entry?;
            let path = entry.path();
            let name = entry.file_name();
            let label = name.to_string_lossy();
            if path == out
                || matches!(
                    &*label,
                    ".git" | ".branchline" | "node_modules" | ".hg" | ".svn"
                )
                || (rel.as_os_str().is_empty() && label == "target")
                || label == ".env"
                || label.starts_with(".env.")
                || (rel.ends_with(".cargo") && !matches!(&*label, "config" | "config.toml"))
            {
                continue;
            }
            let next = rel.join(&name);
            let kind = entry.file_type()?;
            *budget = budget
                .checked_sub(256)
                .ok_or("workspace exceeds copy limit")?;
            if kind.is_dir() {
                self.collect(root, &next, out, budget)?;
                continue;
            }
            ensure(
                kind.is_file(),
                "patch verification skips workspaces with symlinks or special files",
            )?;
            let meta = entry.metadata()?;
            *budget = budget
                .checked_sub(meta.len())
                .ok_or("workspace exceeds 96 MiB copy limit")?;
            let data = fs::read(&path)?;
            ensure(
                data.len() as u64 == meta.len(),
                "source changed while copying",
            )?;
            self.0.insert(
                next,
                File {
                    data,
                    #[cfg(unix)]
                    mode: {
                        use std::os::unix::fs::PermissionsExt;
                        meta.permissions().mode() & 0o777
                    },
                },
            );
        }
        Ok(())
    }

    pub fn write(&self, root: &Path) -> Result<()> {
        fs::create_dir(root)?;
        for (rel, file) in &self.0 {
            let path = root.join(rel);
            fs::create_dir_all(path.parent().ok_or("invalid input path")?)?;
            fs::write(&path, &file.data)?;
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                fs::set_permissions(&path, fs::Permissions::from_mode(file.mode))?;
            }
        }
        Ok(())
    }

    pub fn check(&self, root: &Path, out: &Path) -> Result<()> {
        ensure(
            &Self::read(root, out)? == self,
            "workspace inputs changed during patch verification",
        )
    }

    pub fn diff(&self, edited: &Self, manifests: &[PathBuf]) -> Result<Vec<u8>> {
        ensure(
            self.0.keys().eq(edited.0.keys()),
            "unexpected files after manifest edit",
        )?;
        let scratch = Scratch::new()?;
        let root = &scratch.0;
        let mut count = 0;
        for (rel, original) in &self.0 {
            let updated = &edited.0[rel];
            if original == updated {
                continue;
            }
            ensure(
                rel == Path::new("Cargo.lock") || manifests.contains(rel),
                "edit changed other source files",
            )?;
            ensure(
                rel.components().all(|c| matches!(c, Component::Normal(_))),
                "unexpected patch path",
            )?;
            #[cfg(unix)]
            ensure(
                original.mode == updated.mode,
                "unexpected file permission change",
            )?;
            for (side, f) in [("a", original), ("b", updated)] {
                let path = root.join(side).join(rel);
                fs::create_dir_all(path.parent().ok_or("bad patch path")?)?;
                fs::write(path, &f.data)?;
            }
            count += 1;
        }
        ensure(count > 0, "Cargo made no change")?;
        let diff = git(root)
            .args([
                "diff",
                "--no-index",
                "--no-ext-diff",
                "--no-textconv",
                "--no-color",
                "--no-renames",
                "--no-prefix",
                "--",
                "a",
                "b",
            ])
            .output()?;
        ensure(
            diff.status.code() == Some(1)
                && !diff.stdout.is_empty()
                && diff.stdout.len() <= 128 * 1024,
            "could not produce a bounded Git diff",
        )?;
        std::str::from_utf8(&diff.stdout)?;
        Ok(diff.stdout)
    }
}

fn git(dir: &Path) -> Command {
    let mut command = Command::new("git");
    command
        .current_dir(dir)
        .env_remove("GIT_DIR")
        .env_remove("GIT_INDEX_FILE")
        .env_remove("GIT_WORK_TREE")
        .env("GIT_CEILING_DIRECTORIES", dir.parent().unwrap_or(dir))
        .args(["-c", "core.autocrlf=false"]);
    command
}

pub(super) fn apply(root: &Path, file: &Path, reverse: bool) -> Result<()> {
    for check in [true, false] {
        let mut cmd = git(root);
        cmd.args(["apply", "--whitespace=nowarn"]);
        if check {
            cmd.arg("--check");
        }
        if reverse {
            cmd.arg("--reverse");
        }
        let response = cmd.arg(file).output()?;
        ensure(
            response.status.success(),
            "private Git patch did not round-trip",
        )?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn patch_cannot_include_an_unrelated_source_edit() {
        let temp = Scratch::new().unwrap();
        let dir = &temp.0;
        for f in ["Cargo.toml", "Cargo.lock", "lib.rs"] {
            fs::write(dir.join(f), b"old\n").unwrap();
        }
        let out = dir.join("report");
        let first = Snapshot::read(dir, &out).unwrap();
        fs::write(dir.join("lib.rs"), b"new\n").unwrap();
        let edited = Snapshot::read(dir, &out).unwrap();
        assert!(first.diff(&edited, &[PathBuf::from("Cargo.toml")]).is_err());
    }
}
