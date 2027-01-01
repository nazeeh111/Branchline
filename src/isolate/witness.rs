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
    pub caller_features: crate::compiler::CallerFeatures,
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
        // Whole-consumer replays have a null query when the caller includes
        // local definitions. Admit only a single generated function bound
        // to its exact recorded body and to both ordinary replay runs.
        let whole = case.get("query").is_some_and(Value::is_null);
        let query = if whole {
            case["diagnostic"]["query"]
                .as_u64()
                .ok_or("expected a diagnostic on one generated function")?
        } else {
            case["query"]
                .as_u64()
                .ok_or("expected a generated single-probe witness")?
        };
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
        let declared: Vec<String> = serde_json::from_value(plan["features"].clone())?;
        let active: Vec<String> = serde_json::from_value(case["features"].clone())?;
        let mask = case["mask"].as_u64().ok_or("missing witness mask")?;
        if declared.len() > 48
            || mask >> declared.len() != 0
            || declared.iter().any(|n| {
                !crate::model::valid_name(n) || matches!(n.as_str(), "default" | "true" | "false")
            })
            || declared
                .iter()
                .collect::<std::collections::BTreeSet<_>>()
                .len()
                != declared.len()
            || declared
                .iter()
                .enumerate()
                .filter(|(i, _)| mask & (1 << i) != 0)
                .map(|(_, s)| s)
                .ne(&active)
        {
            return Err("inconsistent witness feature selection".into());
        }
        // Recompute the guards from the saved plan without opening paths
        // supplied by a report. The oldest format omitted run owners. Its
        // single generated consumer can be identified without guessing.
        let family = crate::model::Family::from_record(serde_json::from_value(plan.clone())?)?;
        let clients = report["family"]["clients"]
            .as_array()
            .ok_or("missing consumer bindings")?;
        let client = family
            .clients
            .iter()
            .position(|c| row["client"] == c.id)
            .ok_or("unknown witness client")?;
        let owner = &family.plan.consumers[client];
        let recorded = clients.get(client).ok_or("missing witness consumer")?;
        if clients.len() != family.clients.len()
            || recorded["id"] != owner.id
            || owner.project.is_some()
            || owner.source.is_some()
            || recorded["source"] != false
            || recorded["project"] != false
            || !family.plan.targets.contains(&target)
            || !family
                .plan
                .revisions
                .iter()
                .skip(1)
                .any(|rev| row["candidate"] == rev.id)
            || !family.active(client, mask).contains(&(query as usize))
            || (whole && family.active(client, mask) != [query as usize])
            || family
                .queries
                .get(query as usize)
                .is_none_or(|q| report["family"]["queries"][query as usize]["body"] != q.body)
        {
            return Err("expected an active generated function from the declared consumer".into());
        }
        let legacy = match report.get("evidence_version") {
            None => true,
            Some(v) if v == 1 => true,
            Some(v) if v == 2 => false,
            _ => return Err("unknown witness evidence version".into()),
        } && report.get("inputs").is_none()
            && clients.len() == 1
            && report["runs"]
                .as_array()
                .is_some_and(|runs| runs.iter().all(|run| run.get("client").is_none()));
        let local = serde_json::json!(&active);
        let features = family.dependency_features(mask);
        for (side, status, revision) in [
            ("before", "pass", &plan["revisions"][0]["id"]),
            ("after", "fail", &row["candidate"]),
        ] {
            let i = case[side].as_u64().ok_or("missing witness run")?;
            let run = &report["runs"][i as usize];
            if (!legacy && run["client"] != client)
                || run["wrapper"] != false
                || !run["compiler_parent"].is_null()
                || !run["dependency_edge"].is_null()
                || run["id"] != i
                || run["status"] != status
                || &run["revision"] != revision
                || run["role"] != "replay"
                || run["items"] != serde_json::json!([query])
                || run["target"] != target
                || run["local"] != local
                || (side == "after"
                    && !run["diagnostics"]
                        .as_array()
                        .is_some_and(|ds| ds.contains(&case["diagnostic"])))
            {
                return Err("inconsistent witness runs".into());
            }
            let requests: Vec<String> = serde_json::from_value(run["requested"].clone())?;
            if features != requests {
                return Err("upstream feature requests differ from the caller's plan".into());
            }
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
        let original = &report["family"]["queries"][query as usize];
        if original["id"] != query {
            return Err("unbound generated function".into());
        }
        let mut expected = string(&original["body"])?;
        let removals = case["removals"]
            .as_array()
            .map(Vec::as_slice)
            .unwrap_or_default();
        if case["reductions"].as_u64() != Some(removals.len() as u64)
            || whole && !removals.is_empty()
        {
            return Err("witness reductions lack a complete source history".into());
        }
        for change in removals {
            let range: std::ops::Range<usize> = serde_json::from_value(change["range"].clone())?;
            expected = crate::evidence::deletions(&expected)?
                .into_iter()
                .find_map(|(span, text)| (span == range).then_some(text))
                .ok_or("recorded witness deletion is not a statement")?;
            for (side, status) in [("before", "pass"), ("after", "fail")] {
                let id = change[side].as_u64().ok_or("missing reduction check")?;
                let trial = &report["runs"][id as usize];
                let final_run = &report["runs"]
                    [case[side].as_u64().ok_or("missing witness endpoint")? as usize];
                if trial["id"] != id
                    || trial["role"] != "reduce"
                    || trial["status"] != status
                    || [
                        "revision",
                        "items",
                        "client",
                        "local",
                        "requested",
                        "target",
                    ]
                    .iter()
                    .any(|k| trial[*k] != final_run[*k])
                {
                    return Err("inconsistent witness reduction checks".into());
                }
            }
        }
        if expected != caller {
            return Err("the witness caller differs from the recorded query and reductions".into());
        }
        Ok(Self {
            package: string(&plan["package"])?,
            defaults: plan["default_features"]
                .as_bool()
                .ok_or("missing default feature policy")?,
            caller,
            caller_features: crate::compiler::CallerFeatures { declared, active },
            target,
            features,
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
                    && d.file == self.diagnostic.file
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
