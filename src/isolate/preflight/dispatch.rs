//! Method lookup on successful ordinary Cargo projects. Compare the same
//! downstream byte locations across releases. No fingerprint grants a pass.
mod protect;
mod select;

use super::{assert_inputs, downstream, prepare, Request};
use crate::{
    compiler::{Build, CallerFeatures, Runner, Settings, Status},
    conditional::Files,
    model::{Family, Project},
    Result,
};
use serde::Serialize;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fmt::Write,
    fs,
    path::Path,
};

#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize)]
struct Site {
    file: String,
    line: usize,
    column: usize,
    method: String,
}

#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize)]
struct Call {
    form: String,
    local: bool,
    krate: String,
    path: String,
    trait_name: String,
    declaration: Option<(String, usize, usize)>,
    receiver: String,
    adjusted: String,
    output: String,
    arguments: String,
    instance: String,
    implementation: Option<(String, usize, usize)>,
}

#[derive(Serialize, Debug, Default, PartialEq, Eq)]
struct Table {
    #[serde(serialize_with = "entries")]
    calls: BTreeMap<Site, Call>,
    skipped: usize,
    duplicates: usize,
    unresolved: usize,
}

fn entries<S: serde::Serializer>(
    v: &BTreeMap<Site, Call>,
    s: S,
) -> std::result::Result<S::Ok, S::Error> {
    s.collect_seq(v.iter())
}

fn parse(text: &str, files: &Files) -> Result<Table> {
    let mut lines = text.lines();
    if !text.ends_with('\n') || lines.next() != Some("branchline-dispatch-v2") {
        return Err("missing native dispatch receipt".into());
    }
    let mut table = Table::default();
    let mut seen = 0;
    let mut ambiguous = BTreeSet::new();
    let mut complete = false;
    for line in lines {
        let v = line.split('\t').collect::<Vec<_>>();
        if complete {
            return Err("trailing dispatch rows".into());
        }
        if let ["T", n, dropped, repeated] = v.as_slice() {
            if n.parse::<usize>()? != seen {
                return Err("truncated dispatch table".into());
            }
            table.skipped += dropped.parse::<usize>()?;
            table.duplicates += repeated.parse::<usize>()?;
            complete = true;
            continue;
        }
        if v.len() != 20
            || !matches!(v[3], "dot" | "qualified" | "reference")
            || !matches!(v[5], "0" | "1")
            || v[4].is_empty()
            || v[6].is_empty()
            || v[7].is_empty()
        {
            return Err("malformed dispatch row".into());
        }
        seen += 1;
        let site = Site {
            file: v[0].into(),
            line: v[1].parse()?,
            column: v[2].parse()?,
            method: v[4].into(),
        };
        let line = files
            .get(&site.file)
            .and_then(|b| std::str::from_utf8(b).ok())
            .and_then(|s| s.lines().nth(site.line.checked_sub(1)?));
        let Some(line) = line else {
            table.skipped += 1;
            continue;
        };
        let token = line
            .chars()
            .skip(site.column.checked_sub(1).ok_or("invalid column")?)
            .take(site.method.chars().count())
            .collect::<String>();
        if token != site.method {
            table.skipped += 1;
            continue;
        }
        let decl = if v[9].is_empty() {
            None
        } else {
            Some((v[9].to_string(), v[10].parse()?, v[11].parse()?))
        };
        let call = Call {
            form: v[3].into(),
            local: v[5] == "1",
            krate: v[6].into(),
            path: v[7].into(),
            trait_name: v[8].into(),
            declaration: decl,
            receiver: v[12].into(),
            adjusted: v[13].into(),
            output: v[14].into(),
            arguments: v[15].into(),
            instance: v[16].into(),
            implementation: if v[17].is_empty() {
                None
            } else {
                Some((v[17].to_string(), v[18].parse()?, v[19].parse()?))
            },
        };
        if table.calls.insert(site.clone(), call).is_some() {
            ambiguous.insert(site);
        }
    }
    if !complete {
        return Err("incomplete dispatch trace".into());
    }
    for site in ambiguous {
        table.calls.remove(&site);
        table.duplicates += 1;
    }
    table.unresolved = table
        .calls
        .values()
        .filter(|c| c.instance.is_empty())
        .count();
    Ok(table)
}

