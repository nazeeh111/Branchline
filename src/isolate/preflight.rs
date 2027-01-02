//! From source directories to generated downstream callers, ordinary Cargo
//! witnesses and a proposed rollback checked against the whole discovered set.
mod dispatch;
mod downstream;
mod migration;
mod release;
mod syntax;
mod view;

use super::{options, trees, Trees};
use crate::{
    cli::check_driver,
    compiler::{Runner, Settings},
    conditional::{isolation_package, isolation_snapshot, Files},
    discover, engine, evidence,
    model::{Family, Plan},
    output::Lease,
    report, Result,
};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    env, fs,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

struct Request {
    clients: Vec<Files>,
    migrate: bool,
    fixed: Vec<String>,
    callers: Vec<String>,
    mine: bool,
    syntax: bool,
    inputs: [Files; 2],
    alternatives: Vec<Files>,
    commit: Option<String>,
    out: PathBuf,
    target: String,
    defaults: bool,
    vary: Vec<String>,
    support: String,
    forward: BTreeMap<String, String>,
    allow_script: bool,
    budget: usize,
    settings: Settings,
}

fn arguments(args: impl Iterator<Item = String>, dispatch: bool) -> Result<Request> {
    let mut args = args.peekable();
    let mut paths = vec![];
    let mut callers = vec![];
    let mut clients = vec![];
    let mut migrate = false;
    let mut mine = false;
    let mut syntax = false;
    let (mut out, mut reference, mut target) = (None, None, None);
    let (mut features, mut vary) = (vec![], vec![]);
    let mut support = String::from("true");
    let (mut defaults, mut allow_script, mut budget) = (true, false, None);
    let mut settings = Settings {
        audit: true,
        refine: false,
        max_checks: 512,
        max_witnesses: 8,
        ..Settings::default()
    };
    while let Some(opt) = args.next() {
        let mut value = || {
            args.next()
                .ok_or_else(|| format!("expected value for {opt}"))
        };
        match opt.as_str() {
            "--from" if reference.is_none() => reference = Some(value()?),
            "--out" if out.is_none() => out = Some(PathBuf::from(value()?)),
            "--target" if target.is_none() => target = Some(value()?),
            "--features" => features.extend(value()?.split(',').map(str::to_string)),
            "--vary" => vary.extend(value()?.split(',').map(str::to_string)),
            "--support" => support = value()?,
            "--no-default-features" => defaults = false,
            "--allow-build-script" => allow_script = true,
            "--caller" => {
                let code = value()?;
                if code.trim().is_empty() || code.len() > 65536 || callers.len() >= 64 {
                    return Err("supply at most 64 nonempty callers up to 64 KiB each".into());
                }
                callers.push(code);
            }
            "--downstream" => {
                if clients.len() >= 64 {
                    return Err("supply at most 64 downstream libraries".into());
                }
                let path = PathBuf::from(value()?).canonicalize()?;
                if clients.contains(&path) {
                    return Err("repeated downstream package path".into());
                }
                clients.push(path);
            }
            "--migrate" => migrate = true,
            "--discover" => mine = true,
            "--syntax" => syntax = true,
            "--max-checks" => settings.max_checks = value()?.parse()?,
            "--max-witnesses" if !dispatch => settings.max_witnesses = value()?.parse()?,
            "--trace-budget" if !dispatch && budget.is_none() => {
                budget = Some(value()?.parse::<usize>()?)
            }
            "--driver" if settings.driver.is_none() => {
                settings.driver = Some(PathBuf::from(value()?).canonicalize()?)
            }
            arg if !arg.starts_with('-') => paths.push(PathBuf::from(arg).canonicalize()?),
            other => return Err(format!("unknown or repeated preflight option {other}").into()),
        }
    }
    let projects = !clients.is_empty();
    if dispatch {
        if !projects {
            return Err("dispatch needs at least one --downstream Rust library".into());
        }
        if settings.driver.is_none() {
            settings.driver = Some(
                env::current_exe()?
                    .with_file_name("branchline-driver")
                    .canonicalize()
                    .map_err(|_| {
                        "dispatch needs --driver PATH or branchline-driver next to the CLI"
                    })?,
            );
        }
        if paths.len() > 16 {
            return Err("dispatch accepts at most 16 release trees".into());
        }
    }
    if migrate && !projects {
        return Err("--migrate needs at least one --downstream library".into());
    }
    if projects
        && (mine || syntax || !callers.is_empty() || (!dispatch && settings.driver.is_some()))
    {
        return Err("whole downstream projects use ordinary Cargo. Supply --downstream separately from --caller, --syntax, --discover and --driver".into());
    }
    let budget = budget.unwrap_or(if projects { 64 } else { 8 });
    if projects {
        settings.direct = true;
        if features.iter().chain(&vary).any(|n| n == "default") {
            return Err("use --no-default-features to disable client defaults".into());
        }
    }
    if vary.len() > 8
        || !(1..=4096).contains(&settings.max_checks)
        || !(1..=32).contains(&settings.max_witnesses)
        || budget == 0
        || budget > if projects { 4096 } else { 256 }
    {
        return Err("preflight supports up to 8 varying flags, 1–4096 comparison checks, 1–32 witnesses and 1–256 checks per caller trace or 1–4096 checks per downstream search".into());
    }
    if let Some(driver) = &settings.driver {
        check_driver(driver)?;
    }
    let fixed = features.clone();
    let mut forward = BTreeMap::new();
    for (name, expr) in features
        .into_iter()
        .map(|n| (n, String::from("true")))
        .chain(vary.iter().map(|n| (n.clone(), n.clone())))
    {
        if forward.insert(name.clone(), expr).is_some() {
            return Err(format!("repeated feature {name}").into());
        }
    }
    let snap = |path: &Path| isolation_snapshot(path, allow_script);
    // Read both inputs before reserving the output. This also supports a
    // report under the working checkout without recursively copying itself.
    let alternatives = if dispatch && paths.len() > 2 && reference.is_none() {
        let mut budget = 256 * 1024 * 1024usize;
        paths
            .drain(2..)
            .map(|p| {
                let files = snap(&p)?;
                budget = budget
                    .checked_sub(files.values().map(|v| v.len() + 256).sum())
                    .ok_or("alternative source snapshots exceed 256 MiB")?;
                Ok(files)
            })
            .collect::<Result<Vec<_>>>()?
    } else {
        vec![]
    };
    let (inputs, commit) = match paths.as_slice() {
        [before, after] if reference.is_none() => ([snap(before)?, snap(after)?], None),
        [] | [_] => {
            let root = paths.pop().unwrap_or(env::current_dir()?.canonicalize()?);
            let (saved, id) = options::from_commit(
                &root,
                reference.as_deref().unwrap_or("HEAD"),
                allow_script,
                true,
            )?;
            ([snap(&saved.0.join("before"))?, snap(&root)?], Some(id))
        }
        _ => return Err("use preflight BEFORE AFTER, or preflight [ROOT] [--from REF]".into()),
    };
    let out = out.unwrap_or_else(|| {
        PathBuf::from(".branchline").join(format!(
            "{}-{}-{}",
            if dispatch { "dispatch" } else { "preflight" },
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos()
        ))
    });
    let mut remaining = 256 * 1024 * 1024usize;
    let clients = clients
        .iter()
        .map(|p| {
            let files = snap(p)?;
            remaining = remaining
                .checked_sub(files.values().map(|b| b.len()).sum())
                .ok_or("downstream snapshots exceed 256 MiB")?;
            Ok(files)
        })
        .collect::<Result<Vec<_>>>()?;
    Ok(Request {
        migrate,
        clients,
        fixed,
        mine: !projects && (mine || syntax || callers.is_empty()),
        syntax,
        callers,
        inputs,
        alternatives,
        commit,
        out,
        target: target.unwrap_or_else(|| "host".into()),
        defaults,
        vary,
        support,
        forward,
        allow_script,
        budget,
        settings,
    })
}

