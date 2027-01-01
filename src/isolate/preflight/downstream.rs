//! Whole-client preflight. Every row uses an active normal dependency in the
//! Cargo tree. A regression can contain several independent compiler errors.
use super::{minterm, release, trees, Request, Trees};
use crate::{
    compiler::{Run, Runner, Scratch, Settings, Status},
    conditional::{isolation_package, isolation_snapshot, Files},
    evidence::Comparison,
    isolate::{guide, rollback},
    model::{Consumer, Family, Plan, Project},
    Result,
};
use serde::Serialize;
use serde_json::{json, Value};
use std::{
    collections::{BTreeSet, VecDeque},
    fs,
    path::{Path, PathBuf},
};

pub(super) fn input(i: usize) -> PathBuf {
    PathBuf::from(format!("inputs/client-{i:03}"))
}

pub(super) fn prepare(
    req: &Request,
    out: &Path,
    record: &mut Value,
    support: &Family,
) -> Result<Family> {
    let mut plan = Plan::read(&out.join("seed.json"))?;
    let mut inventory = vec![];
    let mut declared = BTreeSet::new();
    let mask_limit = 1u64 << req.vary.len();
    let fixed = (1u64 << plan.features.len()) - mask_limit;
    for (i, files) in req.clients.iter().enumerate() {
        let path = input(i);
        let dir = out.join(&path);
        trees::write(&dir, files)?;
        let client=isolation_package(&dir,req.settings.timeout,req.allow_script)?
            .ok_or_else(||format!("downstream argument {} needs a standalone package-root library with registry dependencies",i+1))?;
        if client.name == plan.package {
            return Err("a downstream package must differ from the release package".into());
        }
        if let Some(missing) = req.fixed.iter().find(|k| !client.features.contains(*k)) {
            return Err(format!(
                "client {} does not declare required feature {missing}",
                client.name
            )
            .into());
        }
        let initial = plan.consumers.len();
        for bits in 0..mask_limit {
            let mask = bits | fixed;
            if !support.bdd.holds(support.support, mask)
                || req
                    .vary
                    .iter()
                    .enumerate()
                    .any(|(j, name)| bits & (1 << j) != 0 && !client.features.contains(name))
            {
                continue;
            }
            if plan.consumers.len() >= 256 {
                return Err("more than 256 downstream settings. Narrow --vary or --support".into());
            }
            plan.consumers.push(Consumer {
                id: format!(
                    "p{i:03}-{}-m{bits:03}",
                    client.name.chars().take(100).collect::<String>()
                ),
                support: minterm(&plan.features, mask),
                source: None,
                probes: vec![],
                project: Some(Project {
                    path: path.clone(),
                    package: client.name.clone(),
                    default_features: req.defaults,
                }),
            });
        }
        let rows = plan.consumers.len() - initial;
        if rows == 0 {
            return Err(format!("no supported request for {}", client.name).into());
        }
        inventory.push(
            json!({"path":path,"package":client.name,"declared":client.features,"requests":rows}),
        );
        declared.extend(client.features);
    }
    if let Some(missing) = req.vary.iter().find(|n| !declared.contains(*n)) {
        return Err(format!("no client declares varying feature {missing}").into());
    }
    let discovery = json!({"schema":"branchline-discovery/1","requested":false,"partial":false,
        "probes":0,"contexts":[],"projects":inventory,"unvisited_assignments":0});
    let dir = out.join("discovery");
    fs::create_dir(&dir)?;
    fs::write(
        dir.join("discovery.json"),
        serde_json::to_vec_pretty(&discovery)?,
    )?;
    record["method"] = json!("projects");
    record["discovery"] = discovery;
    let path = out.join("plan.json");
    fs::write(&path, serde_json::to_vec_pretty(&plan)?)?;
    Family::load(&path)
}

// Take source hints only from the private snapshot, never from a path
// supplied by a build. Hints order tests. They do not decide a build outcome.
fn suggestions(trees: &Trees, run: &Run, files: &Files) -> Vec<Vec<usize>> {
    let mut ranks = vec![];
    for d in &run.diagnostics {
        let mut text = format!("{} {} {}", d.message, d.label, d.trait_candidates.join(" "));
        for (path, bytes) in files {
            if d.source_path.as_ref().map_or_else(
                || {
                    Path::new(path)
                        .file_name()
                        .is_some_and(|s| s == d.file.as_str())
                },
                |p| p == path,
            ) {
                if let Some(line) = std::str::from_utf8(bytes)
                    .ok()
                    .and_then(|s| s.lines().nth(d.line.saturating_sub(1)))
                {
                    text.push('\n');
                    text.extend(line.chars().take(4096));
                }
            }
            if text.len() > 8192 {
                break;
            }
        }
        let hints = guide::priorities(trees, &text);
        if !hints.is_empty() {
            ranks.push(hints);
        }
    }
    if let Some(reason) = run.detail.as_deref().filter(|_| ranks.is_empty()) {
        let hints = guide::priorities(trees, reason);
        if !hints.is_empty() {
            ranks.push(hints);
        }
    }
    ranks
}

