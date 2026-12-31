//! Bounded textual Git patches created and reapplied in private copies.
use crate::Result;
use std::{path::Path, process::Command};

pub(crate) fn git(dir: &Path) -> Command {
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

pub(crate) fn apply(root: &Path, file: &Path, reverse: bool) -> Result<()> {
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
        if !response.status.success() {
            return Err("private Git patch did not round-trip".into());
        }
    }
    Ok(())
}
