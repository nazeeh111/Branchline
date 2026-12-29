//! Check explicit feature interventions after a confirmed whole-update failure.
//! Every published recommendation is reconstructed in fresh Cargo targets.
use super::{
    build::{Builder, Outcome},
    ensure,
    hints::{candidates, Candidate, Hint},
    lock::{Lock, Package},
    Result, Trial,
};
use crate::{
    compiler::{Scratch, Status},
    feature_repair::Request,
};
use serde::Serialize;
use std::{collections::BTreeMap, path::Path};

#[derive(Serialize)]
pub struct Attempt {
    request: Request,
    #[serde(flatten)]
    outcome: Outcome,
}

#[derive(Serialize)]
pub struct Control {
    pub project: String,
    pub enabled: Vec<String>,
    pub client_features: Vec<String>,
    #[serde(flatten)]
    pub outcome: Outcome,
}

#[derive(Serialize)]
pub struct Repair {
    pub request: Request,
    pub checksum: String,
    pub hints: Vec<Hint>,
    pub original: Vec<String>,
    pub updated: Control,
    pub baseline: Option<Control>,
    pub omissions: Vec<Control>,
    pub withdrawal: Outcome,
}

#[derive(Serialize, Default)]
pub struct Investigation {
    pub attempts: Vec<Attempt>,
    pub repair: Option<Repair>,
    pub limited: bool,
    pub note: Option<String>,
}

struct Measured {
    lock: Lock,
    manifest: String,
    result: Outcome,
    enabled: Vec<String>,
    flags: Vec<String>,
}

impl Measured {
    fn export(&self, out: &Path, project: &str) -> Result<Control> {
        let dest = out.join(project);
        std::fs::create_dir(&dest)?;
        std::fs::create_dir(dest.join("src"))?;
        std::fs::write(dest.join("src/lib.rs"), b"")?;
        std::fs::write(dest.join("Cargo.lock"), &self.lock.text)?;
        std::fs::write(dest.join("Cargo.toml"), &self.manifest)?;
        Ok(Control {
            project: format!("repair/{project}"),
            enabled: self.enabled.clone(),
            client_features: self.flags.clone(),
            outcome: self.result.clone(),
        })
    }
}

struct Study<'a> {
    builder: &'a Builder<'a>,
    before: &'a Trial,
    after: &'a Trial,
    first: Lock,
    last: Lock,
    target: Scratch,
    tried: BTreeMap<Request, Status>,
    result: Investigation,
}

fn request(package: &Package, features: &[String]) -> Request {
    let mut flags = features.to_owned();
    flags.sort();
    Request {
        package: package.name.clone(),
        version: package.version.clone(),
        features: flags,
    }
}

fn without(features: &[String], remove: usize) -> Vec<String> {
    let mut smaller = features.to_vec();
    smaller.remove(remove);
    smaller
}