#[derive(Serialize)]
struct Cell {
    client: usize,
    package: usize,
    release: usize,
    mask: u64,
    flags: Vec<String>,
    phase: &'static str,
    stock: Option<usize>,
    traced: Option<usize>,
    lock: Option<String>,
    methods: Option<Table>,
    reason: Option<String>,
}

impl Cell {
    fn gap(mut self, reason: &str) -> Self {
        self.reason = Some(reason.into());
        self
    }
    fn complete(&self) -> bool {
        self.methods
            .as_ref()
            .is_some_and(|t| t.skipped == 0 && t.duplicates == 0 && t.unresolved == 0)
    }
}

struct Experiment<'a> {
    req: &'a Request,
    out: &'a Path,
    f: Family,
    checks: Runner,
}

impl Experiment<'_> {
    fn cell(
        &mut self,
        client: usize,
        release: usize,
        phase: &'static str,
        custom: Option<(&Path, &Files)>,
        lock: Option<&str>,
    ) -> Result<Cell> {
        let f = &self.f;
        let path = &f.plan.consumers[client]
            .project
            .as_ref()
            .ok_or("expected project")?
            .path;
        let package = (0..self.req.clients.len())
            .find(|i| downstream::input(*i) == *path)
            .ok_or("project path changed")?;
        let original = f.clients[client].project.as_ref().unwrap();
        let (root, files) = custom.unwrap_or((&original.path, &self.req.clients[package]));
        let project = Project {
            path: root.to_owned(),
            ..original.clone()
        };
        let mask = f
            .bdd
            .minimum(f.clients[client].support)
            .ok_or("empty downstream mask")?;
        let flags = f.bdd.features(mask);
        self.checks.fixed_caller = Some(CallerFeatures {
            declared: f.plan.features.clone(),
            active: flags.clone(),
        });
        let mut cell = Cell {
            client,
            package,
            release,
            mask,
            flags,
            phase,
            stock: None,
            traced: None,
            lock: None,
            methods: None,
            reason: None,
        };
        if self.checks.left() == 0 {
            return Ok(cell.gap("check budget exhausted"));
        }
        let mut plain = Build::new(release, 0, mask, vec![], "dispatch-control");
        plain.project = Some(&project);
        plain.client = Some(client);
        plain.package = Some(&f.paths[release]);
        plain.frozen_lock = lock.map(str::as_bytes);
        let id = self.checks.check(f, plain)?.ok_or("missing control")?;
        cell.stock = Some(id);
        let context = self.checks.dispatch_context(id, root, &f.paths[release]);
        self.checks.discard_dispatch_target(id)?;
        if self.req.allow_script {
            assert_inputs(self.req, self.out)?;
            if crate::conditional::isolation_snapshot(root, true)? != *files {
                return Err("build modified the client".into());
            }
        }
        let r = &self.checks.runs[id];
        if r.status != Status::Pass {
            let why = r
                .detail
                .as_deref()
                .unwrap_or("the ordinary downstream library failed to compile");
            return Ok(cell.gap(why));
        }
        let pinned = String::from_utf8(self.checks.lock(id)?)?;
        if lock.is_some_and(|s| s != pinned) {
            return Ok(cell.gap("dependency lock changed"));
        }
        cell.lock = Some(pinned);
        let mut trace = Build::new(release, 0, mask, vec![], "dispatch");
        trace.client = Some(client);
        trace.package = Some(&f.paths[release]);
        trace.project = Some(&project);
        trace.lock_from = Some(id);
        let Some(native) = self.checks.check(f, trace)? else {
            return Ok(cell.gap("no budget for the native control"));
        };
        cell.traced = Some(native);
        let instrumented = self
            .checks
            .dispatch_context(native, root, &f.paths[release]);
        self.checks.discard_dispatch_target(native)?;
        let base = &self.checks.runs[id];
        let observed = &self.checks.runs[native];
        if observed.status != Status::Pass
            || observed.project_unit.is_none()
            || !observed.wrapper
            || !self.checks.same_lock(id, native)
            || observed.resolved != base.resolved
            || base.dependency_edge.is_none()
            || base.dependency_edge != observed.dependency_edge
        {
            return Ok(cell.gap(
                observed
                    .detail
                    .as_deref()
                    .unwrap_or("native and ordinary Cargo disagree"),
            ));
        }
        match (context, instrumented) {
            (Ok(a), Ok(b)) if a == b => {}
            (Err(e), _) | (_, Err(e)) => {
                return Ok(cell.gap(&format!("cannot confirm Cargo inputs: {e}")))
            }
            _ => {
                return Ok(cell.gap(
                    "ordinary and native artifacts, tracked environment, features or build script outputs disagree",
                ))
            }
        }
        let raw = match self.checks.dispatch_receipt(native) {
            Ok(raw) => raw,
            Err(_) => {
                return Ok(
                    cell.gap("driver lacks dispatch observations. Rebuild the pinned driver.")
                )
            }
        };
        let methods = parse(&raw, files)?;
        fs::write(self.out.join(format!("receipts/{native}.tsv")), raw)?;
        if methods.duplicates > 0 || methods.skipped > 0 {
            cell.reason = Some(
                "some method sites were expanded, ambiguous or outside the source snapshot".into(),
            )
        }
        if methods.unresolved > 0 {
            cell.reason = Some("incomplete selection. At least one call has no concrete item instance (generic, virtual, intrinsic or unlocated)".into());
        }
        cell.methods = Some(methods);
        Ok(cell)
    }
}

