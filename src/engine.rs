//! Guarded demand evaluation. No branch may use absence of an error from a
//! failed compilation as proof that a different item succeeded.
use crate::{
    compiler::{Build, Runner, Status},
    guard::{Bdd, Id, NO},
    model::Family,
    Result,
};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Clone, Debug, Serialize)]
pub struct Fact {
    pub guard: Id,
    pub query: Option<usize>,
    pub run: Option<usize>,
    pub status: Status,
    pub kind: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reason: Option<String>,
}

#[derive(Clone, Debug, Serialize)]
pub struct World {
    pub client: usize,
    pub revision: usize,
    pub target: usize,
    pub support: Id,
    pub passed: Id,
    pub failed: Id,
    pub unresolved: Id,
    pub direct: Id,
    pub facts: Vec<Fact>,
}

impl World {
    fn new(client: usize, revision: usize, target: usize, support: Id) -> Self {
        Self {
            client,
            revision,
            target,
            support,
            passed: NO,
            failed: NO,
            unresolved: NO,
            direct: NO,
            facts: vec![],
        }
    }
    fn issue(&mut self, guard: Id, reason: &str) {
        if guard != NO {
            self.facts.push(Fact {
                guard,
                query: None,
                run: None,
                status: Status::Unknown,
                kind: "unresolved",
                reason: Some(reason.into()),
            });
        }
    }
    fn finish(&mut self, bdd: &mut Bdd) {
        let mut unknown = NO;
        let mut covered = NO;
        for fact in &self.facts {
            covered = bdd.or(covered, fact.guard);
            match fact.status {
                Status::Pass => {}
                Status::Fail => self.failed = bdd.or(self.failed, fact.guard),
                Status::Unknown => unknown = bdd.or(unknown, fact.guard),
            }
        }
        // A known isolated failing body suffices even when a sibling was
        // not checked. A pass needs evidence for every demanded body.
        let blocked = bdd.or(unknown, self.failed);
        self.passed = bdd.minus(covered, blocked);
        let known = bdd.or(self.passed, self.failed);
        self.unresolved = bdd.minus(self.support, known);
        debug_assert_eq!(bdd.minus(covered, self.support), NO);
        debug_assert_eq!(bdd.minus(self.support, covered), NO);
    }
}

#[derive(Debug, Serialize)]
pub struct Audit {
    pub client: usize,
    pub revision: usize,
    pub target: usize,
    pub mask: u64,
    pub predicted: Status,
    pub observed: Status,
    pub run: usize,
}

#[derive(Debug, Default, Serialize)]
pub struct Study {
    pub worlds: Vec<World>,
    pub audit: Vec<Audit>,
    pub skipped_audits: u64,
    pub disagreements: usize,
    pub contexts: Vec<Id>,
}

#[derive(Clone)]
struct Proof {
    run: Option<usize>,
    status: Status,
    reason: Option<String>,
}

impl Proof {
    fn new(runner: &Runner, run: Option<usize>) -> Self {
        if let Some(id) = run {
            let r = &runner.runs[id];
            Self {
                run,
                status: r.status,
                reason: r.detail.clone(),
            }
        } else {
            Self {
                run: None,
                status: Status::Unknown,
                reason: Some("check budget exhausted".into()),
            }
        }
    }
    fn fact(&self, guard: Id, query: Option<usize>, kind: &'static str) -> Fact {
        Fact {
            guard,
            query,
            run: self.run,
            status: self.status,
            kind,
            reason: self.reason.clone(),
        }
    }
}

