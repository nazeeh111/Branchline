//! Rebuild a guarded table of compiler observations for full downstream projects.
//! The key identifies a compiler definition slot, not a cross-build semantic
//! equivalence. Assignment counts and actual function reads stay separate.
use crate::{
    closure::Closure,
    compiler::owners::{self, Function, Unit},
    evidence::Region,
    guard::{Bdd, Id, NO},
    model::Plan,
    report, Result,
};
use serde::Serialize;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::Path,
};

fn index(v: &Value) -> Result<usize> {
    Ok(serde_json::from_value(v.clone())?)
}
fn get_str(v: &Value) -> Result<&str> {
    v.as_str().ok_or_else(|| "expected a string".into())
}
fn array(v: &Value) -> Result<&[Value]> {
    v.as_array()
        .map(Vec::as_slice)
        .ok_or_else(|| "expected a list".into())
}
fn node(v: &Value, limit: usize) -> Result<Id> {
    let id = index(v)?;
    if id >= limit {
        return Err("guard outside decision table".into());
    }
    Ok(id)
}

#[derive(Serialize)]
struct Assignment {
    client: usize,
    target: usize,
    revisions: Vec<usize>,
    guard: Region,
    local: Vec<String>,
    features: Vec<String>,
    api: Vec<String>,
    status: String,
    lane: Option<usize>,
}

type Context = (usize, usize);

