//! Audited reversions of source choices. Even for --source-only, this
//! final check uses the actual proposed manifest, in a private copy.
use super::{
    joint::Joint, matches, options::Options, outcome, region::complement, trees, Profile, Trees,
};
use crate::{
    compiler::{Build, Runner, Scratch, Status},
    conditional::{self, Files},
    model::Family,
    patch::{apply, git},
    Result,
};
use serde::Serialize;
use std::{collections::BTreeSet, fs, path::Path};

#[derive(Serialize)]
pub(super) struct Patch {
    pub edits: Vec<usize>,
    pub trials: Vec<usize>,
    pub locks: Vec<String>,
    pub file: Option<String>,
    pub diff: Option<String>,
    pub reason: Option<String>,
}

pub(super) fn delta(root: &Path, before: &Files, after: &Files) -> Result<String> {
    let paths: BTreeSet<_> = before
        .keys()
        .chain(after.keys())
        .filter(|k| before.get(*k) != after.get(*k))
        .collect();
    if paths.is_empty() {
        return Err("empty rollback".into());
    }
    for (side, files) in [("a", before), ("b", after)] {
        let mut subset = Files::new();
        for &path in &paths {
            if !conditional::variable(path) {
                return Err("rollback touched a fixed file".into());
            }
            if let Some(data) = files.get(path) {
                if data.contains(&0) || std::str::from_utf8(data).is_err() {
                    return Err("binary rollback cannot be exported as a text patch".into());
                }
                subset.insert(path.clone(), data.clone());
            }
        }
        trees::write(&root.join(side), &subset)?;
    }
    let result = git(root)
        .args([
            "diff",
            "--no-index",
            "--no-color",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            "--no-prefix",
            "--",
            "a",
            "b",
        ])
        .output()?;
    if result.status.code() != Some(1)
        || result.stdout.is_empty()
        || result.stdout.len() > 128 * 1024
    {
        return Err("could not generate a text patch below 128 KiB".into());
    }
    Ok(String::from_utf8(result.stdout)?)
}

pub(super) fn reverted(trees: &Trees, edits: &[usize]) -> Files {
    let original = &trees.original;
    let keep = complement(trees.width(), edits);
    let fixed = trees.materialize(&keep);
    // Retain all candidate package inputs, even when they differed
    // between releases. Replace only the specific reverted paths.
    let mut repaired = original.clone();
    for i in edits {
        let path = &trees.edits[*i].path;
        if let Some(data) = fixed.get(path) {
            repaired.insert(path.clone(), data.clone());
        } else {
            repaired.remove(path);
        }
    }
    repaired
}

struct Replay<'a> {
    runner: &'a mut Runner,
    profiles: &'a [Profile],
    family: &'a Family,
    trees: &'a Trees,
    options: &'a Options,
}