fn fused(
    f: &Family,
    runner: &mut Runner,
    r: usize,
    t: usize,
    mask: u64,
    ids: Vec<usize>,
    empty: bool,
) -> Result<BTreeMap<Option<usize>, Proof>> {
    let mut proofs = BTreeMap::new();
    let mut work: Vec<_> = ids.chunks(128).map(|s| s.to_vec()).collect();
    let mut pass = None;
    while let Some(batch) = work.pop() {
        let run = runner.check(f, Build::new(r, t, mask, batch.clone(), "batch"))?;
        let mut proof = Proof::new(runner, run);
        if proof.status == Status::Fail {
            let diagnostics = &runner.runs[run.unwrap()].diagnostics;
            if batch.len() > 1 {
                let implicated: BTreeSet<_> = diagnostics.iter().filter_map(|e| e.query).collect();
                let (mut errors, mut rest): (Vec<_>, Vec<_>) =
                    batch.into_iter().partition(|id| implicated.contains(id));
                if errors.is_empty() || rest.is_empty() {
                    let all = if errors.is_empty() {
                        &mut rest
                    } else {
                        &mut errors
                    };
                    let right = all.split_off(all.len() / 2);
                    work.push(right);
                    work.push(std::mem::take(all));
                } else {
                    work.push(rest);
                    work.push(errors);
                }
                continue;
            }
            if !diagnostics.iter().any(|d| d.query == Some(batch[0])) {
                proof.status = Status::Unknown;
                proof.reason = Some("no primary diagnostic inside isolated query".into());
            }
        }
        if proof.status == Status::Pass {
            pass = Some(proof.clone());
        }
        for id in batch {
            proofs.insert(Some(id), proof.clone());
        }
    }
    if empty {
        let mut proof = match pass {
            Some(p) => p,
            None => {
                let id = runner.check(f, Build::new(r, t, mask, Vec::new(), "batch"))?;
                Proof::new(runner, id)
            }
        };
        if proof.status == Status::Fail {
            proof.status = Status::Unknown;
            proof.reason = Some("empty carrier failed".into());
        }
        proofs.insert(None, proof);
    }
    Ok(proofs)
}

fn point_check(
    f: &Family,
    runner: &mut Runner,
    w: &World,
    mask: u64,
    role: &'static str,
) -> Result<Option<usize>> {
    let mut b = Build::new(w.revision, w.target, mask, f.active(w.client, mask), role);
    b.source = f.clients[w.client].source.as_deref();
    b.project = f.clients[w.client].project.as_ref();
    runner.check(f, b)
}

fn pointwise(
    f: &mut Family,
    runner: &mut Runner,
    w: &mut World,
    mut remaining: Id,
    limit: &mut usize,
) -> Result<()> {
    while remaining != NO && *limit > 0 && runner.left() > 0 {
        let mask = f.bdd.minimum(remaining).unwrap();
        let point = f.bdd.point(mask);
        let id = point_check(f, runner, w, mask, "direct")?;
        let proof = Proof::new(runner, id);
        w.facts.push(proof.fact(point, None, "direct"));
        w.direct = f.bdd.or(w.direct, point);
        remaining = f.bdd.minus(remaining, point);
        *limit -= 1;
    }
    w.issue(
        remaining,
        if runner.left() == 0 {
            "check budget exhausted"
        } else {
            "direct build limit reached"
        },
    );
    Ok(())
}