#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
struct Change {
    package: usize,
    release: usize,
    site: Site,
    before: Call,
    after: Call,
}

fn classify(a: &Call, b: &Call) -> Option<&'static str> {
    if (a.local, &a.krate, &a.path, &a.trait_name, &a.declaration)
        != (b.local, &b.krate, &b.path, &b.trait_name, &b.declaration)
    {
        Some(
            if a.local && !a.trait_name.is_empty() && !b.local && b.trait_name.is_empty() {
                "shadow"
            } else {
                "destination"
            },
        )
    } else if a.arguments != b.arguments
        || (a.instance != b.instance || a.implementation != b.implementation)
            && !a.instance.is_empty()
            && !b.instance.is_empty()
    {
        Some("instance")
    } else if a.adjusted != b.adjusted || a.receiver != b.receiver {
        Some("receiver")
    } else if a.output != b.output {
        Some("result")
    } else {
        None
    }
}

fn differences(cells: &[Cell]) -> (BTreeMap<Change, Vec<usize>>, usize, usize) {
    let mut changes = BTreeMap::new();
    let mut paired = 0;
    let mut unpaired = 0;
    for now in cells.iter().filter(|n| n.release != 0) {
        let old = cells
            .iter()
            .find(|b| b.client == now.client && b.release == 0)
            .unwrap();
        let (Some(a), Some(b)) = (&old.methods, &now.methods) else {
            continue;
        };
        for (site, pre) in &a.calls {
            let Some(post) = b.calls.get(site).filter(|p| p.form == pre.form) else {
                unpaired += 1;
                continue;
            };
            paired += 1;
            if classify(pre, post).is_some() {
                changes
                    .entry(Change {
                        package: now.package,
                        release: now.release,
                        site: site.clone(),
                        before: pre.clone(),
                        after: post.clone(),
                    })
                    .or_insert_with(Vec::new)
                    .push(now.client);
            }
        }
        unpaired += b
            .calls
            .iter()
            .filter(|(s, _)| !a.calls.contains_key(s))
            .count();
    }
    (changes, paired, unpaired)
}

fn summarize(f: &mut Family, changes: &BTreeMap<Change, Vec<usize>>, req: &Request) -> Vec<Value> {
    let mut result = vec![];
    for (change, clients) in changes {
        let mut selected = crate::guard::NO;
        let mut domain = crate::guard::NO;
        for (i, c) in f.plan.consumers.iter().enumerate() {
            if c.project.as_ref().unwrap().path == downstream::input(change.package) {
                domain = f.bdd.or(domain, f.clients[i].support);
                if clients.contains(&i) {
                    selected = f.bdd.or(selected, f.clients[i].support)
                }
            }
        }
        let condition = f.bdd.within(selected, domain);
        let flags = f.bdd.minimum(selected).map(|m| f.bdd.features(m));
        let code = std::str::from_utf8(&req.clients[change.package][&change.site.file])
            .unwrap()
            .lines()
            .nth(change.site.line - 1)
            .unwrap()
            .trim()
            .to_string();
        let mut guard = f.bdd.expression(condition);
        if guard.contains('@') {
            guard = clients
                .iter()
                .map(|&i| format!("({})", f.plan.consumers[i].support))
                .collect::<Vec<_>>()
                .join(" || ");
        }
        result.push(json!({"package":change.package,"release":change.release,"site":change.site,
            "before":change.before,"after":change.after,"kind":classify(&change.before,&change.after),
            "guard":guard,"minimum":flags,"clients":clients,"code":code}));
    }
    result
}

