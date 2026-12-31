//! Recheck a proposed union on the complete candidate. Individual rollbacks
//! can interfere with each other, including on originally passing clients.
use super::{trees, Trees};
use crate::{
    compiler::{Build, CallerFeatures, Run, Runner, Scratch, Settings, Status},
    conditional::isolation_snapshot,
    evidence::Comparison,
    isolate::rollback,
    model::Family,
    patch::apply,
    Result,
};
use serde::Serialize;
use serde_json::{json, Value};
use std::{fs, path::Path};

#[derive(Serialize)]
struct Goal {
    client: usize,
    mask: u64,
    reference: usize,
    lock: String,
    trials: Vec<usize>,
}

fn same(a: &Run, b: &Run) -> bool {
    a.status == b.status
        && a.status != Status::Unknown
        && a.local == b.local
        && a.requested == b.requested
        && a.resolved == b.resolved
        && a.items == b.items
        && a.target == b.target
        && a.client == b.client
        && (a.status != Status::Fail
            || a.diagnostics
                .iter()
                .any(|d| d.query.is_some() && b.diagnostics.contains(d)))
}

fn goals(f: &Family, checks: &Runner, rows: &[Comparison]) -> Result<Vec<Goal>> {
    let mut goals = vec![];
    for (client, c) in f.clients.iter().enumerate() {
        let row = rows
            .iter()
            .find(|r| r.client == c.id)
            .ok_or("missing comparison")?;
        // Every discovery flag is forwarded individually. Each synthetic
        // caller is therefore for one exact configuration. Fail closed if
        // discovery ever produces larger regions.
        if row.support.count != 1 || row.unresolved.count != 0 {
            return Err("expected one resolved setting per generated caller".into());
        }
        if row.still_failing.count == 1 {
            continue;
        }
        let mask = f.bdd.minimum(c.support).ok_or("empty caller support")?;
        let active = f.active(client, mask);
        let reference = checks
            .runs
            .iter()
            .find(|r| {
                r.client == Some(client)
                    && r.items == active
                    && r.local == f.bdd.features(mask)
                    && r.revision == f.plan.revisions[1].id
                    && r.target == f.plan.targets[0]
                    && matches!(r.role.as_str(), "audit" | "direct")
                    && !r.wrapper
                    && r.compiler_parent.is_none()
            })
            .ok_or("no ordinary candidate control for a generated caller")?;
        let expected = if row.regressed.count == 1 {
            Status::Fail
        } else {
            Status::Pass
        };
        if reference.status != expected {
            return Err("the ordinary control does not confirm the candidate".into());
        }
        goals.push(Goal {
            client,
            mask,
            reference: reference.id,
            lock: String::from_utf8(checks.lock(reference.id)?)?,
            trials: vec![],
        });
    }
    if !goals
        .iter()
        .any(|g| checks.runs[g.reference].status == Status::Fail)
    {
        return Err("missing confirmed regression".into());
    }
    Ok(goals)
}

struct Replay<'a> {
    family: &'a Family,
    checks: &'a Runner,
    runner: Runner,
    goals: Vec<Goal>,
}

impl Replay<'_> {
    fn exercise(&mut self, trees: &Trees, edits: &[usize]) -> Result<String> {
        let f = self.family;
        let scratch = Scratch::new()?;
        let root = scratch.0.join("candidate");
        let patch = scratch.0.join("repair.patch");
        let before = &trees.original;
        let fixed = rollback::reverted(trees, edits);
        let diff = rollback::delta(&scratch.0, before, &fixed)?;
        fs::write(&patch, &diff)?;
        trees::write(&root, before)?;
        let mut broken = vec![];
        for (phase, role) in [
            "preflight-original",
            "preflight-patched",
            "preflight-reverse",
        ]
        .into_iter()
        .enumerate()
        {
            if phase != 0 {
                apply(&root, &patch, phase == 2)?;
            }
            let expected = if phase == 1 { &fixed } else { before };
            if &isolation_snapshot(&root, trees.allow_script)? != expected {
                return Err("the patch did not reconstruct the chosen source bytes".into());
            }
            for g in &mut self.goals {
                let original = &self.checks.runs[g.reference];
                let mut req = Build::new(1, 0, g.mask, f.active(g.client, g.mask), role);
                req.client = Some(g.client);
                req.package = Some(&root);
                req.lock_from = g.trials.first().copied();
                self.runner.fixed_caller = Some(CallerFeatures {
                    declared: f.plan.features.clone(),
                    active: f.bdd.features(g.mask),
                });
                let id = self
                    .runner
                    .check(f, req)?
                    .ok_or("combined check budget exhausted")?;
                g.trials.push(id);
                self.runner.discard_private_target(id)?;
                if trees.allow_script && &isolation_snapshot(&root, true)? != expected {
                    return Err("build modified the private candidate".into());
                }
                let r = &self.runner.runs[id];
                if self.runner.lock(id)? != g.lock.as_bytes()
                    || r.resolved != original.resolved
                    || r.local != original.local
                    || r.requested != original.requested
                    || r.items != original.items
                    || r.target != original.target
                {
                    return Err(format!("changed inputs for {}", f.clients[g.client].id).into());
                }
                if phase == 1 {
                    if r.status != Status::Pass {
                        broken.push(f.clients[g.client].id.clone());
                    }
                } else if !same(original, r) {
                    return Err(format!(
                        "candidate replay changed the outcome or diagnostic of {}",
                        f.clients[g.client].id
                    )
                    .into());
                }
            }
            if &isolation_snapshot(&root, trees.allow_script)? != expected {
                return Err("candidate files changed during the combined check".into());
            }
        }
        if !broken.is_empty() {
            return Err(format!(
                "the combined edit did not preserve every checked build. Inspect {}",
                broken.join(", ")
            )
            .into());
        }
        Ok(diff)
    }
}

pub(super) fn test(
    out: &Path,
    f: &Family,
    checks: &Runner,
    rows: &[Comparison],
    trees: &Trees,
    edits: Vec<usize>,
) -> Result<Value> {
    let goals = match goals(f, checks, rows) {
        Ok(items) => items,
        Err(e) => return Ok(json!({"reason":e.to_string(),"file":null})),
    };
    let runner = Runner::new(
        &out.join("controls"),
        Settings {
            max_checks: 3 * goals.len(),
            isolate: true,
            refine: false,
            ..Settings::default()
        },
    )?;
    if runner.rustc_version != checks.rustc_version {
        return Err("compiler changed between checks".into());
    }
    let mut replay = Replay {
        family: f,
        checks,
        goals,
        runner,
    };
    let outcome = replay.exercise(trees, &edits);
    let mut result = json!({"goals":replay.goals,"runs":replay.runner.runs,
        "edits":edits,"excluded":rows.len()-replay.goals.len(),"file":null,
        "cargo":replay.runner.pinned_cargo,"rustc":replay.runner.rustc_version});
    match outcome {
        Ok(diff) => {
            fs::write(out.join("combined.patch"), &diff)?;
            result["file"] = json!("combined.patch");
            result["diff"] = json!(diff);
        }
        Err(e) => result["reason"] = json!(e.to_string()),
    }
    Ok(result)
}
