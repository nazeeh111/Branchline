//! Conditional evaluation of all combinations of non-conflicting file edits.
mod guide;
mod hunks;
mod items;
mod joint;
mod options;
pub(crate) mod preflight;
mod present;
mod region;
mod rollback;
mod switches;
mod trees;
mod witness;

use crate::{
    compiler::{native::Demand, Build, Run, Runner, Settings, Status},
    conditional::Reads,
    model::Family,
    Result,
};
use region::{complement, count, frontier, Region};
use serde::Serialize;
use std::{collections::BTreeMap, fs, path::Path};
use trees::Trees;

const MAX_PENDING: usize = 8192;

#[derive(Serialize)]
struct Cell {
    guard: Region,
    selected: Vec<usize>,
    status: Status,
    run: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    observer: Option<usize>,
    inputs: Option<Reads>,
}

#[derive(Serialize)]
struct Control {
    selected: Vec<usize>,
    run: usize,
}

#[derive(Serialize)]
struct Trial {
    run: usize,
    selected: Vec<usize>,
    lock_from: Option<usize>,
    result: Status,
}

#[derive(Serialize)]
struct Finding {
    paths: Vec<usize>,
    check: usize,
    reversals: Vec<usize>,
}

#[derive(Serialize)]
struct Profile {
    target: String,
    features: Vec<String>,
    actual_target: String,
    local: Vec<String>,
    manifest: String,
    caller: String,
    trials: Vec<Trial>,
    resolved: Option<Vec<String>>,
    lock: Option<String>,
    cells: Vec<Cell>,
    switches: Option<Vec<switches::Switch>>,
    controls: Vec<Control>,
    pending: Vec<Region>,
    baseline: Status,
    candidate: Status,
    passed: String,
    failed: String,
    unresolved: String,
    ordinary_complete: bool,
    minimal_failures: Vec<Finding>,
    minimal_rollbacks: Vec<Finding>,
    controls_missing: usize,
    disagreement: Option<String>,
    stopped: Option<String>,
}

struct Search<'a> {
    family: &'a Family,
    witness: Option<&'a witness::Witness>,
    trees: &'a mut Trees,
    guidance: Option<&'a [usize]>,
    runner: &'a mut Runner,
    target: usize,
    mask: u64,
    demand: Demand,
    controls: BTreeMap<Vec<usize>, usize>,
    trace_deps: bool,
    anchor: Option<usize>,
    trials: Vec<Trial>,
    dependencies: BTreeMap<usize, (Reads, Region)>,
    cells: Vec<Cell>,
    pending: Vec<Region>,
    disagreement: Option<String>,
    stopped: Option<String>,
}

fn outcome(run: &Run) -> Status {
    if run.status == Status::Fail && !run.diagnostics.iter().any(|d| d.query == Some(0)) {
        return Status::Unknown;
    }
    run.status
}

fn matches(runner: &Runner, a: usize, b: usize) -> bool {
    let (x, y) = (&runner.runs[a], &runner.runs[b]);
    let status = outcome(x);
    status == outcome(y)
        && (status == Status::Unknown || (x.resolved == y.resolved && runner.same_lock(a, b)))
        && (status != Status::Fail
            || x.diagnostics.iter().any(|d| {
                d.query == Some(0) && y.diagnostics.iter().any(|e| e.query == Some(0) && e == d)
            }))
}

fn matching_site(native: &Run, plain: &Run) -> bool {
    native.diagnostics.iter().any(|d| {
        d.query == Some(0)
            && plain.diagnostics.iter().any(|e| {
                e.query == Some(0)
                    && d.code == e.code
                    && d.file == e.file
                    && d.line == e.line.saturating_add(1)
                    && d.column == e.column
                    && d.trait_candidates == e.trait_candidates
            })
    })
}