fn units(
    report: &Value,
    plan: &Plan,
    bdd: &mut Bdd,
) -> Result<(BTreeMap<usize, Assignment>, BTreeMap<usize, Id>)> {
    let limit = bdd.nodes.len() + 2;
    let runs = array(&report["runs"])?;
    let mut results: BTreeMap<usize, Assignment> = BTreeMap::new();
    let mut supports = BTreeMap::new();
    let mut pending = BTreeSet::new();
    let global = bdd.parse(&plan.support)?;
    for (ci, c) in plan
        .consumers
        .iter()
        .enumerate()
        .filter(|(_, c)| c.project.is_some())
    {
        let local = bdd.parse(&c.support)?;
        supports.insert(ci, bdd.and(global, local));
        for ri in 0..plan.revisions.len() {
            for ti in 0..plan.targets.len() {
                pending.insert((ci, ri, ti));
            }
        }
    }
    if pending.is_empty() {
        return Err("no project inputs".into());
    }
    for world in array(&report["study"]["worlds"])? {
        let ci = index(&world["client"])?;
        let Some(&support) = supports.get(&ci) else {
            continue;
        };
        let ri = index(&world["revision"])?;
        let ti = index(&world["target"])?;
        if !pending.remove(&(ci, ri, ti))
            || support != node(&world["support"], limit)?
            || world["quarantined"] != 0
            || world["direct"] != 0
        {
            return Err("unexpected or disputed project world".into());
        }
        let mut covered = NO;
        let mut regions = [NO; 3];
        for fact in array(&world["facts"])? {
            let guard = node(&fact["guard"], limit)?;
            if guard == NO || bdd.and(covered, guard) != NO || bdd.minus(guard, support) != NO {
                return Err("overlapping or unsupported project guards".into());
            }
            let status = get_str(&fact["status"])?;
            let state = match status {
                "pass" => 0,
                "fail" => 1,
                "unknown" => 2,
                _ => return Err("unrecognized status".into()),
            };
            regions[state] = bdd.or(regions[state], guard);
            covered = bdd.or(covered, guard);
            if fact["run"].is_null() && status == "unknown" {
                continue;
            }
            let id = index(&fact["run"])?;
            let run = runs.get(id).ok_or("missing compiler invocation")?;
            let revision = plan
                .revisions
                .iter()
                .find(|r| run["revision"] == r.id)
                .ok_or("unknown revision")?;
            if fact["kind"] != "project"
                || run["role"] != "direct"
                || run["id"] != id
                || run["client"] != ci
                || run["target"] != plan.targets[ti]
                || revision.path != plan.revisions[ri].path
                || run["status"] != status
                || !fact["query"].is_null()
            {
                return Err("project fact refers to a different invocation".into());
            }
            let local: Vec<String> = serde_json::from_value(run["local"].clone())?;
            let mask = local.iter().try_fold(0u64, |m, s| {
                plan.features
                    .iter()
                    .position(|f| f == s)
                    .filter(|&i| m & (1 << i) == 0)
                    .map(|i| m | (1 << i))
                    .ok_or("invalid representative")
            })?;
            if !bdd.holds(guard, mask) {
                return Err("representative outside observed guard".into());
            }
            let mut features = vec![];
            let mut lane = None;
            let mut allowed = bdd.point(mask);
            if status != "unknown" {
                let unit: Unit = serde_json::from_value(run["project_unit"].clone())?;
                let mut closure: Closure = serde_json::from_value(run["feature_closure"].clone())?;
                closure.resolved.sort();
                if closure.resolved != unit.features
                    || unit.summary.is_some() != (status == "pass")
                    || run["wrapper"] != true
                    || !run["dependency_edge"].is_string()
                    || plan.consumers[ci]
                        .project
                        .as_ref()
                        .map(|p| p.default_features)
                        != Some(closure.defaults)
                {
                    return Err("inconsistent client compiler unit".into());
                }
                if report["mode"]["share_features"] == true {
                    allowed = closure.class(bdd, &plan.features, mask).unwrap_or(allowed);
                }
                features = unit.features;
                lane = Some(unit.lane);
            }
            if bdd.minus(guard, allowed) != NO {
                return Err("guard extends past observed feature class".into());
            }
            if let Some(record) = results.get_mut(&id) {
                if record.guard.root != guard {
                    return Err("alias changed the observed guard".into());
                }
                record.revisions.push(ri);
            } else {
                results.insert(
                    id,
                    Assignment {
                        client: ci,
                        target: ti,
                        revisions: vec![ri],
                        guard: Region::new(bdd, guard),
                        local,
                        features,
                        api: serde_json::from_value(run["resolved"].clone())?,
                        status: status.into(),
                        lane,
                    },
                );
            }
        }
        if covered != support
            || regions
                != [
                    node(&world["passed"], limit)?,
                    node(&world["failed"], limit)?,
                    node(&world["unresolved"], limit)?,
                ]
        {
            return Err("incomplete project evidence".into());
        }
    }
    if !pending.is_empty() {
        return Err("incomplete project product".into());
    }
    for (i, run) in runs.iter().enumerate() {
        let traced = run["role"] == "direct"
            && run["client"]
                .as_u64()
                .is_some_and(|c| supports.contains_key(&(c as usize)));
        if traced != results.contains_key(&i)
            || (traced && run["status"] != "unknown") != run["project_unit"].is_object()
        {
            return Err("unbound project invocation".into());
        }
    }
    Ok((results, supports))
}

#[derive(Default, Serialize)]
struct Totals {
    functions: usize,
    computed: usize,
    loaded: usize,
    paired: usize,
    feature_loads: usize,
    revision_loads: usize,
    unpaired: usize,
    green_recomputed: usize,
    borrowck_computed: usize,
    expanded: usize,
    other_bodies: usize,
    truncated: usize,
}
#[derive(Serialize)]
struct Read {
    run: usize,
    previous: Option<usize>,
    #[serde(flatten)]
    record: Function,
}