struct TraceSet {
    basis: Option<Trees>,
    revert: BTreeSet<usize>,
    records: Vec<Value>,
    conflict: bool,
}

fn trace(
    out: &Path,
    req: &Request,
    w: &evidence::Witness,
    index: usize,
) -> Result<(i32, Value, Trees)> {
    let path = |p: PathBuf| {
        p.into_os_string()
            .into_string()
            .map_err(|_| "expected UTF-8 project paths")
    };
    let mut args = vec![
        path(out.join("inputs/before"))?,
        path(out.join("inputs/after"))?,
        "--items".into(),
        "--source-only".into(),
        "--direct".into(),
        "--witness".into(),
        path(out.join("check").join(&w.path))?,
        "--budget".into(),
        req.budget.to_string(),
        "--patch".into(),
        "--out".into(),
        path(out.join(format!("traces/{index:04}")))?,
    ];
    if req.allow_script {
        args.push("--allow-build-script".into());
    }
    super::investigate(options::parse(args.into_iter())?, true)
}

fn trace_witnesses(out: &Path, req: &Request, rows: &[evidence::Comparison]) -> Result<TraceSet> {
    let mut traces = TraceSet {
        basis: None,
        revert: BTreeSet::new(),
        records: vec![],
        conflict: false,
    };
    for row in rows {
        for w in &row.witnesses {
            let i = traces.records.len();
            let mut record = json!({"client":row.client,"target":row.target,"witness":w.path,
                "diagnostic":w.diagnostic,"features":w.features,"checks":0,"rollback":[]});
            match trace(out, req, w, i) {
                Ok((code, d, trees)) => {
                    traces.conflict |= code == 4;
                    record["exit"] = json!(code);
                    record["report"] = json!(format!("traces/{i:04}"));
                    record["checks"] =
                        json!(d["runs"].as_array().ok_or("missing trace checks")?.len());
                    let count = d["edits"].as_array().ok_or("missing edit list")?.len();
                    record["edits"] = json!(count);
                    record["unresolved"] = d["profiles"][0]["unresolved"].clone();
                    if let Some(patch) = d["patches"]
                        .as_array()
                        .and_then(|list| list.iter().find(|p| p["file"].is_string()))
                    {
                        if let Some(base) = &traces.basis {
                            if serde_json::to_value(&base.edits)? != d["edits"]
                                || base.original != trees.original
                            {
                                return Err(
                                    "source alignment changed between confirmed witnesses".into()
                                );
                            }
                        } else {
                            traces.basis = Some(trees);
                        }
                        let ids: Vec<usize> = serde_json::from_value(patch["edits"].clone())?;
                        if ids.is_empty() || ids.iter().any(|i| *i >= count) {
                            return Err("invalid source intervention".into());
                        }
                        traces.revert.extend(ids.iter().copied());
                        record["rollback"] = json!(ids);
                        record["changes"] = json!(ids
                            .iter()
                            .map(|&id| d["edits"][id].clone())
                            .collect::<Vec<_>>());
                        record["file"] = patch["file"].clone();
                    } else {
                        record["reason"] = json!(if d["profiles"][0]["candidate"] != "fail" {
                            "The proposed source with baseline package inputs did not reproduce the diagnostic."
                        } else {
                            "No verified rollback in the trace budget."
                        });
                    }
                }
                Err(e) => record["reason"] = json!(e.to_string()),
            }
            traces.records.push(record);
        }
    }
    Ok(traces)
}

