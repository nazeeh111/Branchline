//! Check feature repairs on an uncommitted application. No Git or Cargo
//! operation that can write source runs against the user's workspace here.
mod validation;
use super::{
    ensure,
    manifest::{self, Edit},
    snapshot::{self, Snapshot},
    text, Check, Context, Graph, Lock, Observation, Package, Result, Space,
};
use crate::{
    compiler::{execute_at, version_at, Scratch, Status},
    model::valid_name,
    upgrades::{
        hints,
        units::{self, Unit},
    },
};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap as Map, BTreeSet as Set},
    fs,
    path::{Path, PathBuf},
};

type Units = Map<Package, Unit>;

fn copied<'a>(live: &Context<'a>, root: &Path) -> Result<Context<'a>> {
    for tool in ["cargo", "rustc"] {
        ensure(
            version_at(tool, root)? == version_at(tool, &live.root)?,
            "copy selects a different toolchain",
        )?;
    }
    Ok(Context {
        root: root.to_path_buf(),
        source: fs::read(root.join("Cargo.lock"))?,
        manifest: fs::read(root.join("Cargo.toml"))?,
        options: live.options,
        args: live.args.clone(),
        origin: live.origin.clone(),
        scratch: Scratch::new()?,
    })
}

fn metadata(ctx: &Context<'_>, expected: &Lock) -> Result<(Graph, Value)> {
    let lock = Lock::read(&ctx.root.join("Cargo.lock"))?;
    ensure(
        lock.packages.keys().eq(expected.packages.keys()),
        "registry versions or checksums changed",
    )?;
    let (graph, data) = ctx.metadata(&ctx.scratch.0.join("project"), &lock.text, true)?;
    for p in data["packages"].as_array().ok_or("missing packages")? {
        if p["source"].is_null() {
            let path = Path::new(text(p, "manifest_path")?).canonicalize()?;
            ensure(
                path.starts_with(&ctx.root),
                "local package outside workspace copy",
            )?;
        }
    }
    Ok((graph, data))
}

fn features(
    ctx: &Context<'_>,
    mut graph: Graph,
    data: &Value,
    dir: &Path,
    events: &str,
) -> Result<Units> {
    // Resolve only normal dependencies for the actual workspace feature
    // selection. An all-features metadata node is insufficient evidence.
    let logs = Scratch::new()?;
    let mut command = ctx.command(dir, &logs.0.join("target"))?;
    command.args([
        "tree",
        "--workspace",
        "--locked",
        "--edges",
        "normal",
        "--prefix",
        "none",
        "--format",
        "{p}\t{f}|",
    ]);
    command.args(ctx.args.iter().skip(5).filter(|a| *a != "--all-targets"));
    ensure(
        execute_at(&mut command, &ctx.root, &logs.0, ctx.options.timeout)? == Some(0),
        "could not resolve normal dependency features",
    )?;
    let tree = units::normal(&fs::read_to_string(logs.0.join("stdout"))?);
    graph.declared = units::declarations(data);
    Ok(units::measure(&graph, &ctx.origin, &tree, events, vec![])?.units)
}

fn existing(ctx: &Context<'_>, row: &Check) -> Result<(Units, Value)> {
    let dir = ctx.scratch.0.join(format!("case-{:04x}", row.mask));
    let seed = Lock::read(&dir.join("Cargo.lock"))?;
    let (graph, data) = ctx.metadata(
        &ctx.scratch.0.join(format!("features-{:04x}", row.mask)),
        &seed.text,
        true,
    )?;
    let log = fs::read_to_string(dir.join("stdout"))?;
    Ok((features(ctx, graph, &data, &dir, &log)?, data))
}

#[derive(PartialEq, Eq)]
struct Run {
    observation: Observation,
    enabled: Map<String, Vec<String>>,
}

fn clean(
    ctx: &Context<'_>,
    expected: &Lock,
    edits: &[Edit],
    before: Option<&Value>,
) -> Result<Run> {
    let dir = ctx.scratch.0.join("project");
    let (graph, data) = metadata(ctx, expected)?;
    if let Some(initial) = before {
        manifest::validate(initial, &data, &ctx.root, edits)?;
    }
    let observed = ctx.build(&dir, &data, &ctx.scratch.0.join("target"), &graph.lock.text)?;
    let mut enabled = Map::new();
    if !edits.is_empty() {
        let log = fs::read_to_string(dir.join("stdout"))?;
        let units = features(ctx, graph, &data, &dir, &log)?;
        for e in edits {
            let unit = units
                .get(&e.package)
                .ok_or("edited library lacks one matching normal compiler unit")?;
            ensure(
                e.features.iter().all(|f| unit.enabled.contains(f)),
                "request absent in compiled unit",
            )?;
            enabled.insert(e.package.label(), unit.enabled.clone());
        }
    }
    Ok(Run {
        observation: observed,
        enabled,
    })
}

struct Experiment<'a> {
    live: &'a Context<'a>,
    initial: Snapshot,
    lock: Lock,
    out: PathBuf,
    original: &'a Observation,
    baseline: &'a Observation,
    rows: &'a [Check],
    space: &'a Space,
}