fn evidence(path: &Path, filter: Option<&str>) -> Result<Value> {
    let (report, names, mut bdd) = report::load(path)?;
    if report["mode"]["trace_projects"] != true || report["mode"]["native_driver"] != true {
        return Err("record this project with --trace-projects and --driver first".into());
    }
    if report["study"]["disagreements"] != 0 || report["study"]["skipped_audits"] != 0 {
        return Err("project index withheld after missing or contradictory audits".into());
    }
    let plan: Plan = serde_json::from_value(report["family"]["plan"].clone())?;
    let (units, supports) = units(&report, &plan, &mut bdd)?;
    let root = if path.is_dir() {
        path
    } else {
        path.parent().ok_or("missing report directory")?
    }
    .join("project-owners");
    if root.is_symlink() {
        return Err("unexpected link to external function records".into());
    }
    let shared = report["mode"]["family_cache"] == true;
    let mut last: BTreeMap<Context, (usize, BTreeMap<String, String>)> = BTreeMap::new();
    let mut lanes = BTreeMap::new();
    let mut contexts = BTreeMap::new();
    let mut table: BTreeMap<(Context, String), Vec<Read>> = BTreeMap::new();
    let mut totals = Totals::default();
    let mut captured = 0usize;
    let mut paths = BTreeSet::new();
    for (&id, assignment) in &units {
        let context = (assignment.client, assignment.target);
        let previous = last.remove(&context);
        if assignment.status == "unknown" {
            continue;
        }
        let unit: Unit = serde_json::from_value(report["runs"][id]["project_unit"].clone())?;
        let scope = (context, (!shared).then_some(id));
        if *lanes.entry(scope).or_insert(unit.lane) != unit.lane
            || *contexts.entry(unit.lane).or_insert(scope) != scope
        {
            return Err("project cache partition changed".into());
        }
        if assignment.status == "fail" {
            continue;
        }
        let path = root.join(format!("{id}.tsv"));
        if path.is_symlink() || !path.is_file() || path.metadata()?.len() > 80_000_000 {
            return Err("unsupported project function table".into());
        }
        let (stats, records) = owners::parse(&fs::read_to_string(&path)?)?;
        paths.insert(path);
        if unit.summary.as_ref() != Some(&stats) || (!shared && stats.loaded != 0) {
            return Err("project summary disagrees with compiler observations".into());
        }
        totals.functions += stats.functions;
        totals.computed += stats.computed;
        totals.loaded += stats.loaded;
        totals.borrowck_computed += stats.borrowck_computed;
        totals.green_recomputed += stats.green_recomputed;
        totals.expanded += stats.expanded;
        totals.other_bodies += stats.other_bodies;
        totals.truncated += stats.truncated;
        let mut keys = BTreeMap::new();
        for (key, record) in records {
            let mut source = None;
            if record.loaded {
                if let Some((prior, hash)) = previous
                    .as_ref()
                    .and_then(|(n, index)| index.get(&key).map(|h| (*n, h)))
                {
                    if hash != &record.typeck {
                        return Err("loaded type check changed at a matched key".into());
                    }
                    totals.paired += 1;
                    source = Some(prior);
                    let a = &units[&prior];
                    totals.feature_loads += usize::from(a.features != assignment.features);
                    totals.revision_loads += usize::from(
                        report["runs"][id]["revision"] != report["runs"][prior]["revision"],
                    );
                } else {
                    totals.unpaired += 1;
                }
            }
            keys.insert(key.clone(), record.typeck.clone());
            if filter.is_some_and(|s| s != record.name && s != key) {
                continue;
            }
            captured += 1;
            if captured > 500_000 {
                return Err(
                    "more than 500000 matching reads, select a function name or key".into(),
                );
            }
            table.entry((context, key)).or_default().push(Read {
                run: id,
                previous: source,
                record,
            });
        }
        last.insert(context, (id, keys));
    }
    if root.exists() {
        for entry in fs::read_dir(root)? {
            if !paths.remove(&entry?.path()) {
                return Err("unexpected function file".into());
            }
        }
    }
    if !paths.is_empty() {
        return Err("missing function file".into());
    }
    if filter.is_some() && table.is_empty() {
        return Err("no matching function name or compiler key".into());
    }
    let mut functions = Vec::new();
    for (((ci, ti), key), reads) in table {
        let mut remaining = vec![supports[&ci]; plan.revisions.len()];
        for observation in &reads {
            let unit = &units[&observation.run];
            for &revision in &unit.revisions {
                remaining[revision] = bdd.minus(remaining[revision], unit.guard.root);
            }
        }
        let mut missing: BTreeMap<Id, Vec<usize>> = BTreeMap::new();
        for (ri, guard) in remaining.into_iter().enumerate().filter(|(_, g)| *g != NO) {
            missing.entry(guard).or_default().push(ri);
        }
        let absent=missing.into_iter().map(|(root,revisions)|json!({"revisions":revisions,"condition":Region::new(&bdd,root)})).collect::<Vec<_>>();
        functions
            .push(json!({"client":ci,"target":ti,"key":key,"reads":reads,"unobserved":absent}));
    }
    Ok(
        json!({"schema":"branchline-owners/1","features":names,"decision_nodes":bdd.nodes,
        "clients":plan.consumers.iter().map(|c|&c.id).collect::<Vec<_>>(),
        "targets":plan.targets,"revisions":plan.revisions.iter().map(|r|&r.id).collect::<Vec<_>>(),
        "toolchain":report["toolchain"],"family_cache":shared,"summary":totals,
        "audit_checks":report["counts"]["audit_checks"],"units":units,"functions":functions}),
    )
}

