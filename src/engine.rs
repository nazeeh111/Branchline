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
    /// Do not discard the original facts when a later audit invalidates them.
    pub quarantined: Id,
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
            quarantined: NO,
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

    fn quarantine(&mut self, bdd: &mut Bdd, context: Id, reason: &str) {
        let affected = bdd.and(context, self.support);
        let projected = bdd.minus(affected, self.direct);
        let zone = bdd.minus(projected, self.quarantined);
        self.quarantined = bdd.or(self.quarantined, zone);
        self.passed = bdd.minus(self.passed, zone);
        self.failed = bdd.minus(self.failed, zone);
        self.unresolved = bdd.or(self.unresolved, zone);
        self.issue(zone, reason);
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
    #[serde(skip_serializing_if = "Option::is_none")]
    pub revisions: Option<crate::conditional::Revisions>,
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
    (r, t, mask): (usize, usize, u64),
    mount: Option<&std::path::Path>,
    ids: Vec<usize>,
    demands: &[(usize, Option<usize>, Id)],
) -> Result<BTreeMap<Option<usize>, Proof>> {
    let empty = demands.iter().any(|(_, query, _)| query.is_none());
    let mut proofs = BTreeMap::new();
    let mut work: Vec<_> = ids.chunks(128).map(|s| s.to_vec()).collect();
    let mut pass = None;
    while let Some(batch) = work.pop() {
        let check =
            |runner: &mut Runner, package: Option<&std::path::Path>| -> Result<Option<usize>> {
                let mut build = Build::new(r, t, mask, batch.clone(), "batch");
                build.package = package;
                if runner.settings.driver.is_some() {
                    for &(client, item, guard) in demands {
                        if let Some(query) = item.filter(|q| batch.contains(q)) {
                            build.demands.push(crate::compiler::native::Demand {
                                query,
                                client,
                                guard,
                            });
                        }
                    }
                }
                runner.check(f, build)
            };
        let mut run = check(runner, mount)?;
        if let Some(id) = run.filter(|_| mount.is_some()) {
            if runner.runs[id].status != Status::Pass
                || runner
                    .input_log(id)
                    .and_then(|s| crate::conditional::receipt(&s))
                    .is_none()
            {
                // Never derive a failure from a mirror or trust an opaque
                // trace. Retry on the actual path and isolate normally.
                run = check(runner, None)?;
            }
        }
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
    b.client = Some(w.client);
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
    previous: &mut Option<u64>,
) -> Result<()> {
    let nearby = runner.settings.locality && f.clients[w.client].project.is_some();
    while remaining != NO && *limit > 0 && runner.left() > 0 {
        // Choose the nearest pending mask symbolically, without expanding
        // the powerset. The proof of coverage below is unchanged. Ordering
        // is never a reason to reuse a query or assume a result.
        let mask = match previous.filter(|_| nearby) {
            Some(last) => f.bdd.closest(remaining, last),
            None => f.bdd.minimum(remaining),
        }
        .expect("satisfiable pending region");
        if nearby {
            *previous = Some(mask);
        }
        let point = f.bdd.point(mask);
        let id = point_check(f, runner, w, mask, "direct")?;
        let proof = Proof::new(runner, id);
        let mut region = point;
        if runner.settings.share_features && proof.status != Status::Unknown {
            if let Some(closure) = id.and_then(|i| runner.runs[i].feature_closure.as_ref()) {
                if let Some(class) = closure.class(&mut f.bdd, &f.plan.features, mask) {
                    region = f.bdd.and(remaining, class);
                    debug_assert!(f.bdd.holds(region, mask));
                }
            }
        }
        if runner.settings.share_features
            && proof.status != Status::Unknown
            && f.clients[w.client].source.is_some()
        {
            let context = f.context(mask);
            let c = &f.clients[w.client];
            if let (Some(profile), Some(path)) = (&c.source_partition, &c.source) {
                if let Some(class) = profile.class(path, &mut f.bdd, context, mask) {
                    region = f.bdd.and(remaining, class);
                }
            }
        }
        let traced = runner.settings.trace_projects && f.clients[w.client].project.is_some();
        let kind = if traced {
            "project"
        } else if region == point {
            "direct"
        } else if f.clients[w.client].source.is_some() {
            "source"
        } else {
            "features"
        };
        w.facts.push(proof.fact(region, None, kind));
        // Include every instrumented library unit in the ordinary audit.
        if !traced {
            w.direct = f.bdd.or(w.direct, point);
        }
        remaining = f.bdd.minus(remaining, region);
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
    // A direct-only assignment never contributes a compiler batch. In
    // particular, do not enumerate all forwarded feature vectors of a project.
    let mut pending = NO;
    for c in &f.clients {
        let eligible = f.bdd.minus(c.support, c.unsafe_region);
        pending = f.bdd.or(pending, eligible);
    }
    let mut limit = runner.settings.max_direct;
    let mut groups = vec![];
    if !runner.settings.direct {
        while pending != NO && study.contexts.len() < runner.settings.max_contexts {
            let mask = f.bdd.minimum(pending).unwrap();
            let context = f.context(mask);
            pending = f.bdd.minus(pending, context);
            study.contexts.push(context);
            // One demand per (body, client, active subregion). Inactive clients
            // add no query. An empty carrier still needs dependency evidence.
            let mut demands = vec![];
            let mut items = BTreeSet::new();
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
                    demands.push((ci, None, silent));
                }
            }
            if !demands.is_empty() {
                groups.push((mask, items.into_iter().collect::<Vec<_>>(), demands));
            }
        }
    }
    let mut versions = if runner.settings.share_revisions && !groups.is_empty() {
        Some(crate::conditional::Table::new(f, runner)?)
    } else {
        None
    };
    for t in 0..f.plan.targets.len() {
        // Distinct immutable paths are different compiler environments. The
        // same revision selected by several proposals is evaluated only once.
        let mut seen = BTreeMap::new();
        let mut last_request = vec![None; f.clients.len()];
        for r in 0..f.paths.len() {
            let declared = f.plan.revisions[r].path.as_os_str();
            if let Some(&first) = seen.get(declared) {
                let first: usize = first;
                for ci in 0..f.clients.len() {
                    let mut w = study.worlds[first + ci].clone();
                    w.revision = r;
                    study.worlds.push(w);
                }
                continue;
            }
            if !runner.settings.direct {
                seen.insert(declared.to_owned(), study.worlds.len());
            }
            let mut worlds: Vec<_> = f
                .clients
                .iter()
                .enumerate()
                .map(|(ci, c)| World::new(ci, r, t, c.support))
                .collect();
            for (mask, items, demands) in &groups {
                let mut proofs = BTreeMap::new();
                let mut pending = vec![];
                let mut replaced = BTreeSet::new();
                for (_, q, _) in demands {
                    if !replaced.insert(*q) {
                        continue;
                    }
                    if let Some(id) = versions.as_mut().and_then(|v| v.lookup(r, t, *mask, *q)) {
                        proofs.insert(*q, Proof::new(runner, Some(id)));
                    }
                }
                let mut observed = BTreeMap::<usize, Vec<Option<usize>>>::new();
                for item in demands {
                    if !proofs.contains_key(&item.1) {
                        pending.push(*item);
                    }
                }
                if !pending.is_empty() {
                    let ids = items
                        .iter()
                        .filter(|i| !proofs.contains_key(&Some(**i)))
                        .copied()
                        .collect();
                    let mount = match versions.as_mut() {
                        Some(v) => v.install(r)?,
                        None => None,
                    };
                    let fresh = fused(f, runner, (r, t, *mask), mount.as_deref(), ids, &pending)?;
                    for (q, p) in fresh {
                        if let Some(id) = p
                            .run
                            .filter(|_| mount.is_some() && p.status == Status::Pass)
                        {
                            observed.entry(id).or_default().push(q);
                        }
                        proofs.insert(q, p);
                    }
                }
                if let Some(v) = versions.as_mut() {
                    for (id, qs) in observed {
                        v.publish(f, runner, id, *mask, qs);
                    }
                }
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
                let previous = &mut last_request[w.client];
                pointwise(f, runner, w, direct, &mut limit, previous)?;
                w.finish(&mut f.bdd);
            }
            study.worlds.extend(worlds);
        }
    }
    if let Some(versions) = versions {
        study.revisions = Some(versions.finish(f)?);
    }
    Ok(study)
}