impl Replay<'_> {
    fn build(
        &mut self,
        dir: &Path,
        profile: &Profile,
        phase: &'static str,
        anchor: Option<usize>,
    ) -> Result<usize> {
        let target = self
            .family
            .plan
            .targets
            .iter()
            .position(|t| t == &profile.target)
            .ok_or("missing patch target")?;
        let mut b = Build::new(0, target, 0, vec![0], phase);
        b.client = Some(0);
        b.package = Some(dir);
        b.mask = (0..1u64 << self.family.plan.features.len())
            .find(|m| self.family.dependency_features(*m) == profile.features)
            .ok_or("missing patch flags")?;
        b.lock_from = anchor;
        let id = self
            .runner
            .check(self.family, b)?
            .ok_or("no check budget for the patch")?;
        let run = &mut self.runner.runs[id];
        run.revision = "overlay".into();
        if let Some(w) = &self.options.witness {
            w.restrict(run);
        }
        self.runner.discard_private_target(id)?;
        Ok(id)
    }

    fn verify(&mut self, attempt: &mut Patch) -> Result<String> {
        let original = &self.trees.original;
        let repaired = reverted(self.trees, &attempt.edits);
        let scratch = Scratch::new()?;
        let diff = delta(&scratch.0, original, &repaired)?;
        let file = scratch.0.join("change.patch");
        fs::write(&file, &diff)?;
        let dir = scratch.0.join("api");
        trees::write(&dir, original)?;
        let mut anchors = vec![];
        let mut reproduced = false;
        for phase in ["isolate-original", "isolate-rollback", "isolate-reverse"] {
            if phase != "isolate-original" {
                apply(&dir, &file, phase == "isolate-reverse")?;
            }
            let goal = if phase == "isolate-rollback" {
                &repaired
            } else {
                original
            };
            if &conditional::isolation_snapshot(&dir, self.options.allow_script)? != goal {
                return Err("applied source bytes differ from the intended selection".into());
            }
            for (i, profile) in self.profiles.iter().enumerate() {
                let anchor = anchors.get(i).copied();
                let id = self.build(&dir, profile, phase, anchor)?;
                if self.options.allow_script
                    && &conditional::isolation_snapshot(&dir, true)? != goal
                {
                    return Err("build changed the private library source snapshot".into());
                }
                attempt.trials.push(id);
                let current = &self.runner.runs[id];
                let result = outcome(current);
                if result == Status::Unknown {
                    return Err(format!(
                        "candidate check {id} did not produce a comparable outcome"
                    )
                    .into());
                }
                if let Some(origin) = anchor {
                    if !self.runner.same_lock(id, origin)
                        || current.resolved != self.runner.runs[origin].resolved
                    {
                        return Err("rollback changed the dependency resolution".into());
                    }
                    if phase == "isolate-rollback" && result != Status::Pass {
                        return Err(format!("build {id} still fails after rollback").into());
                    }
                    if phase == "isolate-reverse" && !matches(self.runner, id, origin) {
                        return Err("reversing the diff changed the original result".into());
                    }
                } else {
                    anchors.push(id);
                    attempt
                        .locks
                        .push(String::from_utf8(self.runner.lock(id)?)?);
                    if result == Status::Fail {
                        let endpoint = profile
                            .controls
                            .iter()
                            .find(|a| a.selected.len() == self.trees.width())
                            .ok_or("missing endpoint")?;
                        let predicted = &self.runner.runs[endpoint.run];
                        if profile.candidate != Status::Fail
                            || !predicted.diagnostics.iter().any(|d| {
                                d.query == Some(0)
                                    && current
                                        .diagnostics
                                        .iter()
                                        .any(|m| m.query == Some(0) && d == m)
                            })
                        {
                            return Err(
                                "a different failure appeared under the candidate manifest".into(),
                            );
                        }
                        reproduced = true;
                    }
                }
            }
            if !reproduced {
                return Err("the original candidate did not reproduce a predicted failure".into());
            }
        }
        if &conditional::isolation_snapshot(&dir, self.options.allow_script)? != original {
            return Err("candidate bytes changed during replay".into());
        }
        Ok(diff)
    }
}

pub(super) fn export(
    runner: &mut Runner,
    trees: &Trees,
    family: &Family,
    profiles: &[Profile],
    joint: &Joint,
    options: &Options,
) -> Result<Vec<Patch>> {
    let mut results = vec![];
    if !options.patch {
        return Ok(results);
    }
    let mut replay = Replay {
        runner,
        trees,
        family,
        profiles,
        options,
    };
    for (i, edits) in joint.minimal_rollbacks.iter().take(8).enumerate() {
        if replay.runner.left() < 3 * profiles.len() {
            break;
        }
        let mut attempt = Patch {
            edits: edits.clone(),
            trials: vec![],
            locks: vec![],
            file: None,
            diff: None,
            reason: None,
        };
        match replay.verify(&mut attempt) {
            Ok(diff) => {
                let file = format!("rollback-{}.patch", i + 1);
                fs::write(replay.runner.out.join(&file), &diff)?;
                attempt.diff = Some(diff);
                attempt.file = Some(file);
            }
            Err(e) => attempt.reason = Some(e.to_string()),
        }
        results.push(attempt);
    }
    Ok(results)
}