pub fn analyze(f: &mut Family, runner: &mut Runner) -> Result<Study> {
    let mut study = Study::default();
    let mut pending = f.support;
    let mut limit = runner.settings.max_direct;
    let mut groups = vec![];
    if !runner.settings.direct {
        while pending != NO && groups.len() < runner.settings.max_contexts {
            let mask = f.bdd.minimum(pending).unwrap();
            let context = f.context(mask);
            pending = f.bdd.minus(pending, context);
            study.contexts.push(context);
            // One demand per (body, client, active subregion). Inactive clients
            // add no query. An empty carrier still needs dependency evidence.
            let mut demands = vec![];
            let mut items = BTreeSet::new();
            let mut empty = false;
            for (ci, c) in f.clients.iter().enumerate() {
                let region = f.bdd.and(context, c.support);
                let eligible = f.bdd.minus(region, c.unsafe_region);
                if eligible == NO {
                    continue;
                }
                let mut silent = eligible;
                for (&id, &guard) in &c.demands {
                    let use_here = f.bdd.and(eligible, guard);
                    if use_here == NO {
                        continue;
                    }
                    items.insert(id);
                    demands.push((ci, Some(id), use_here));
                    silent = f.bdd.minus(silent, guard);
                }
                if silent != NO {
                    empty = true;
                    demands.push((ci, None, silent));
                }
            }
            if !demands.is_empty() {
                groups.push((mask, items.into_iter().collect::<Vec<_>>(), demands, empty));
            }
        }
    }
    for t in 0..f.plan.targets.len() {
        // Distinct immutable paths are different compiler environments. The
        // same revision selected by several proposals is evaluated only once.
        let mut seen = BTreeMap::new();
        for r in 0..f.paths.len() {
            if let Some(&first) = seen.get(&f.paths[r]) {
                let first: usize = first;
                for ci in 0..f.clients.len() {
                    let mut w = study.worlds[first + ci].clone();
                    w.revision = r;
                    study.worlds.push(w);
                }
                continue;
            }
            seen.insert(f.paths[r].clone(), study.worlds.len());
            let mut worlds: Vec<_> = f
                .clients
                .iter()
                .enumerate()
                .map(|(ci, c)| World::new(ci, r, t, c.support))
                .collect();
            for (mask, items, demands, empty) in &groups {
                let proofs = fused(f, runner, r, t, *mask, items.clone(), *empty)?;
                for &(ci, q, g) in demands {
                    let kind = if q.is_some() { "item" } else { "empty" };
                    worlds[ci].facts.push(proofs[&q].fact(g, q, kind));
                }
            }
            for w in &mut worlds {
                let direct = if runner.settings.direct {
                    w.support
                } else {
                    f.clients[w.client].unsafe_region
                };
                let overflow = f.bdd.and(pending, w.support);
                let overflow = f.bdd.minus(overflow, direct);
                w.issue(overflow, "dependency context limit reached");
                pointwise(f, runner, w, direct, &mut limit)?;
                w.finish(&mut f.bdd);
            }
            study.worlds.extend(worlds);
        }
    }
    Ok(study)
}

pub fn audit(f: &mut Family, runner: &mut Runner, study: &mut Study) -> Result<()> {
    if !runner.settings.audit {
        return Ok(());
    }
    let mut limit = runner.settings.max_direct;
    for w in &mut study.worlds {
        let mut pending = f.bdd.minus(w.support, w.direct);
        while pending != NO && limit > 0 && runner.left() > 0 {
            let mask = f.bdd.minimum(pending).unwrap();
            let point = f.bdd.point(mask);
            pending = f.bdd.minus(pending, point);
            let predicted = if f.bdd.holds(w.passed, mask) {
                Status::Pass
            } else if f.bdd.holds(w.failed, mask) {
                Status::Fail
            } else {
                Status::Unknown
            };
            let Some(run) = point_check(f, runner, w, mask, "audit")? else {
                break;
            };
            let observed = runner.runs[run].status;
            study.audit.push(Audit {
                client: w.client,
                revision: w.revision,
                target: w.target,
                mask,
                predicted,
                observed,
                run,
            });
            if predicted != Status::Unknown && observed != predicted {
                // Quarantine the whole projection, not just this witness. An
                // invalid independence assumption might affect sibling worlds.
                let context = f.context(mask);
                if observed != Status::Unknown {
                    study.disagreements += 1;
                }
                let zone = f.bdd.and(context, w.support);
                w.passed = f.bdd.minus(w.passed, zone);
                w.failed = f.bdd.minus(w.failed, zone);
                w.unresolved = f.bdd.or(w.unresolved, zone);
                w.issue(
                    zone,
                    if observed == Status::Unknown {
                        "audit incomplete"
                    } else {
                        "audit disagreed"
                    },
                );
            }
            limit -= 1;
        }
        study.skipped_audits += f.bdd.count(pending);
    }
    Ok(())
}