fn selection(call: &Value) -> String {
    let path = call["path"].as_str().unwrap();
    let instance = call["instance"].as_str().unwrap();
    let args = call["arguments"].as_str().unwrap();
    let result = if instance.is_empty() { path } else { instance };
    if args.is_empty() {
        result.into()
    } else {
        format!("{result} [{args}]")
    }
}

pub(super) fn run(req: &Request, out: &Path, data: &mut Value) -> Result<i32> {
    let f = prepare(req, out, data)?.ok_or("dispatch requires clients")?;
    let settings = Settings {
        isolate: true,
        trace_projects: true,
        ..req.settings.clone()
    };
    let checks = Runner::new(&out.join("compiler"), settings)?;
    let mut exp = Experiment {
        f,
        req,
        out,
        checks,
    };
    fs::create_dir(out.join("receipts"))?;
    let mut cells = vec![];
    // Always give all requested builds an ordinary control. Every lookup
    // comparison refers back to a single shared baseline for this client.
    for release in 0..exp.f.plan.revisions.len() {
        for i in 0..exp.f.clients.len() {
            cells.push(exp.cell(i, release, "original", None, None)?);
        }
    }
    assert_inputs(req, out)?;
    let (changes, paired, unpaired) = differences(&cells);
    let events = summarize(&mut exp.f, &changes, req);
    let patches = if req.migrate {
        protect::patches(&mut exp, &cells, &changes)?
    } else {
        vec![]
    };
    let suite = select::select(&cells, exp.f.clients.len());
    let unknown = cells.iter().filter(|c| !c.complete()).count();
    let code = if !events.is_empty() {
        1
    } else if unknown > 0 || paired == 0 || unpaired != 0 {
        3
    } else {
        0
    };
    let mut md=format!("# {} · Method selection\n\nRelease builds {} · Paired calls {} · Changes {} · Incomplete builds {} · Unpaired calls {}\n\n",exp.f.plan.package,cells.len(),paired,events.len(),unknown,unpaired);
    for e in &events {
        writeln!(
            md,
            "- {} · {}:{} · {} → {} · when {}",
            exp.f.plan.revisions[e["release"].as_u64().unwrap() as usize].id,
            e["site"]["file"].as_str().unwrap(),
            e["site"]["line"],
            selection(&e["before"]),
            selection(&e["after"]),
            e["guard"].as_str().unwrap()
        )?;
    }
    let chosen = suite["selected"].as_array().unwrap();
    if !chosen.is_empty() {
        writeln!(
            md,
            "\n{} set distinguishing all witnessed revision pairs",
            if suite["minimum"] == true {
                "Minimum"
            } else {
                "Selected"
            }
        )?;
        for id in chosen {
            let i = id.as_u64().unwrap() as usize;
            writeln!(md, "- {}", exp.f.plan.consumers[i].id)?;
        }
    }
    for patch in &patches {
        writeln!(
            md,
            "\nClient {} · {}",
            patch["package"],
            patch["file"]
                .as_str()
                .or_else(|| patch["reason"].as_str())
                .unwrap_or("unresolved")
        )?;
    }
    let report = json!({"schema":"branchline-dispatch/1","version":env!("CARGO_PKG_VERSION"),
        "plan":exp.f.plan,"projects":data["discovery"]["projects"],"before_commit":req.commit,
        "rustc":exp.checks.rustc_version,"cargo":exp.checks.pinned_cargo,
        "suite":suite,"migrate":req.migrate,"patches":patches,"allow_build_script":req.allow_script,"vary":req.vary,"fixed":req.fixed,"defaults":req.defaults,
        "budget":req.settings.max_checks,"runs":exp.checks.runs,"cells":cells,"changes":events,
        "paired":paired,"unpaired":unpaired,"incomplete":unknown,"exit":code});
    fs::write(out.join("summary.md"), &md)?;
    fs::write(
        out.join("dispatch.json"),
        serde_json::to_vec_pretty(&report)?,
    )?;
    fs::write(out.join("index.html"), crate::web::render(&report)?)?;
    println!("{md}\n{}", out.join("index.html").display());
    Ok(code)
}