impl Search<'_> {
    fn check(&mut self, selected: &[usize], native: bool) -> Result<Option<usize>> {
        if !native {
            if let Some(&id) = self.controls.get(selected) {
                return Ok(Some(id));
            }
        }
        if self.runner.left() == 0 {
            return Ok(None);
        }
        // A trusted build script may read arbitrary package files. Use a
        // fresh source copy for every run, disallow projections and check
        // for writes in the tracked snapshot before accepting the result.
        let script = if self.trees.allow_script {
            let dir = crate::compiler::Scratch::new()?;
            let files = self.trees.materialize(selected);
            trees::write(&dir.0.join("api"), &files)?;
            Some((dir, files))
        } else {
            None
        };
        let package = if let Some((dir, _)) = &script {
            dir.0.join("api")
        } else {
            self.trees.select(selected)?
        };
        let mut build = Build::new(
            0,
            self.target,
            self.mask,
            vec![0],
            if native { "batch" } else { "isolate-control" },
        );
        build.package = Some(&package);
        build.lock_from = self.anchor;
        build.client = Some(0);
        if native {
            build.demands.push(self.demand);
        }
        let Some(id) = self.runner.check(self.family, build)? else {
            return Ok(None);
        };
        if let Some((_, files)) = &script {
            if &crate::conditional::isolation_snapshot(&package, true)? != files {
                return Err("build changed the private library source snapshot".into());
            }
        }
        self.runner.runs[id].revision = "overlay".to_owned();
        if let Some(w) = self.witness.filter(|_| !native) {
            w.restrict(&mut self.runner.runs[id]);
        }
        let result = outcome(&self.runner.runs[id]);
        self.trials.push(Trial {
            run: id,
            selected: selected.to_vec(),
            lock_from: self.anchor,
            result,
        });
        if result != Status::Unknown {
            if let Some(origin) = self.anchor {
                if !self.runner.same_lock(id, origin)
                    || self.runner.runs[id].resolved != self.runner.runs[origin].resolved
                {
                    self.disagreement = Some(format!(
                        "lock or library features changed between checks {origin} and {id}"
                    ));
                }
            } else if !native && self.runner.lock(id).is_ok() {
                self.anchor = Some(id);
            } else if !native {
                self.disagreement = Some(format!("ordinary check {id} has no lockfile"));
            }
            let observed = if native {
                self.runner.observed_inputs(id, &package)
            } else if self.trace_deps {
                self.runner.source_dependencies(id, &package)
            } else {
                None
            };
            if let Some(inputs) = observed {
                if let Some(guard) = self.trees.guard(&inputs) {
                    self.dependencies.insert(id, (inputs, guard));
                }
            }
        }
        self.runner.discard_private_target(id)?;
        if !native {
            self.controls.insert(selected.to_vec(), id);
        }
        Ok(Some(id))
    }

    fn next(&self) -> Option<Vec<usize>> {
        if let Some(point) = self
            .guidance
            .and_then(|priority| guide::next(&self.cells, self.trees.width(), priority))
        {
            return Some(point);
        }
        // Approach from both ends. A one-edit rollback can be certified
        // under a tight budget even when the failure requires many edits.
        let rollback = self.cells.len() % 2 == 1;
        let best = self
            .pending
            .iter()
            .map(|r| r.corner(rollback))
            .min_by(|a, b| a.len().cmp(&b.len()).then_with(|| a.cmp(b)))?;
        Some(self.point(&best, rollback))
    }

    // Stock Cargo owns the verdict and diagnostic. An optional native run
    // supplies the FileLoader trace. Both dep-info sets must agree exactly.
    fn sample(&mut self, selected: Vec<usize>) -> Result<Option<Cell>> {
        let Some(run) = self.check(&selected, false)? else {
            return Ok(None);
        };
        let status = outcome(&self.runner.runs[run]);
        let point = Region::point(self.trees.width(), &selected);
        let mut cell = Cell {
            guard: point,
            selected,
            status,
            run,
            observer: None,
            inputs: None,
        };
        let Some((stock, guard)) = self.dependencies.remove(&run) else {
            return Ok(Some(cell));
        };
        if self.runner.settings.driver.is_none() {
            cell.guard = guard;
            cell.inputs = Some(stock);
            return Ok(Some(cell));
        }
        let Some(observer) = self.check(&cell.selected, true)? else {
            return Ok(Some(cell));
        };
        let Some((mut inputs, native_guard)) = self.dependencies.remove(&observer) else {
            return Ok(Some(cell));
        };
        let native = &self.runner.runs[observer];
        // The renderer may spell a type as Compact or dispatch::Compact.
        // Check the same compiler code and source location, retaining the
        // exact ordinary diagnostic for every witness and subsequent check.
        let ordinary = &self.runner.runs[run];
        let agree = outcome(native) == status
            && (status != Status::Fail || matching_site(native, ordinary));
        if !agree
            || native_guard != guard
            || inputs
                .text
                .union(&inputs.binary)
                .ne(stock.dependencies.iter())
        {
            self.disagreement = Some(format!(
                "ordinary check {run} did not confirm native check {observer}"
            ));
            return Ok(None);
        }
        inputs.dependencies = stock.dependencies;
        cell.observer = Some(observer);
        cell.guard = guard;
        cell.inputs = Some(inputs);
        Ok(Some(cell))
    }

    fn observe(&mut self) -> Result<()> {
        while let Some(selected) = self.next() {
            let Some(cell) = self.sample(selected)? else {
                if self.disagreement.is_none() {
                    self.stopped = Some("check budget exhausted".into());
                }
                break;
            };
            // With identical inputs the first divergent read must distinguish
            // any two representative paths. Reject overlapping observations.
            if self
                .cells
                .iter()
                .any(|prev| prev.guard.intersects(&cell.guard))
            {
                self.disagreement = Some("overlapping compiler paths".into());
                break;
            }
            let Some(next) = cell.guard.remove(&self.pending, MAX_PENDING) else {
                self.stopped = Some("remaining region limit reached".into());
                break;
            };
            self.pending = next;
            self.cells.push(cell);
            if self.disagreement.is_some() {
                break;
            }
        }
        Ok(())
    }

    fn candidates(&self, rollback: bool) -> Vec<Vec<usize>> {
        frontier(
            self.cells
                .iter()
                .map(|c| (&c.guard, c.status))
                .chain(self.pending.iter().map(|r| (r, Status::Unknown))),
            rollback,
        )
    }

    fn point(&self, choices: &[usize], rollback: bool) -> Vec<usize> {
        if rollback {
            complement(self.trees.width(), choices)
        } else {
            choices.to_vec()
        }
    }

    fn certify(&mut self, choices: Vec<usize>, rollback: bool) -> Result<Option<Finding>> {
        let point = self.point(&choices, rollback);
        let Some(check) = self.check(&point, false)? else {
            return Ok(None);
        };
        let mut reversals = vec![];
        for i in 0..choices.len() {
            let mut smaller = choices.clone();
            smaller.remove(i);
            let point = self.point(&smaller, rollback);
            let Some(control) = self.check(&point, false)? else {
                return Ok(None);
            };
            reversals.push(control);
        }
        Ok(Some(Finding {
            paths: choices,
            check,
            reversals,
        }))
    }

    fn validate_controls(&mut self) {
        for (selected, &id) in &self.controls {
            let point = Region::point(self.trees.width(), selected);
            if let Some(c) = self.cells.iter().find(|c| c.guard.intersects(&point)) {
                if !matches(self.runner, c.run, id) {
                    self.disagreement = Some(format!(
                        "check {} disagrees with ordinary Cargo check {id}",
                        c.run
                    ));
                    return;
                }
            }
        }
    }

    fn audit(&mut self) -> Result<()> {
        let n = self.trees.width();
        // Each increment visits a new binary vector. The check budget
        // bounds this walk even for widths larger than a machine word.
        let mut bits = vec![false; n];
        loop {
            let selected: Vec<_> = bits
                .iter()
                .enumerate()
                .filter_map(|(i, &b)| b.then_some(i))
                .collect();
            if self.check(&selected, false)?.is_none() {
                self.stopped
                    .get_or_insert("ordinary audit budget exhausted".into());
                return Ok(());
            }
            let Some(i) = bits.iter().position(|b| !b) else {
                return Ok(());
            };
            bits[..i].fill(false);
            bits[i] = true;
        }
    }

    fn solve(mut self) -> Result<Profile> {
        let n = self.trees.width();
        let all: Vec<_> = (0..n).collect();
        let before = self.check(&[], false)?;
        let after = self.check(&all, false)?;
        let baseline = before
            .map(|i| outcome(&self.runner.runs[i]))
            .unwrap_or(Status::Unknown);
        let candidate = after
            .map(|i| outcome(&self.runner.runs[i]))
            .unwrap_or(Status::Unknown);
        self.observe()?;
        self.trace_deps = false;
        self.dependencies.clear();
        self.validate_controls();
        let mut minimal_failures = vec![];
        let mut minimal_rollbacks = vec![];
        let mut controls_missing = 0;
        if self.disagreement.is_none() && baseline == Status::Pass {
            for rollback in [false, true] {
                if rollback && candidate != Status::Fail {
                    continue;
                }
                for paths in self.candidates(rollback) {
                    if let Some(cert) = self.certify(paths, rollback)? {
                        if rollback {
                            minimal_rollbacks.push(cert);
                        } else {
                            minimal_failures.push(cert);
                        }
                    } else {
                        controls_missing += 1;
                    }
                }
            }
        }
        if self.runner.settings.audit && self.disagreement.is_none() {
            self.audit()?;
        }
        self.validate_controls();
        let ordinary_complete = n < usize::BITS as usize && self.controls.len() == 1usize << n;
        let quarantined = self.disagreement.is_some();
        let summary = |s| {
            count(
                self.cells
                    .iter()
                    .filter(|c| c.status == s && !quarantined)
                    .map(|c| &c.guard),
            )
        };
        let passed = summary(Status::Pass);
        let failed = summary(Status::Fail);
        let unresolved = if quarantined {
            minimal_failures.clear();
            minimal_rollbacks.clear();
            count(std::iter::once(&Region::any(n)))
        } else {
            count(
                self.pending.iter().chain(
                    self.cells
                        .iter()
                        .filter(|c| c.status == Status::Unknown)
                        .map(|c| &c.guard),
                ),
            )
        };
        let features = self.family.dependency_features(self.mask);
        let target = self.family.plan.targets[self.target].clone();
        let manifest = self.runner.caller_manifest(
            self.family,
            Path::new("../api"),
            Path::new("src/lib.rs"),
            &features,
            self.family.plan.default_features,
        )?;
        let caller = crate::compiler::emit_item(0, &self.family.queries[0].body);
        let lock = self
            .anchor
            .map(|id| self.runner.lock(id))
            .transpose()?
            .map(String::from_utf8)
            .transpose()?;
        let switches = if quarantined {
            None
        } else {
            switches::derive(&self.cells, n, &self.controls)
        };
        Ok(Profile {
            switches,
            local: self
                .runner
                .fixed_caller
                .as_ref()
                .map(|c| c.active.clone())
                .unwrap_or_default(),
            actual_target: if target == "host" {
                self.runner.host.clone()
            } else {
                target.clone()
            },
            target,
            features,
            manifest,
            caller,
            lock,
            trials: self.trials,
            resolved: self.anchor.map(|id| self.runner.runs[id].resolved.clone()),
            controls: self
                .controls
                .into_iter()
                .map(|(selected, run)| Control { selected, run })
                .collect(),
            cells: self.cells,
            pending: self.pending,
            baseline,
            candidate,
            passed,
            failed,
            unresolved,
            ordinary_complete,
            minimal_failures,
            minimal_rollbacks,
            controls_missing,
            disagreement: self.disagreement,
            stopped: self.stopped,
        })
    }
}