fn extend(base: &[usize], extra: impl IntoIterator<Item = usize>) -> Vec<usize> {
    let mut union = base.to_vec();
    union.extend(extra);
    union.sort_unstable();
    union.dedup();
    union
}

#[derive(Serialize)]
struct Attempt {
    edits: Vec<usize>,
    trials: Vec<usize>,
    status: Status,
    blocker: Option<usize>,
}

struct Search<'a> {
    req: &'a Request,
    family: &'a Family,
    checks: &'a Runner,
    runner: Runner,
    trees: &'a Trees,
    goals: Vec<release::Goal>,
    attempts: Vec<Attempt>,
}

impl Search<'_> {
    fn hints(&self, run: &Run) -> Vec<Vec<usize>> {
        let Some(i) = run.client else { return vec![] };
        let Some(project) = &self.family.plan.consumers[i].project else {
            return vec![];
        };
        let Some(idx) = (0..self.req.clients.len()).find(|&j| input(j) == project.path) else {
            return vec![];
        };
        suggestions(self.trees, run, &self.req.clients[idx])
    }

    // A single observed failing protected build rules this choice out.
    // A broken library or an absent edge cannot serve as such a blocker.
    fn test(&mut self, edits: Vec<usize>) -> Result<Status> {
        let scratch = Scratch::new()?;
        let root = scratch.0.join("candidate");
        let expected = rollback::reverted(self.trees, &edits);
        trees::write(&root, &expected)?;
        let mut attempt = Attempt {
            edits,
            trials: vec![],
            status: Status::Pass,
            blocker: None,
        };
        for g in &self.goals {
            if self.runner.left() == 0 {
                attempt.status = Status::Unknown;
                break;
            }
            let id = g.run(
                self.family,
                self.checks,
                &mut self.runner,
                &root,
                "preflight-search",
            )?;
            attempt.trials.push(id);
            if self.trees.allow_script && isolation_snapshot(&root, true)? != expected {
                return Err("build modified the candidate during the search".into());
            }
            match self.runner.runs[id].status {
                Status::Pass => {}
                Status::Fail => {
                    attempt.blocker = Some(id);
                    attempt.status = Status::Fail;
                    break;
                }
                Status::Unknown => attempt.status = Status::Unknown,
            }
        }
        if isolation_snapshot(&root, self.trees.allow_script)? != expected {
            return Err("candidate changed during the search".into());
        }
        let status = attempt.status;
        self.attempts.push(attempt);
        Ok(status)
    }

    fn solve(&mut self) -> Result<Option<Vec<usize>>> {
        let mut ranks = vec![];
        for g in &self.goals {
            let run = &self.checks.runs[g.reference];
            if run.status == Status::Fail {
                for hints in self.hints(run) {
                    if !ranks.contains(&hints) {
                        ranks.push(hints);
                    }
                }
            }
        }
        let choices = self.trees.edits.len();
        let order = priority(choices, &ranks);
        let mut queue = VecDeque::new();
        let together = extend(&[], ranks.iter().filter_map(|v| v.first().copied()));
        if !together.is_empty() {
            queue.push_back(together);
        }
        for &id in &order {
            queue.push_back(vec![id]);
        }
        // Short exhaustive fallback for small changes. Large families use
        // the most relevant declarations, plus one broad rescue attempt.
        let cap = self.runner.left();
        let mut seen = BTreeSet::new();
        let mut feasible = None;
        let mut redirected = 0;
        if choices > 1 {
            queue.insert(queue.len().min(8), (0..choices).collect());
            let top = &order[..order.len().min(12)];
            for size in 2..=top.len() {
                for mask in 1usize..(1 << top.len()) {
                    if queue.len() > cap + choices {
                        break;
                    }
                    if mask.count_ones() as usize == size {
                        queue.push_back(extend(
                            &[],
                            top.iter()
                                .enumerate()
                                .filter(|(i, _)| mask & (1 << i) != 0)
                                .map(|(_, v)| *v),
                        ));
                    }
                }
            }
        }
        while self.runner.left() > 0 {
            let Some(choice) = queue.pop_front() else {
                break;
            };
            if !seen.insert(choice.clone()) {
                continue;
            }
            if self.test(choice.clone())? == Status::Pass {
                feasible = Some(choice);
                break;
            }
            // A new error can be visible only after fixing an earlier one.
            // Re-rank from that very compilation, without eliminating any
            // other hypotheses or assuming regressions are monotone.
            if choice.len() < choices && redirected < cap.div_ceil(2) {
                let attempt = self.attempts.last().unwrap();
                let run = attempt.blocker.or_else(|| {
                    attempt
                        .trials
                        .iter()
                        .find(|&&id| self.runner.runs[id].status == Status::Unknown)
                        .copied()
                });
                if let Some(id) = run {
                    let next = self.hints(&self.runner.runs[id]);
                    let suggested = extend(
                        &choice,
                        next.iter()
                            .filter_map(|v| v.iter().find(|i| !choice.contains(i)).copied()),
                    );
                    if !seen.contains(&suggested) {
                        queue.push_front(suggested);
                        redirected += 1;
                    }
                }
            }
        }
        let Some(mut best) = feasible else {
            return Ok(None);
        };
        'shrink: while self.runner.left() > 0 && best.len() > 1 {
            let candidate = best.clone();
            for smaller in subsets(&candidate) {
                if self.runner.left() == 0 {
                    break;
                }
                if seen.insert(smaller.clone()) && self.test(smaller.clone())? == Status::Pass {
                    best = smaller;
                    continue 'shrink;
                }
            }
            break;
        }
        Ok(Some(best))
    }
}

