//! Recheck a subset against the exact metadata Cargo just built. The
//! invocation exists only in this runner's private scratch directory.
//! No final replay, opaque source or unknown toolchain uses this shortcut.
use super::{diagnostic, execute, Build, Run, Runner, Status, REQUEST, SUBJECT};
use crate::{model::Family, Result};
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeMap,
    ffi::OsString,
    fs,
    path::{Path, PathBuf},
    process::Command,
    time::Instant,
};

#[derive(Serialize, Deserialize)]
pub(super) struct Invocation {
    compiler: PathBuf,
    args: Vec<String>,
}

impl Invocation {
    pub(super) fn capture(cmd: &Command, args: &[OsString]) -> Option<Self> {
        let compiler = PathBuf::from(cmd.get_program());
        if compiler.is_relative() && compiler != Path::new("rustc") {
            return None;
        }
        let args = args
            .iter()
            .map(|s| s.to_str().map(str::to_owned))
            .collect::<Option<Vec<_>>>()?;
        for literal in [
            "--emit=dep-info,metadata",
            "--error-format=json",
            "--edition=2021",
            "src/lib.rs",
            "--out-dir",
        ] {
            if !args.iter().any(|s| s == literal) {
                return None;
            }
        }
        // Reject response files, custom artifact destinations and unknown
        // compiler modes. Let Cargo handle those and all non-UTF8 invocations.
        if args.iter().any(|s| {
            s.starts_with('@')
                || s == "-o"
                || s.starts_with("-Z")
                || s.starts_with("--out-dir=")
                || s.starts_with("--emit=") && s != "--emit=dep-info,metadata"
        }) {
            return None;
        }
        Some(Self { compiler, args })
    }

    fn command(
        &self,
        root: &Path,
        out: &Path,
        request: &Build<'_>,
        local: &[String],
    ) -> Option<Command> {
        let mut cmd = Command::new(&self.compiler);
        let mut it = self.args.iter();
        let mut wrote = false;
        let mut api = false;
        while let Some(s) = it.next() {
            match s.as_str() {
                "--out-dir" => {
                    it.next()?;
                    cmd.arg(s).arg(out);
                    wrote = true;
                }
                "--extern" => {
                    let arg = it.next()?;
                    let path = Path::new(arg.strip_prefix("api=")?);
                    if !path.starts_with(root)
                        || !path.is_file()
                        || path.extension().is_none_or(|ext| ext != "rmeta")
                    {
                        return None;
                    }
                    cmd.arg(s).arg(arg);
                    api = true;
                }
                "-C" => {
                    let opt = it.next()?;
                    if !opt.starts_with("incremental=") {
                        cmd.arg(s).arg(opt);
                    }
                }
                v if v.starts_with("-Cincremental=") => {}
                _ => {
                    cmd.arg(s);
                }
            }
        }
        if !api || !wrote {
            return None;
        }
        cmd.env_remove(REQUEST).env("CARGO_CRATE_NAME", SUBJECT);
        if request.role == "batch" {
            cmd.args(["--check-cfg", "cfg(branchline_query, values(any()))"]);
            for id in &request.items {
                cmd.arg("--cfg").arg(format!("branchline_query=\"q{id}\""));
            }
        }
        for name in local {
            cmd.arg("--cfg").arg(format!("feature=\"{name}\""));
        }
        Some(cmd)
    }
}

impl Runner {
    pub(super) fn refine(
        &self,
        f: &Family,
        b: &Build<'_>,
        dir: &Path,
        lines: &BTreeMap<usize, usize>,
        requested: &[String],
        local: &[String],
    ) -> Result<Option<Run>> {
        if self.settings.driver.is_some()
            || !self.settings.refine
            || self.settings.query_profile
            || self.settings.incremental
            || !matches!(b.role, "batch" | "reduce")
            || b.source.is_some()
            || b.project.is_some()
            || b.package.is_some()
            || b.save.is_some()
            || b.items.is_empty()
            || b.items.iter().any(|&i| f.queries[i].barrier.is_some())
        {
            return Ok(None);
        }
        let Some(parent) = self.runs.iter().rev().find(|run| {
            run.role == "batch"
                && run.wrapper
                && run.status != Status::Unknown
                && run.revision == f.plan.revisions[b.revision].id
                && run.target == f.plan.targets[b.target]
                && run.requested == requested
                && b.items.iter().all(|id| run.items.contains(id))
                && (b.role == "reduce" || run.items.len() > b.items.len())
        }) else {
            return Ok(None);
        };
        let root = &self.scratch.0;
        let input = root.join(format!("unit{}/compiler.json", parent.id));
        if !input.exists() {
            return Ok(None);
        }
        let invocation: Invocation = serde_json::from_slice(&fs::read(input)?)?;
        let out = dir.join("meta");
        let Some(mut cmd) = invocation.command(&root.join("target"), &out, b, local) else {
            return Ok(None);
        };
        fs::create_dir(&out)?;
        let begin = Instant::now();
        let exit = execute(&mut cmd, dir, self.settings.timeout)?;
        let stderr = fs::read_to_string(dir.join("stderr"))?;
        let mut diagnostics = vec![];
        let mut crash = stderr.contains("internal compiler error");
        for line in stderr.lines() {
            let Ok(m) = serde_json::from_str::<serde_json::Value>(line) else {
                continue;
            };
            crash |= m["level"] == "ice";
            if let Some(error) = diagnostic(&m, lines) {
                diagnostics.push(error);
            }
        }
        let artifact = fs::read_dir(&out)?
            .filter_map(|e| e.ok())
            .any(|e| e.path().extension().is_some_and(|ext| ext == "rmeta"));
        let status = match exit {
            Some(0) if !crash && artifact && diagnostics.is_empty() => Status::Pass,
            Some(1) if !crash && !diagnostics.is_empty() => Status::Fail,
            _ => Status::Unknown,
        };
        Ok(Some(Run {
            id: self.runs.len(),
            role: b.role.into(),
            client: b.client,
            revision: parent.revision.clone(),
            target: parent.target.clone(),
            requested: requested.to_vec(),
            resolved: parent.resolved.clone(),
            local: local.to_vec(),
            items: b.items.clone(),
            status,
            dependency_edge: None,
            feature_closure: None,
            project_features: None,
            feature_request: None,
            diagnostics,
            detail: (status == Status::Unknown)
                .then(|| format!("rustc refinement incomplete (exit {exit:?})")),
            wrapper: false,
            compiler_reads: None,
            query_graph: None,
            project_unit: None,
            lane: None,
            compiler_parent: Some(parent.id),
            elapsed_ms: begin.elapsed().as_millis(),
        }))
    }
}