pub fn run(path: &Path, args: &[String]) -> Result<()> {
    let (names, as_json, output) = match args {
        [rest @ .., opt] if opt == "--json" => (rest, true, None),
        [rest @ .., opt, file] if opt == "--html" => (rest, false, Some(Path::new(file))),
        _ => (args, false, None),
    };
    if names.len() > 1 || names.first().is_some_and(|s| s.starts_with("--")) {
        return Err("usage: branchline owners REPORT [NAME|KEY] [--json | --html FILE]".into());
    }
    let data = evidence(path, names.first().map(String::as_str))?;
    if let Some(out) = output {
        return crate::web::owners(&data, out);
    }
    if as_json {
        println!("{}", serde_json::to_string_pretty(&data)?);
        return Ok(());
    }
    let s = &data["summary"];
    println!(
        "{} function observations · {} type checks executed · {} loaded by rustc",
        s["functions"], s["computed"], s["loaded"]
    );
    println!("{} matched across client feature changes · {} across revisions · {} without an adjacent source",s["feature_loads"],s["revision_loads"],s["unpaired"]);
    println!(
        "{} expansions, {} other bodies and {} over the observation limit were excluded",
        s["expanded"], s["other_bodies"], s["truncated"]
    );
    let owners = array(&data["functions"])?;
    if names.is_empty() {
        println!(
            "{} compiler keys. Pass a function name or key to inspect its guards.",
            owners.len()
        );
    }
    for entry in owners
        .iter()
        .take(if names.is_empty() { 10 } else { usize::MAX })
    {
        let reads = array(&entry["reads"])?;
        let first = &reads[0];
        println!(
            "{}  {}  {}:{}  ({} reads)",
            get_str(&entry["key"])?,
            get_str(&first["name"])?,
            get_str(&first["file"])?,
            first["line"],
            reads.len()
        );
        if names.is_empty() {
            continue;
        }
        for read in reads {
            let u = &data["units"][read["run"].to_string()];
            let versions = array(&u["revisions"])?
                .iter()
                .map(|i| get_str(&data["revisions"][index(i)?]))
                .collect::<Result<Vec<_>>>()?;
            println!(
                "  {}  {}  {}  {}",
                versions.join(","),
                get_str(&u["guard"]["when"])?,
                if read["loaded"] == true {
                    "loaded"
                } else {
                    "computed"
                },
                get_str(&read["typeck"])?
            );
        }
        for gap in array(&entry["unobserved"])? {
            let revisions = array(&gap["revisions"])?
                .iter()
                .map(|i| get_str(&data["revisions"][index(i)?]))
                .collect::<Result<Vec<_>>>()?;
            println!(
                "  {}  {}  no recorded result",
                revisions.join(","),
                get_str(&gap["condition"]["when"])?
            );
        }
    }
    Ok(())
}