impl Experiment<'_> {
    fn edit(&self, edits: &[Edit]) -> Result<(Run, Snapshot)> {
        let tmp = Scratch::new()?;
        let root = tmp.0.join("workspace");
        self.initial.write(&root)?;
        let ctx = copied(self.live, &root)?;
        ctx.check_override()?;
        let (_, original) = metadata(&ctx, &self.lock)?;
        manifest::change(&ctx, &root, edits)?;
        let edited = Snapshot::read(&root, &self.out)?;
        // Reject any unrelated write before compiling an edit.
        let manifests = edits.iter().map(|e| e.manifest.clone()).collect::<Vec<_>>();
        self.initial.diff(&edited, &manifests)?;
        let updated = copied(self.live, &root)?;
        let result = clean(&updated, &self.lock, edits, Some(&original))?;
        edited.check(&root, &self.out)?;
        Ok((result, edited))
    }

    fn control(&self, root: &Path) -> Result<()> {
        self.initial.check(root, &self.out)?;
        let observed = clean(&copied(self.live, root)?, &self.lock, &[], None)?;
        ensure(
            observed.observation == *self.original,
            "unmodified copy produced different compiler evidence",
        )?;
        self.initial.check(root, &self.out)
    }

    fn confirm(&self, edits: &[Edit], omissions: Vec<Value>) -> Result<Value> {
        // Recreate the edit and prove the artifact itself works, with a
        // fresh target for each control and an exact Git round trip.
        let (first, edited) = self.edit(edits)?;
        ensure(
            first.observation.status == Status::Pass
                && first.observation.artifacts == self.baseline.artifacts,
            "fresh edit changed the target scope or no longer passes",
        )?;
        let tmp = Scratch::new()?;
        let root = tmp.0.join("workspace");
        self.initial.write(&root)?;
        self.control(&root)?;
        let manifests = edits.iter().map(|e| e.manifest.clone()).collect::<Vec<_>>();
        let bytes = self.initial.diff(&edited, &manifests)?;
        let patch = tmp.0.join("workspace.patch");
        fs::write(&patch, &bytes)?;
        snapshot::apply(&root, &patch, false)?;
        edited.check(&root, &self.out)?;
        let replay = clean(&copied(self.live, &root)?, &self.lock, edits, None)?;
        ensure(
            first == replay,
            "Git-applied patch disagrees with original probe",
        )?;
        edited.check(&root, &self.out)?;
        let validation = self.validate_family(&edited, &replay.observation, &root, edits)?;
        snapshot::apply(&root, &patch, true)?;
        self.control(&root)?;
        self.initial.check(&self.live.root, &self.out)?;
        if validation["blocked"]
            .as_array()
            .is_some_and(|v| !v.is_empty())
        {
            return Ok(
                json!({"verified":false,"validation":validation,"reason":"could not recheck a previously passing selection"}),
            );
        }
        if validation["regressed"]
            .as_array()
            .is_some_and(|v| !v.is_empty())
        {
            return Ok(
                json!({"verified":false,"validation":validation,"reason":"the edit broke a previously passing release selection"}),
            );
        }
        fs::write(self.out.join("workspace.patch"), &bytes)?;
        Ok(
            json!({"verified":true,"path":"workspace.patch","diff":std::str::from_utf8(&bytes)?,"edits":edits,"scope":"updated",
            "registry_packages":self.lock.packages.len(),"enabled":replay.enabled,
            "applied":replay.observation,"withdrawal":self.original,"omissions":omissions,"validation":validation}),
        )
    }
}

fn proposals(
    ctx: &Context<'_>,
    first: &Check,
    last: &Check,
    isolated: Option<&Value>,
) -> Result<Vec<Vec<Edit>>> {
    let (before, _) = existing(ctx, first)?;
    let (after, data) = existing(ctx, last)?;
    let errors = last
        .observation
        .errors
        .iter()
        .map(|e| e.site.clone())
        .collect::<Vec<_>>();
    let candidates = hints::ranked(&before, &after, &errors);
    let mut choices = vec![];
    let mut combined = vec![];
    let mut options = vec![];
    // A verified isolated intervention gets first consideration. The whole
    // application must independently confirm it under its own feature graph.
    if let Some(request) = isolated
        .filter(|p| p["matched"] == true)
        .map(|p| &p["request"])
        .filter(|r| r.is_object())
    {
        if let Some(p) = after
            .keys()
            .find(|p| request["package"] == p.name && request["version"] == p.version)
        {
            let flags: Vec<String> = serde_json::from_value(request["features"].clone())?;
            options.push((p.clone(), flags, true));
        }
    }
    options.extend(candidates.into_iter().map(|c| (c.package, c.flags, false)));
    for (p, mut flags, isolated) in options {
        let Ok(mut edit) = manifest::owner(&data, &ctx.root, &last.observation.errors, &p) else {
            continue;
        };
        flags.retain(|f| valid_name(f) && !after[&p].enabled.contains(f));
        if flags.is_empty() {
            continue;
        }
        edit.features = flags.clone();
        if isolated {
            choices.push(vec![edit.clone()]);
        }
        if combined.len() < 4 && !combined.iter().any(|e: &Edit| e.package == p) {
            combined.push(edit.clone());
        }
        for f in &flags {
            edit.features = vec![f.clone()];
            choices.push(vec![edit.clone()]);
        }
        if flags.len() > 1 {
            edit.features = flags;
            choices.push(vec![edit]);
        }
    }
    if combined.len() > 1 {
        choices.insert(choices.len().min(2), combined);
    }
    let mut seen = Set::new();
    choices.retain(|v| seen.insert(v.clone()));
    Ok(choices)
}