impl Study<'_> {
    fn check(
        &self,
        package: &Package,
        features: &[String],
        baseline: bool,
        target: &Path,
        seed: Option<&Lock>,
    ) -> Result<Measured> {
        let mut probe = Builder::new(self.builder.options, self.builder.client.clone())?;
        if !features.is_empty() {
            probe.extra = Some(package.clone());
            probe.manifest = request(package, features).augment(&probe.manifest)?;
        }
        let (trial, reference) = if baseline {
            (self.before, &self.first)
        } else {
            (self.after, &self.last)
        };
        let inventory = reference.packages.keys().cloned().collect();
        let (result, lock, observed) = probe.check(
            "intervention",
            &seed.unwrap_or(reference).text,
            &inventory,
            target,
            seed.is_some() || features.is_empty(),
        )?;
        ensure(
            observed.flags == trial.client_features,
            "client feature change during intervention",
        )?;
        let unit = observed
            .units
            .get(package)
            .ok_or("missing normal compiler artifact for the requested package")?;
        ensure(
            features.iter().all(|f| unit.enabled.contains(f)),
            "restore flags not compiled",
        )?;
        if features.is_empty() {
            ensure(
                result == trial.result
                    && observed.units == trial.units
                    && reference.text == lock.text,
                "withdrawing the request did not recover the original observations",
            )?;
        }
        Ok(Measured {
            result,
            lock,
            manifest: probe.manifest,
            enabled: unit.enabled.clone(),
            flags: observed.flags,
        })
    }

    fn visit(&mut self, package: &Package, flags: &[String]) -> Option<Status> {
        let key = request(package, flags);
        if let Some(&status) = self.tried.get(&key) {
            return Some(status);
        }
        if self.tried.len() >= self.builder.options.repair_budget {
            self.result.limited = true;
            return None;
        }
        let outcome = match self.check(
            package,
            &key.features,
            false,
            &self.target.0.join("target"),
            None,
        ) {
            Ok(row) => row.result,
            Err(e) => Outcome::unknown(e),
        };
        let status = outcome.status;
        self.tried.insert(key.clone(), status);
        self.result.attempts.push(Attempt {
            request: key,
            outcome,
        });
        Some(status)
    }

    fn minimize(&mut self, p: &Package, mut flags: Vec<String>) -> Option<Vec<String>> {
        flags.sort();
        while flags.len() > 1 {
            let mut smaller = None;
            let mut complete = true;
            for i in (0..flags.len()).rev() {
                let other = without(&flags, i);
                match self.visit(p, &other) {
                    Some(Status::Pass) => {
                        smaller = Some(other);
                        break;
                    }
                    Some(Status::Fail) => {}
                    _ => complete = false,
                }
            }
            if let Some(v) = smaller {
                flags = v;
            } else if complete {
                break;
            } else {
                return None;
            }
        }
        Some(flags)
    }

    // Resolve against the exact failed inventory again, then compile with
    // --locked in an empty target. Shared discovery artifacts cannot decide.
    fn fresh(
        &self,
        p: &Package,
        features: &[String],
        baseline: bool,
        want: Status,
    ) -> Result<Measured> {
        let selected = self.check(p, features, baseline, &self.target.0.join("target"), None)?;
        ensure(
            selected.result.status == want,
            "repeated request produced a different verdict",
        )?;
        let clean = Scratch::new()?;
        let confirmed = self.check(
            p,
            features,
            baseline,
            &clean.0.join("target"),
            Some(&selected.lock),
        )?;
        ensure(
            selected.result == confirmed.result
                && selected.enabled == confirmed.enabled
                && selected.lock.text == confirmed.lock.text,
            "independent feature replay disagreed",
        )?;
        Ok(confirmed)
    }

    fn prove(&self, candidate: &Candidate, flags: &[String]) -> Result<Repair> {
        let p = &candidate.package;
        let updated = self.fresh(p, flags, false, Status::Pass)?;
        let mut omissions = vec![];
        if flags.len() > 1 {
            for i in 0..flags.len() {
                omissions.push(self.fresh(p, &without(flags, i), false, Status::Fail)?);
            }
        }
        // A changed release may require a feature unavailable on the old API.
        // Only claim baseline support when we tested the very same coordinate.
        let baseline = if self.before.units.contains_key(p) {
            Some(self.fresh(p, flags, true, Status::Pass)?)
        } else {
            None
        };
        let clean = Scratch::new()?;
        let withdrawal = self
            .check(p, &[], false, &clean.0.join("target"), None)?
            .result;
        let dest = self.builder.options.out.join("repair");
        std::fs::create_dir(&dest)?;
        let updated = updated.export(&dest, "updated")?;
        let baseline = baseline.map(|m| m.export(&dest, "baseline")).transpose()?;
        let omissions = omissions
            .iter()
            .enumerate()
            .map(|(i, m)| m.export(&dest, &format!("without-{i}")))
            .collect::<Result<_>>()?;
        let hints = candidate
            .hints
            .iter()
            .filter(|h| flags.contains(&h.feature))
            .cloned()
            .collect();
        Ok(Repair {
            request: request(p, flags),
            checksum: p.checksum.clone(),
            hints,
            original: self.after.units[p].enabled.clone(),
            updated,
            baseline,
            omissions,
            withdrawal,
        })
    }

    fn search(mut self) -> Investigation {
        for c in candidates(self.before, self.after) {
            let mut choices = c.flags.iter().map(|f| vec![f.clone()]).collect::<Vec<_>>();
            if c.flags.len() > 1 {
                choices.push(c.flags.clone());
            }
            // If the entire set fails, enabled flags can still interfere.
            // Explore pairs while the independent feature budget remains.
            if c.flags.len() > 2 {
                for i in 1..c.flags.len() {
                    for j in 0..i {
                        choices.push(vec![c.flags[j].clone(), c.flags[i].clone()]);
                    }
                }
            }
            for flags in choices {
                match self.visit(&c.package, &flags) {
                    Some(Status::Pass) => {
                        if let Some(small) = self.minimize(&c.package, flags) {
                            match self.prove(&c, &small) {
                                Ok(proof) => self.result.repair = Some(proof),
                                Err(e) => self.result.note = Some(e.to_string()),
                            }
                            return self.result;
                        }
                    }
                    None => return self.result,
                    _ => {}
                }
            }
        }
        self.result
    }
}

pub fn investigate(
    builder: &Builder<'_>,
    rows: &[Trial],
    full: u64,
) -> Result<Option<Investigation>> {
    if builder.options.repair_budget == 0 {
        return Ok(None);
    }
    let (Some(before), Some(after)) = (
        rows.iter().find(|t| t.mask == 0),
        rows.iter().find(|t| t.mask == full),
    ) else {
        return Ok(None);
    };
    if before.result.status != Status::Pass
        || after.result.status != Status::Fail
        || !before.paired
        || !after.paired
    {
        return Ok(None);
    }
    let saved = |row: &Trial| {
        Lock::read(
            &builder
                .options
                .out
                .join(row.project.as_ref().expect("confirmed endpoint"))
                .join("Cargo.lock"),
        )
    };
    let study = Study {
        builder,
        before,
        after,
        first: saved(before)?,
        last: saved(after)?,
        target: Scratch::new()?,
        tried: BTreeMap::new(),
        result: Investigation::default(),
    };
    Ok(Some(study.search()))
}
