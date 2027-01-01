//! A migration changes a downstream source package. The proposed upstream
//! library is kept intact. Require the same diff to pass against both
//! releases for *every* recorded client setting, then reverse it.
mod extract;

use super::{
    downstream,
    release::{self, Goal},
    trees, Request,
};
use crate::{
    compiler::{Build, Runner, Scratch, Settings, Status},
    conditional::isolation_snapshot,
    evidence::Comparison,
    isolate::rollback,
    model::{Family, Project},
    patch::apply,
    Result,
};
use serde_json::{json, Value};
use std::{fs, path::Path};

struct Check<'a> {
    req: &'a Request,
    f: &'a Family,
    checks: &'a Runner,
    index: usize,
    goals: Vec<Goal>,
    runner: Runner,
}

impl Check<'_> {
    fn exercise(&mut self, plan: &extract::Plan) -> Result<String> {
        let scratch = Scratch::new()?;
        let root = scratch.0.join("consumer");
        let patch = scratch.0.join("migration.patch");
        let initial = &self.req.clients[self.index];
        let diff = rollback::delta(&scratch.0, initial, &plan.updated)?;
        fs::write(&patch, &diff)?;
        trees::write(&root, initial)?;
        let mut blocked = false;
        for (phase, role) in [
            "migration-original",
            "migration-patched",
            "migration-reverse",
        ]
        .into_iter()
        .enumerate()
        {
            if phase != 0 {
                apply(&root, &patch, phase == 2)?;
            }
            let expected = if phase == 1 { &plan.updated } else { initial };
            if &isolation_snapshot(&root, self.req.allow_script)? != expected {
                return Err("migration failed to restore the exact client sources".into());
            }
            for goal in &mut self.goals {
                let baseline = &self.checks.runs[goal.reference];
                let rev = self
                    .f
                    .plan
                    .revisions
                    .iter()
                    .position(|r| r.id == baseline.revision)
                    .ok_or("unknown release")?;
                let original = self.f.clients[goal.client]
                    .project
                    .as_ref()
                    .ok_or("missing downstream project")?;
                let client = Project {
                    path: root.clone(),
                    ..original.clone()
                };
                let mut build = Build::new(rev, 0, goal.mask, vec![], role);
                build.client = Some(goal.client);
                build.package = Some(&self.f.paths[rev]);
                build.project = Some(&client);
                let id = goal.execute(self.f, self.checks, &mut self.runner, build)?;
                goal.trials.push(id);
                let run = &self.runner.runs[id];
                if phase == 1 {
                    blocked |= run.status != Status::Pass;
                } else if !release::same(baseline, run) {
                    return Err(format!(
                        "control changed on {} for {}",
                        baseline.revision, self.f.clients[goal.client].id
                    )
                    .into());
                }
                if self.req.allow_script && &isolation_snapshot(&root, true)? != expected {
                    return Err("the build changed the client during migration".into());
                }
            }
            if &isolation_snapshot(&root, self.req.allow_script)? != expected {
                return Err("source bytes changed during the client check".into());
            }
        }
        if blocked {
            return Err(
                "the proposed client edit did not compile on both releases in every setting".into(),
            );
        }
        Ok(diff)
    }
}

fn clients(f: &Family, index: usize) -> impl Iterator<Item = usize> + '_ {
    f.plan
        .consumers
        .iter()
        .enumerate()
        .filter(move |(_, c)| {
            c.project
                .as_ref()
                .is_some_and(|p| p.path == downstream::input(index))
        })
        .map(|(i, _)| i)
}

fn goals(f: &Family, checks: &Runner, index: usize) -> Result<Vec<Goal>> {
    let mut out = vec![];
    for i in clients(f, index) {
        let mask = f
            .bdd
            .minimum(f.clients[i].support)
            .ok_or("empty client request")?;
        for rev in &f.plan.revisions {
            let control = checks
                .runs
                .iter()
                .find(|r| {
                    r.client == Some(i)
                        && r.revision == rev.id
                        && r.local == f.bdd.features(mask)
                        && r.role == "direct"
                        && r.target == f.plan.targets[0]
                        && !r.wrapper
                        && r.compiler_parent.is_none()
                        && r.status != Status::Unknown
                        && r.dependency_edge.is_some()
                })
                .ok_or("missing ordinary Cargo control for the downstream project")?;
            out.push(Goal {
                client: i,
                mask,
                reference: control.id,
                lock: String::from_utf8(checks.lock(control.id)?)?,
                trials: vec![],
            });
        }
    }
    if out.is_empty() {
        return Err("no downstream controls".into());
    }
    Ok(out)
}

pub(super) fn investigate(
    req: &Request,
    out: &Path,
    f: &Family,
    checks: &Runner,
    rows: &[Comparison],
) -> Result<Vec<Value>> {
    let mut records = vec![];
    for index in 0..req.clients.len() {
        if !clients(f, index).any(|i| {
            rows.iter()
                .any(|r| r.client == f.clients[i].id && r.regressed.count != 0)
        }) {
            continue;
        }
        let mut rec =
            json!({"index":index,"client":downstream::input(index),"file":null,"runs":[]});
        let plan = match extract::plan(req, f, checks, rows, index) {
            Ok(v) => v,
            Err(e) => {
                rec["reason"] = json!(e.to_string());
                records.push(rec);
                continue;
            }
        };
        let goals = goals(f, checks, index)?;
        let runner = Runner::new(
            &out.join(format!("migration-{index:03}")),
            Settings {
                isolate: true,
                refine: false,
                max_checks: goals.len() * 3,
                ..Settings::default()
            },
        )?;
        if runner.rustc_version != checks.rustc_version {
            return Err("compiler changed before client migration".into());
        }
        let mut job = Check {
            req,
            f,
            checks,
            index,
            goals,
            runner,
        };
        let result = job.exercise(&plan);
        super::assert_inputs(req, out)?;
        rec["goals"] = json!(job.goals);
        rec["runs"] = json!(job.runner.runs);
        rec["rustc"] = json!(job.runner.rustc_version);
        rec["cargo"] = json!(job.runner.pinned_cargo);
        match result {
            Ok(diff) => {
                let file = format!("migration-{index:03}.patch");
                fs::write(out.join(&file), &diff)?;
                rec["file"] = json!(file);
                rec["diff"] = json!(diff);
                rec["changes"] = json!(plan.edits);
                rec["adapters"] = json!(plan.adapters);
            }
            Err(e) => rec["reason"] = json!(e.to_string()),
        }
        records.push(rec);
    }
    Ok(records)
}