// Interleave suggestions from all sites before trying unrelated declarations.
fn priority(n: usize, ranks: &[Vec<usize>]) -> Vec<usize> {
    let mut chosen = vec![false; n];
    let mut order = vec![];
    for k in 0..ranks.iter().map(Vec::len).max().unwrap_or(0) {
        for rank in ranks {
            if let Some(&i) = rank.get(k) {
                if !chosen[i] {
                    chosen[i] = true;
                    order.push(i);
                }
            }
        }
    }
    order.extend((0..n).filter(|i| !chosen[*i]));
    order
}

// Try single deletions early. Then enumerate the remaining proper subsets.
// Large choices can never be certified under the budget. Enumerate a bounded
// prefix without relying on shifts by the full width.
fn subsets(v: &[usize]) -> impl Iterator<Item = Vec<usize>> + '_ {
    let single = (0..v.len()).map(move |i| v[..i].iter().chain(&v[i + 1..]).copied().collect());
    let width = v.len().min(usize::BITS as usize - 1);
    let rest = (1usize..(1 << width))
        .filter(move |m| (m.count_ones() as usize) + 1 < v.len())
        .map(move |m| {
            v[..width]
                .iter()
                .enumerate()
                .filter(|(i, _)| m & (1 << i) != 0)
                .map(|(_, x)| *x)
                .collect()
        });
    single.chain(rest)
}

fn proof(accepted: &[usize], attempts: &[Attempt]) -> (usize, bool) {
    // The original comparison directly refutes the empty rollback. Every
    // other strict subset needs its own observed client failure.
    let rejected = 1 + attempts
        .iter()
        .filter(|a| {
            a.status == Status::Fail
                && a.edits.len() < accepted.len()
                && a.edits.iter().all(|id| accepted.binary_search(id).is_ok())
        })
        .count();
    (
        rejected,
        1usize.checked_shl(accepted.len() as u32) == Some(rejected + 1),
    )
}

/// An exhaustive unsuccessful search can prove that a collection of
/// configurations cannot be kept together by any choice of these edits.
/// Shrinking the collection is sound only with *positive* controls too.
/// A skipped build after an earlier failure is never a passing build.
fn conflict(search: &Search<'_>) -> Result<Value> {
    let reference = |g: &release::Goal| &search.checks.runs[g.reference];
    let mut members = BTreeSet::new();
    for a in &search.attempts {
        let run = &search.runner.runs[a
            .blocker
            .ok_or("missing failure for a complete selection")?];
        members.insert(run.client.ok_or("missing blocked client")?);
    }
    let mut original: BTreeSet<_> = search
        .goals
        .iter()
        .filter(|g| reference(g).status == Status::Fail)
        .map(|g| g.client)
        .collect();
    if members.is_disjoint(&original) {
        members.insert(*original.first().ok_or("no original regression")?);
    }
    original.retain(|i| members.contains(i));
    let mut relaxations = vec![];
    for &client in &members {
        let mut choices = Vec::new();
        if original.len() == 1 && original.contains(&client) {
            choices.push(Vec::new());
        }
        for a in &search.attempts {
            let Some(bad) = a.blocker else { continue };
            if search.runner.runs[bad].client != Some(client) {
                continue;
            }
            // The ledger contains each requested client at most once per
            // selection. All other members must have *passed* in that row.
            let passed = a
                .trials
                .iter()
                .map(|&i| &search.runner.runs[i])
                .filter(|r| {
                    r.status == Status::Pass && r.client.is_some_and(|j| members.contains(&j))
                })
                .count();
            if passed + 1 == members.len() {
                choices.push(a.edits.clone());
            }
        }
        if let Some(edits) = choices.into_iter().min_by_key(|x| x.len()) {
            relaxations.push(json!({"without":client,"edits":edits}));
        }
    }
    Ok(
        json!({"clients":members,"minimal":relaxations.len()==members.len(),"relaxations":relaxations}),
    )
}