fn assert_inputs(req: &Request, out: &Path) -> Result<()> {
    for (i, name) in ["before", "after"].into_iter().enumerate() {
        if req.inputs[i] != isolation_snapshot(&out.join("inputs").join(name), req.allow_script)? {
            return Err(format!("a build changed the private {name} snapshot").into());
        }
    }
    for (i, expected) in req.alternatives.iter().enumerate() {
        if *expected
            != isolation_snapshot(
                &out.join(format!("inputs/alt-{:02}", i + 1)),
                req.allow_script,
            )?
        {
            return Err("a build changed an alternative source tree".into());
        }
    }
    for (i, expected) in req.clients.iter().enumerate() {
        let p = out.join(downstream::input(i));
        if *expected != isolation_snapshot(&p, req.allow_script)? {
            return Err(format!("a build changed downstream snapshot {i}").into());
        }
    }
    Ok(())
}

fn minterm(flags: &[String], mask: u64) -> String {
    if flags.is_empty() {
        return "true".into();
    }
    flags
        .iter()
        .enumerate()
        .map(|(i, n)| {
            if mask & (1 << i) == 0 {
                format!("!({n})")
            } else {
                format!("({n})")
            }
        })
        .collect::<Vec<_>>()
        .join(" && ")
}

fn prepare(req: &Request, out: &Path, record: &mut Value) -> Result<Option<Family>> {
    let paths = out.join("discovery");
    let seed = out.join("seed.json");
    let support = Family::load(&seed)?;
    if !req.clients.is_empty() {
        return downstream::prepare(req, out, record, &support).map(Some);
    }
    let syntax =
        req.mine && (req.syntax || !crate::compiler::version("rustc")?.contains("-nightly"));
    let mut proposals_from_source = vec![];
    record["method"] = json!(if syntax {
        "syntax"
    } else if req.mine {
        "rustdoc"
    } else {
        "supplied"
    });
    let discovery: Value = if req.mine && !syntax {
        discover::run_with_inference(&seed, &paths, true, true)?;
        serde_json::from_slice(&fs::read(paths.join("discovery.json"))?)?
    } else {
        fs::create_dir(&paths)?;
        let (mut probes, missed) = if syntax {
            syntax::candidates(&req.inputs)
        } else {
            (vec![], vec![])
        };
        let profiles = support.bdd.count(support.support) as usize;
        let capacity = (256 / profiles).saturating_sub(req.callers.len());
        let capped = probes.len() > capacity;
        probes.truncate(capacity);
        let contexts:Vec<_>=(0..1u64<<req.vary.len())
            .filter(|&mask|syntax && support.bdd.holds(support.support,mask))
            .map(|mask|json!({"features":support.dependency_features(mask),"proposed":probes.len()}))
            .collect();
        let findings = json!({"schema":"branchline-discovery/1","requested":syntax,
            "contexts":contexts,"partial":capped || !missed.is_empty(),
            "capped":capped,"unparsed":missed,"probes":probes.len(),"unvisited_assignments":0});
        proposals_from_source = probes;
        fs::write(
            paths.join("discovery.json"),
            serde_json::to_vec_pretty(&findings)?,
        )?;
        findings
    };
    let proposals = discovery["probes"].as_u64().ok_or("no discovery count")?;
    record["discovery"] = discovery;
    assert_inputs(req, out)?;
    if proposals == 0 && req.callers.is_empty() {
        record["reason"] = json!(if record["discovery"]["partial"] == true {
            "Discovery was incomplete. Inspect discovery/discovery.json for unsupported files or tool errors."
        } else {
            "No caller proposed. No compatibility conclusion is available."
        });
        return Ok(None);
    }
    let mut plan = Plan::read(&seed)?;
    if !syntax && proposals != 0 {
        let generated = Plan::read(&paths.join("plan.json"))?;
        plan.probes = generated.probes;
        plan.consumers = generated.consumers;
    }
    // Give each caller one release decision per concrete library request.
    // Repeated bodies still intern to one generated query in the family.
    let supplied = req
        .callers
        .iter()
        .enumerate()
        .map(|(i, body)| crate::model::Probe {
            id: format!("caller-{:03}", i + 1),
            body: body.clone(),
            origin: None,
            when: "true".into(),
        });
    for probe in proposals_from_source.into_iter().chain(supplied) {
        let id = probe.id.clone();
        plan.probes.push(probe);
        for mask in 0..(1u64 << req.vary.len()) {
            if !support.bdd.holds(support.support, mask) {
                continue;
            }
            let request = minterm(&req.vary, mask);
            plan.consumers.push(crate::model::Consumer {
                id: format!("{id}-m{mask:03}"),
                probes: vec![id.clone()],
                support: request,
                source: None,
                project: None,
            });
            if plan.consumers.len() > 256 {
                return Err("preflight can check at most 256 caller configurations. Narrow --support or --vary.".into());
            }
        }
    }
    let full = out.join("plan.json");
    fs::write(&full, serde_json::to_vec_pretty(&plan)?)?;
    Ok(Some(Family::load(&full)?))
}

