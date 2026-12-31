//! Import a minimized, generated downstream call from a prior Branchline
//! comparison. Only read files at fixed names under the explicit witness.
//! The user supplies the crates to execute independently of the report.
use crate::{
    compiler::{Diagnostic, Run, Status},
    Result,
};
use serde::Serialize;
use serde_json::Value;
use std::{fs, path::Path};

#[derive(Serialize)]
pub(super) struct Witness {
    pub package: String,
    pub target: String,
    pub defaults: bool,
    pub features: Vec<String>,
    pub caller: String,
    pub diagnostic: Diagnostic,
}

fn read(root: &Path, name: &str, limit: u64) -> Result<String> {
    let file = root.join(name);
    let meta = file.symlink_metadata()?;
    if !meta.is_file() || meta.len() > limit || file.canonicalize()? != file {
        return Err(format!("invalid witness file {name}").into());
    }
    Ok(fs::read_to_string(file)?)
}

fn string(v: &Value) -> Result<String> {
    Ok(v.as_str().ok_or("incomplete witness record")?.to_owned())
}

impl Witness {
    pub fn load(path: &str) -> Result<Self> {
        let dir = Path::new(path).canonicalize()?;
        let number = dir
            .file_name()
            .and_then(|s| s.to_str())
            .filter(|s| !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit()))
            .ok_or("pass a generated witnesses/0000 directory")?;
        let parent = dir
            .parent()
            .filter(|p| p.ends_with("witnesses"))
            .ok_or("expected a witness in its original report")?;
        let root = parent.parent().ok_or("missing parent report")?;
        let report: Value = serde_json::from_str(&read(root, "report.json", 128 * 1024 * 1024)?)?;
        let case: Value = serde_json::from_str(&read(&dir, "replay.json", 8 * 1024 * 1024)?)?;
        let path = format!("witnesses/{number}");
        let query = case["query"]
            .as_u64()
            .ok_or("use a generated single-probe witness, not a project or source file")?;
        let rows = report["comparisons"]
            .as_array()
            .ok_or("invalid comparison report")?;
        let matches: Vec<_> = rows
            .iter()
            .filter(|row| {
                row["witnesses"]
                    .as_array()
                    .is_some_and(|ws| ws.contains(&case))
            })
            .collect();
        let [row] = matches.as_slice() else {
            return Err("witness absent from or duplicated in report".into());
        };
        let target = string(&row["target"])?;
        let plan = &report["family"]["plan"];
        let diagnostic: Diagnostic = serde_json::from_value(case["diagnostic"].clone())?;
        if report["schema"] != "branchline/1"
            || case["path"] != path
            || diagnostic.query != Some(query as usize)
        {
            return Err("unbound witness".into());
        }
        let mut features = None;
        for (side, status, revision) in [
            ("before", "pass", &plan["revisions"][0]["id"]),
            ("after", "fail", &row["candidate"]),
        ] {
            let i = case[side].as_u64().ok_or("missing witness run")?;
            let run = &report["runs"][i as usize];
            if run["id"] != i
                || run["status"] != status
                || &run["revision"] != revision
                || run["role"] != "replay"
                || run["items"] != serde_json::json!([query])
                || run["target"] != target
                || (side == "after"
                    && !run["diagnostics"]
                        .as_array()
                        .is_some_and(|ds| ds.contains(&case["diagnostic"])))
            {
                return Err("inconsistent witness runs".into());
            }
            let requests: Vec<String> = serde_json::from_value(run["requested"].clone())?;
            if features.as_ref().is_some_and(|v| v != &requests) {
                return Err("upstream feature requests differ across witness".into());
            }
            features = Some(requests);
        }
        let src = read(&dir, "before/src/lib.rs", 1024 * 1024)?;
        if src != read(&dir, "after/src/lib.rs", 1024 * 1024)? {
            return Err("the two witness callers differ".into());
        }
        let caller = src
            .strip_prefix(&format!("pub fn __bl_q{query}() {{\n"))
            .and_then(|s| s.strip_suffix("\n}\n"))
            .ok_or("unexpected witness source format")?
            .to_owned();
        Ok(Self {
            package: string(&plan["package"])?,
            defaults: plan["default_features"]
                .as_bool()
                .ok_or("missing default feature policy")?,
            caller,
            target,
            features: features.ok_or("missing witness features")?,
            diagnostic,
        })
    }

    // A different downstream failure can hide the requested one. It is
    // neither a pass nor support for attributing the original diagnostic.
    pub fn restrict(&self, run: &mut Run) {
        if run.status == Status::Fail
            && !run.diagnostics.iter().any(|d| {
                d.query == Some(0)
                    && d.matches(&self.diagnostic)
                    && d.line
                        == self
                            .diagnostic
                            .line
                            .saturating_add(usize::from(run.role == "batch"))
                    && d.column == self.diagnostic.column
            })
        {
            run.status = Status::Unknown;
            run.detail = Some("Another compiler error obscured the requested witness".into());
        }
    }
}