pub fn audit(f: &mut Family, runner: &mut Runner, study: &mut Study) -> Result<()> {
    if !runner.settings.audit {
        return Ok(());
    }
    let mut limit = runner.settings.max_direct;
    let mut skipped = Vec::new();
    for (idx, w) in study.worlds.iter().enumerate() {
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
            limit -= 1;
        }
        study.skipped_audits += f.bdd.count(pending);
        if pending != NO {
            skipped.push((idx, pending));
        }
    }
    reconcile(f, study);
    for (idx, region) in skipped {
        study.worlds[idx].quarantine(&mut f.bdd, region, "audit skipped");
    }
    Ok(())
}

// Collect every prediction against the original model before invalidating a
// shared compiler context. A mismatch can affect other clients of that batch.
fn reconcile(f: &mut Family, study: &mut Study) {
    let mut bad = BTreeMap::new();
    for a in &study.audit {
        if a.predicted == Status::Unknown || a.predicted == a.observed {
            continue;
        }
        let disagreement = a.observed != Status::Unknown;
        study.disagreements += usize::from(disagreement);
        let context = f.context(a.mask);
        let key = (a.revision, a.target, context);
        *bad.entry(key).or_insert(false) |= disagreement;
    }
    for ((revision, target, context), disagreed) in bad {
        let reason = if disagreed {
            "audit disagreed"
        } else {
            "audit incomplete"
        };
        for w in &mut study.worlds {
            if w.target == target
                && (study.revisions.is_some() || f.paths[w.revision] == f.paths[revision])
            {
                w.quarantine(&mut f.bdd, context, reason);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn audit_is_order_independent_and_quarantines_all_batch_consumers() {
        let mut f = Family::load(std::path::Path::new("examples/pulse/plan.json")).unwrap();
        let mut study = Study::default();
        for (idx, c) in f.clients.iter().enumerate() {
            let mut w = World::new(idx, 0, 0, c.support);
            w.passed = c.support;
            study.worlds.push(w);
        }
        let context = f.context(0);
        let direct = f.bdd.point(8);
        study.worlds[1].direct = direct;
        for (mask, observed) in [(0, Status::Unknown), (2, Status::Fail), (8, Status::Fail)] {
            study.audit.push(Audit {
                client: 0,
                revision: 0,
                target: 0,
                mask,
                predicted: Status::Pass,
                observed,
                run: 0,
            });
        }
        reconcile(&mut f, &mut study);
        assert_eq!(study.disagreements, 2);
        assert_eq!(study.worlds[0].unresolved, context);
        let affected = f.bdd.and(context, f.clients[1].support);
        let zone = f.bdd.minus(affected, direct);
        assert_eq!(study.worlds[1].quarantined, zone);
        assert!(f.bdd.holds(study.worlds[1].passed, 8));
        assert!(f.bdd.holds(study.worlds[0].passed, 1));
        assert_eq!(study.worlds[0].facts.len(), 1);
    }
}