fn analyze(req: &Request, out: &Path, record: &mut Value) -> Result<i32> {
    let Some(mut f) = prepare(req, out, record)? else {
        return Ok(3);
    };
    let partial = record["discovery"]["partial"] == true;
    let mut runner = Runner::new(&out.join("check"), req.settings.clone())?;
    let mut study = engine::analyze(&mut f, &mut runner)?;
    engine::audit(&mut f, &mut runner, &mut study)?;
    let rows = evidence::compare(&mut f, &mut runner, &study)?;
    let result = report::save(&f, &runner, &study, &rows)?;
    assert_inputs(req, out)?;
    record["checks"] = json!(runner.cargo_checks());
    record["comparisons"] = json!(rows
        .iter()
        .map(|row| {
            let consumer=f.plan.consumers.iter().find(|c|c.id==row.client);
            let probe = consumer.and_then(|c|f.plan.probes.iter().find(|p|c.probes.contains(&p.id)));
            let primary=if req.clients.is_empty() {None} else {
                f.clients.iter().position(|c|c.id==row.client)
                    .and_then(|i|runner.runs.iter().find(|r|r.client==Some(i) && r.revision=="candidate" && r.role=="direct"))
                    .map(|r| json!({"run":r.id,"dependency":r.dependency_edge,"errors":r.diagnostics,
                        "reason":r.detail,"witness":row.witnesses.first().map(|w|&w.path),
                        "reduced":row.witnesses.first().and_then(|w|w.slice.as_ref()).map(|s|&s.call)}))
            };
            json!({"client":row.client,"target":row.target,"features":row.support.minimum,"observation":primary,
            "project":consumer.and_then(|c|c.project.as_ref()),
            "origin":probe.and_then(|p|p.origin.as_ref()),"caller":probe.map(|p| &p.body),"retained":row.retained.count,
            "regressed":row.regressed.count,"unresolved":row.unresolved.count,
            "still_failing":row.still_failing.count,"repaired":row.repaired.count})
        })
        .collect::<Vec<_>>());
    record["regressions"] = json!(rows.iter().map(|r| r.regressed.count).sum::<u64>());
    record["unresolved"] = json!(rows.iter().map(|r| r.unresolved.count).sum::<u64>());
    if result == 4 {
        record["reason"] =
            json!("The audit found conflicting observations. No combined patch was attempted.");
        return Ok(4);
    }
    let blocked =
        partial || study.skipped_audits != 0 || rows.iter().any(|r| r.unresolved.count != 0);
    if !req.clients.is_empty() && result == 1 {
        if blocked {
            record["combined"] =
                json!({"reason":"The comparison is incomplete. A combined rollback was withheld."});
        } else {
            downstream::investigate(req, out, record, &f, &runner, &rows)?;
            if req.migrate {
                assert_inputs(req, out)?;
                record["migrations"] = json!(migration::investigate(req, out, &f, &runner, &rows)?);
            }
        }
        assert_inputs(req, out)?;
        return Ok(1);
    }
    let traces = trace_witnesses(out, req, &rows)?;
    assert_inputs(req, out)?;
    record["traces"] = json!(traces.records);
    if traces.conflict {
        record["reason"] = json!("A source investigation disagreed with its controls.");
        return Ok(4);
    }
    if result == 1 {
        record["combined"] = if blocked {
            json!({"reason":"Discovery or the comparison is incomplete. A combined rollback was withheld."})
        } else if let Some(trees) = traces.basis {
            release::test(
                out,
                &f,
                &runner,
                &rows,
                &trees,
                traces.revert.into_iter().collect(),
            )?
        } else {
            json!({"reason":"No source rollback was independently verified."})
        };
        assert_inputs(req, out)?;
        return Ok(1);
    }
    Ok(if partial || !rows.iter().any(|r| r.retained.count > 0) {
        3
    } else {
        result
    })
}