pub(super) fn investigate(
    req: &Request,
    out: &Path,
    record: &mut Value,
    f: &Family,
    checks: &Runner,
    rows: &[Comparison],
) -> Result<()> {
    let basis = Trees::align(
        &out.join("inputs/before"),
        &out.join("inputs/after"),
        trees::Alignment {
            items: true,
            hunks: false,
            split: &[],
            source_only: true,
            allow_script: req.allow_script,
            timeout: req.settings.timeout,
        },
    );
    let trees = match basis {
        Ok(trees) => trees,
        Err(error) => {
            record["combined"] =
                json!({"file":null,"reason":format!("Source rollback unavailable. {error}")});
            return Ok(());
        }
    };
    let mut goals = release::goals(f, checks, rows)?;
    goals.sort_by_key(|g| checks.runs[g.reference].status != Status::Fail);
    let runner = Runner::new(
        &out.join("search"),
        Settings {
            isolate: true,
            refine: false,
            max_checks: req.budget,
            ..Settings::default()
        },
    )?;
    if runner.rustc_version != checks.rustc_version {
        return Err("compiler changed during the downstream search".into());
    }
    let mut search = Search {
        req,
        family: f,
        checks,
        runner,
        trees: &trees,
        goals,
        attempts: vec![],
    };
    let solution = search.solve()?;
    super::assert_inputs(req, out)?;
    let complete = trees.edits.len() < usize::BITS as usize
        && search.attempts.len() + 1 == 1usize << trees.edits.len()
        && search.attempts.iter().all(|a| a.status != Status::Unknown);
    let mut result = if let Some(accepted) = &solution {
        release::test(out, f, checks, rows, &trees, accepted.clone())?
    } else {
        json!({"file":null,"reason":if complete{
            "Every source rollback left at least one protected downstream build failing."
        } else {
            "No working rollback was verified within the search. Other choices remain unresolved."
        }})
    };
    if let Some(accepted) = &solution {
        let (rejected, minimal) = proof(accepted, &search.attempts);
        result["rejected_subsets"] = json!(rejected);
        result["minimal"] = json!(minimal && result["file"].is_string());
    }
    record["search"] = json!({"basis":trees.edits,"goals":search.goals,"runs":search.runner.runs,
        "attempts":search.attempts,"complete":complete,"solution":solution,
        "cargo":search.runner.pinned_cargo,"rustc":search.runner.rustc_version});
    if complete && solution.is_none() {
        record["search"]["conflict"] = conflict(&search)?;
    }
    record["combined"] = result;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn includes_distant_subsets_and_rejects_unknowns() {
        let mut attempts = vec![];
        let choice = [2, 4, 6, 7];
        for edits in subsets(&choice) {
            assert!(!edits.is_empty());
            assert!(edits.len() < choice.len());
            attempts.push(Attempt {
                edits,
                trials: vec![0],
                status: Status::Fail,
                blocker: Some(0),
            });
        }
        let distinct: BTreeSet<_> = attempts.iter().map(|a| &a.edits).collect();
        assert_eq!(distinct.len(), 14);
        assert_eq!(proof(&choice, &attempts), (15, true));
        attempts.last_mut().unwrap().status = Status::Unknown;
        assert_eq!(proof(&choice, &attempts), (14, false));
        assert_eq!(proof(&[3], &[]), (1, true));
        assert!(!proof(&(0..512).collect::<Vec<_>>(), &[]).1);
    }

    #[test]
    fn independent_sites_take_turns() {
        assert_eq!(
            priority(6, &[vec![4, 2, 0], vec![5, 4, 2]]),
            [4, 5, 2, 0, 1, 3]
        );
    }
}