fn omissions(edits: &[Edit]) -> Vec<Vec<Edit>> {
    let mut result = vec![];
    for (i, e) in edits.iter().enumerate() {
        for j in 0..e.features.len() {
            let mut smaller = edits.to_vec();
            smaller[i].features.remove(j);
            if smaller[i].features.is_empty() {
                smaller.remove(i);
            }
            if !smaller.is_empty() {
                result.push(smaller);
            }
        }
    }
    result
}

fn probe(
    lab: &Experiment<'_>,
    attempts: &mut Vec<Value>,
    keys: &mut Map<Vec<Edit>, usize>,
    specs: &[Edit],
) -> Result<usize> {
    if let Some(i) = keys.get(specs) {
        return Ok(*i);
    }
    ensure(
        attempts.len() < lab.live.options.repair_budget,
        "workspace patch budget exhausted",
    )?;
    let i = attempts.len();
    let value = match lab.edit(specs) {
        Ok((run, _)) => json!({"edits":specs,"status":run.observation.status,
            "errors":run.observation.errors,"enabled":run.enabled}),
        Err(e) => {
            json!({"edits":specs,"status":"unknown","reason":e.to_string().chars().take(400).collect::<String>()})
        }
    };
    attempts.push(value);
    keys.insert(specs.to_vec(), i);
    Ok(i)
}

fn search(
    lab: &Experiment<'_>,
    proposals: Vec<Vec<Edit>>,
    attempts: &mut Vec<Value>,
    rejected: &mut Vec<Value>,
) -> Result<Value> {
    ensure(
        !proposals.is_empty(),
        "no supported feature request reaches the failing unit",
    )?;
    let mut keys = Map::new();
    let mut checked = Set::new();
    'next: for mut specs in proposals {
        let i = probe(lab, attempts, &mut keys, &specs)?;
        if attempts[i]["status"] != "pass" {
            continue;
        }
        'reduce: loop {
            let mut controls = vec![];
            for smaller in omissions(&specs) {
                let i = probe(lab, attempts, &mut keys, &smaller)?;
                match attempts[i]["status"].as_str() {
                    Some("pass") => {
                        specs = smaller;
                        continue 'reduce;
                    }
                    Some("fail") => controls.push(json!(i)),
                    _ => continue 'next,
                }
            }
            if !checked.insert(specs.clone()) {
                continue 'next;
            }
            let proof = lab.confirm(&specs, controls)?;
            if proof["verified"] == true {
                return Ok(proof);
            }
            rejected.push(proof);
            continue 'next;
        }
    }
    if rejected.is_empty() {
        Err("no fully verified workspace patch in the tested requests".into())
    } else if rejected.iter().any(|p| {
        p["validation"]["regressed"]
            .as_array()
            .is_some_and(|v| !v.is_empty())
    }) {
        Err("withheld edits that broke a previously passing release selection".into())
    } else {
        Err(
            "withheld edits because a previously passing release selection could not be rechecked"
                .into(),
        )
    }
}

pub(super) fn investigate(
    ctx: &Context<'_>,
    rows: &[Check],
    space: &Space,
    isolated: Option<&Value>,
) -> Result<Value> {
    let out = ctx.options.out.canonicalize()?;
    let mut attempts = vec![];
    let mut rejected = vec![];
    let result = (|| -> Result<Value> {
        let first = rows
            .iter()
            .find(|r| r.mask == 0 && r.observation.status == Status::Pass && r.paired)
            .ok_or("patch verification needs a confirmed passing baseline")?;
        let last = rows
            .iter()
            .find(|r| r.mask == space.full() && r.observation.status == Status::Fail && r.paired)
            .ok_or("patch verification needs a confirmed failing update")?;
        let choices = proposals(ctx, first, last, isolated)?;
        let initial = Snapshot::read(&ctx.root, &out)?;
        let lab = Experiment {
            live: ctx,
            initial,
            lock: Lock::read(&ctx.root.join("Cargo.lock"))?,
            out,
            original: &last.observation,
            baseline: &first.observation,
            rows,
            space,
        };
        let result = search(&lab, choices, &mut attempts, &mut rejected);
        lab.initial.check(&ctx.root, &lab.out)?;
        result
    })();
    ctx.unchanged()?;
    let mut proof = result.unwrap_or_else(
        |e| json!({"verified":false,"reason":e.to_string().chars().take(480).collect::<String>()}),
    );
    proof["attempts"] = json!(attempts);
    proof["rejected"] = json!(rejected);
    proof["budget"] = json!(ctx.options.repair_budget);
    Ok(proof)
}