pub(crate) fn run(args: impl Iterator<Item = String>, dispatch: bool) -> Result<i32> {
    let request = arguments(args, dispatch)?;
    let _lease = Lease::acquire(&request.out)?;
    let out = request.out.canonicalize()?;
    fs::create_dir(out.join("inputs"))?;
    let mut package = None;
    for (i, side) in ["before", "after"].into_iter().enumerate() {
        let path = out.join("inputs").join(side);
        trees::write(&path, &request.inputs[i])?;
        let p=isolation_package(&path,request.settings.timeout,request.allow_script)?
            .ok_or("preflight requires a trusted standalone package-root library with registry dependencies")?;
        if package.as_ref().is_some_and(|name| *name != p.name) {
            return Err("different library names in the two revisions".into());
        }
        package = Some(p.name);
    }
    let projects = !request.clients.is_empty();
    let mut support = request.support.clone();
    let mut flags = request.vary.clone();
    let mut forward = request.forward.clone();
    if projects {
        forward.clear();
        flags.extend(request.fixed.iter().cloned());
        if !request.fixed.is_empty() {
            support = format!("({support}) && {}", request.fixed.join(" && "));
        }
    }
    let mut seed: Plan = serde_json::from_value(json!({"schema":1,"package":package,
        "revisions":[{"id":"baseline","path":"inputs/before"},{"id":"candidate","path":"inputs/after"}],
        "targets":[request.target],"default_features":projects || request.defaults,"support":support,
        "features":flags,"forward":forward}))?;
    for (i, files) in request.alternatives.iter().enumerate() {
        let id = format!("alt-{:02}", i + 1);
        let path = PathBuf::from("inputs").join(&id);
        trees::write(&out.join(&path), files)?;
        let alt = isolation_package(
            &out.join(&path),
            request.settings.timeout,
            request.allow_script,
        )?
        .ok_or("expected a standalone alternative library")?;
        if alt.name != seed.package {
            return Err("alternative package name mismatch".into());
        }
        seed.revisions.push(crate::model::Revision { id, path });
    }
    seed.validate()?;
    fs::write(out.join("seed.json"), serde_json::to_vec_pretty(&seed)?)?;
    let mut record = json!({"schema":"branchline-preflight/1","version":env!("CARGO_PKG_VERSION"),
        "package":package,"revision":request.commit,"seed":seed,"allow_build_script":request.allow_script,
        "trace_budget":request.budget,"vary":request.vary,"fixed":request.fixed,
        "migrate":request.migrate,"migrations":[],"defaults":request.defaults,"automatic":request.mine,"supplied":request.callers,"checks":0,"regressions":0,"unresolved":0,"comparisons":[],"traces":[]});
    if dispatch {
        return dispatch::run(&request, &out, &mut record);
    }
    let code = analyze(&request, &out, &mut record)?;
    record["exit"] = json!(code);
    view::save(&out, &record)?;
    Ok(code)
}