pub(crate) fn run(args: impl Iterator<Item = String>) -> Result<i32> {
    investigate(options::parse(args)?, false).map(|(code, _, _)| code)
}

fn investigate(opt: options::Options, quiet: bool) -> Result<(i32, serde_json::Value, Trees)> {
    let mut trees = Trees::open(&opt)?;
    let mut family = opt.family(&trees.package)?;
    let requests = family.bdd.count(family.support) as usize * family.plan.targets.len();
    let reserve = if opt.patch && opt.budget >= requests * 7 {
        requests * 3
    } else {
        0
    };
    if requests == 0 {
        return Err("empty set of supported builds".into());
    }
    let priority = guide::priorities(&trees, &opt.probe);
    let dimension = trees.width() as u32;
    let exceeds = |quota: usize| 1usize.checked_shl(dimension).is_none_or(|n| n > quota);
    let project_hold = if !opt.audit
        && opt.projects
        && opt.budget - reserve >= 5 * requests
        && exceeds((opt.budget - reserve - 2 * requests.min(24)) / requests)
    {
        2 * requests.min(24)
    } else {
        0
    };
    let checks = opt.budget - reserve - project_hold;
    let settings = Settings {
        driver: opt.driver.clone(),
        max_checks: checks,
        timeout: opt.timeout,
        share_revisions: opt.driver.is_some(),
        isolate: true,
        audit: opt.audit,
        online: opt.online,
        refine: false,
        ..Settings::default()
    };
    let caller_barrier = family.queries[0].barrier.clone();
    let can_share = trees.can_share && !opt.direct && caller_barrier.is_none();
    let mut runner = Runner::new(&opt.out, settings)?;
    runner.fixed_caller = opt.witness.as_ref().map(|w| w.caller_features.clone());
    let mut matrix = vec![];
    for target in &family.plan.targets {
        for mask in 0..1u64 << family.plan.features.len() {
            if family.bdd.holds(family.support, mask) {
                matrix.push(serde_json::json!({"target":target,"features":family.dependency_features(mask)}));
            }
        }
    }
    let mut profiles = vec![];
    for target in 0..family.plan.targets.len() {
        for mask in 0..1u64 << family.plan.features.len() {
            if !family.bdd.holds(family.support, mask) {
                continue;
            }
            // Divide unspent checks among remaining supported profiles.
            // Prefer a baseline/candidate pair over two unrelated baselines.
            let left = checks.saturating_sub(runner.runs.len());
            let quota = left.div_ceil(requests - profiles.len()).max(2).min(left);
            runner.settings.max_checks = runner.runs.len() + quota;
            let guidance = ((opt.items || trees.width() >= 4) && exceeds(quota))
                .then_some(priority.as_slice());
            let guard = family.context(mask);
            let width = trees.width();
            let demand = Demand {
                query: 0,
                client: 0,
                guard,
            };
            let search = Search {
                family: &family,
                witness: opt.witness.as_ref(),
                guidance,
                trees: &mut trees,
                runner: &mut runner,
                target,
                mask,
                demand,
                controls: BTreeMap::new(),
                anchor: None,
                trials: vec![],
                trace_deps: can_share,
                dependencies: BTreeMap::new(),
                cells: vec![],
                pending: vec![Region::any(width)],
                disagreement: None,
                stopped: None,
            };
            profiles.push(search.solve()?);
        }
    }
    let code = if profiles.iter().any(|p| p.disagreement.is_some()) {
        4
    } else if profiles
        .iter()
        .any(|p| p.baseline == Status::Pass && p.failed != "0")
    {
        1
    } else if profiles.iter().any(|p| {
        p.unresolved != "0"
            || p.baseline != Status::Pass
            || opt.witness.is_some() && p.candidate != Status::Fail
            || p.controls_missing > 0
            || opt.audit && !p.ordinary_complete
    }) {
        3
    } else {
        0
    };
    trees.assert_unchanged(&opt.before, &opt.after, &runner.out)?;
    if !profiles
        .iter()
        .flat_map(|p| &p.cells)
        .filter_map(|c| c.inputs.as_ref())
        .all(Reads::library_unchanged)
    {
        return Err("standard library source lookup changed during isolation".into());
    }
    let joint = joint::Joint::for_profiles(trees.width(), &profiles);
    runner.settings.max_checks = opt.budget - project_hold;
    let patches = rollback::export(&mut runner, &trees, &family, &profiles, &joint, &opt)?;
    runner.settings.max_checks = opt.budget;
    let projects = present::export(&trees, &family, &profiles, &mut runner, &opt)?;
    let record = serde_json::json!({
        "schema":"branchline-isolate/1","evidence_version":3,"requests":matrix,"git_base":opt.commit,"package":trees.package,"probe":opt.probe,
        "witness":opt.witness,"source_only":opt.source_only,"frozen":trees.frozen,
        "priority":priority,"allow_build_script":opt.allow_script,"caller_barrier":caller_barrier,
        "units":if opt.items {"items"} else if opt.hunks {"hunks"} else if !opt.split.is_empty() {"split"} else {"files"},
        "source_mode":if !can_share {"direct"} else if opt.driver.is_some() {"file-loader"} else {"dep-info"},
        "driver":can_share && opt.driver.is_some(),"export":opt.projects,"rustc":runner.rustc_version,"cargo":runner.pinned_cargo,
        "defaults":opt.defaults,"audit":opt.audit,"budget":opt.budget,"edits":trees.edits,
        "selections":count(std::iter::once(&Region::any(trees.width()))),
        "patch_requested":opt.patch,"patches":patches,"joint":joint,"profiles":profiles,"runs":runner.runs,"projects":projects,"exit":code
    });

    fs::write(
        runner.out.join("report.json"),
        serde_json::to_vec_pretty(&record)?,
    )?;
    present::save(&runner.out, &record, quiet)?;
    Ok((code, record, trees))
}
