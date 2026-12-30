use crate::{
    compiler::{version, Runner, Status},
    engine::Study,
    evidence::{Comparison, Region},
    guard::Id,
    model::Family,
    Result,
};
use serde_json::{json, Value};
use std::{fmt::Write, fs, path::Path};

pub fn plan(f: &Family) -> Value {
    let clients: Vec<_> = f
        .clients
        .iter()
        .map(|c| {
            json!({
                "id":c.id, "support":Region::new(&f.bdd,c.support),
                "needs_direct":Region::new(&f.bdd,c.unsafe_region),
                "demands":c.demands, "source":c.source.is_some(), "source_partition":c.source_partition,"project":c.project.is_some()
            })
        })
        .collect();
    json!({
        "plan":f.plan, "queries":f.queries, "clients":clients, "forward":f.forward,
        "decision_nodes":f.bdd.nodes, "supported":Region::new(&f.bdd,f.support)
    })
}

fn summary(f: &Family, runner: &Runner, study: &Study, rows: &[Comparison]) -> Result<String> {
    let mut out=format!("# Branchline · {}\n\nBaseline `{}`. Each row partitions the supported feature assignments for one consumer and target.\n\n",
        f.plan.package,f.plan.revisions[0].id);
    out.push_str("| Candidate | Consumer | Target | Retained | Regressed | Repaired | Failing on both | Unresolved |\n|---|---|---|---:|---:|---:|---:|---:|\n");
    for row in rows {
        writeln!(
            &mut out,
            "| {} | {} | {} | {} | {} | {} | {} | {} |",
            row.candidate,
            row.client,
            row.target,
            row.retained.count,
            row.regressed.count,
            row.repaired.count,
            row.still_failing.count,
            row.unresolved.count
        )?;
    }
    for row in rows {
        if row.witnesses.is_empty() && row.unresolved.count == 0 && row.observation.is_none() {
            continue;
        }
        writeln!(
            &mut out,
            "\n## {} / {} / {}\n",
            row.candidate, row.client, row.target
        )?;
        if let Some(data) = &row.observation {
            writeln!(&mut out, "Among retained assignments, {} had comparable method results and {} had none. {} showed a change in result category. Both original builds passed.\n",
                data.paired.count, data.without_pair.count, data.changed.count)?;
            for delta in &data.differences {
                writeln!(
                    &mut out,
                    "- `{}` changed from `{}` to `{}` under `{}`.",
                    delta.site.name, delta.site.shape, delta.now, delta.condition.when
                )?;
                if let Some(case) = &delta.example {
                    writeln!(&mut out,"  - [Generated client]({}/README.md) requires the earlier category. Its candidate failed with `E0308`.",case.path)?;
                } else if let Some(note) = &delta.note {
                    writeln!(&mut out, "  - {note}.")?;
                }
            }
        }
        for w in &row.witnesses {
            writeln!(
                &mut out,
                "- `{}` under `{}` · [{} {}]({}/README.md)",
                w.diagnostic.code,
                w.condition.when,
                w.condition.count,
                if w.condition.count == 1 {
                    "assignment"
                } else {
                    "assignments"
                },
                w.path
            )?;
            if let Some(repair) = &w.repair {
                writeln!(&mut out, "  - [Downstream patch]({}) compiled for the witness on both releases. Review before applying.",repair.patch)?;
            }
            if let Some(proof) = &w.feature_repair {
                let r = &proof.request;
                let names = r
                    .features
                    .iter()
                    .map(|name| format!("`{}/{name}`", r.package))
                    .collect::<Vec<_>>()
                    .join(", ");
                writeln!(&mut out,"  - [Explicit feature request]({}/README.md#verified-feature-request) for {names} on `{}` compiled on both releases. Removing the request reproduced this failure.",w.path,r.version)?;
            }
            for cause in &w.causes {
                if cause.verified {
                    writeln!(
                        &mut out,
                        "  - Verified by intervention at {} lines {}–{} ({})",
                        cause.file, cause.first, cause.last, cause.edit
                    )?;
                    if let Some(group) = &cause.impl_set {
                        for site in &group.sites {
                            let result = if site.retained.is_some() {
                                "restoring only this impl reproduced the client error"
                            } else {
                                "included in the joint edit"
                            };
                            writeln!(
                                &mut out,
                                "    - Lines {}–{} · `{}` · {}",
                                site.first, site.last, site.key, result
                            )?;
                        }
                    }
                    if let Some(rename) = &cause.rename {
                        for site in &rename.calls {
                            writeln!(
                                &mut out,
                                "    - Updated internal call in {} at line {}",
                                site.file.display(),
                                site.line
                            )?;
                        }
                    }
                }
            }
        }
        if row.unresolved.count > 0 {
            writeln!(
                &mut out,
                "- Unresolved under `{}`. {} assignments lack a confirmed paired replay.",
                row.unresolved.when, row.unconfirmed.count
            )?;
        }
    }
    writeln!(&mut out,"\n## Evidence\n\n{} checks including reduction and replay. {} independent audit checks, {} disagreements, {} skipped audits. Query guard IDs refer to `report.json`. The `@n` notation abbreviates long expressions.\n",
        runner.runs.len(),study.audit.len(),study.disagreements,study.skipped_audits)?;
    if let Some(v) = &study.revisions {
        writeln!(out,"\n**Observed revision reuse** · {} successful input traces · {} query or empty-carrier reuses · {} excluded revisions. The membership lists and first invalidating paths are in `study.revisions`.\n",v.observations.len(),v.reused,v.excluded.len())?;
    }
    let mut details = std::collections::BTreeSet::new();
    for w in &study.worlds {
        for fact in &w.facts {
            if let Some(reason) = &fact.reason {
                details.insert(reason.lines().next().unwrap_or("").to_owned());
            }
        }
    }
    if !details.is_empty() {
        out.push_str("### Reasons for incomplete checks\n\n");
        for reason in details.iter().take(20) {
            // Keep generated diagnostic text inside a safe indented code block.
            writeln!(&mut out, "    {reason}")?;
        }
    }
    out.push_str("\nA retained result concerns only the declared consumer, compiler environment and `cargo check --lib`. It says nothing about linking, runtime behavior or unmodeled downstream code.\n");
    Ok(out)
}

fn sarif(f: &Family, rows: &[Comparison]) -> Value {
    let mut issues = vec![];
    for row in rows {
        for w in &row.witnesses {
            let d = &w.diagnostic;
            let mut result = json!({
                "ruleId":"branchline.break","level":"error",
                "message":{"text":format!("{} → {} on {} breaks {} when {}. {}: {}",f.plan.revisions[0].id,row.candidate,row.target,row.client,w.condition.when,d.code,d.message)},
                "properties":{"condition":w.condition.root,"query":w.query,"code":d.code,
                    "diagnosticFile":d.file,"line":d.line,"column":d.column}
            });
            if let Some(repair) = &w.repair {
                result["properties"]["repairPatch"] = json!(repair.patch);
                result["properties"]["repairWitnessFeatures"] = json!(w.features);
            }
            if let Some(proof) = &w.feature_repair {
                result["properties"]["featureRequest"] = json!(&proof.request);
                result["properties"]["repairWitnessFeatures"] = json!(w.features);
            }
            // A whole project can point outside the report. Never attribute
            // a downstream diagnostic to the generated dependency harness.
            if f.clients
                .iter()
                .any(|c| c.id == row.client && c.project.is_none() && c.source.is_none())
                && d.file == "lib.rs"
            {
                result["locations"] = json!([{"physicalLocation":{
                    "artifactLocation":{"uri":format!("{}/after/src/lib.rs",w.path)},
                    "region":{"startLine":d.line.max(1),"startColumn":d.column.max(1)}
                }}]);
            }
            issues.push(result);
        }
        if row.unresolved.count > 0 {
            issues.push(json!({"ruleId":"branchline.unresolved","level":"warning",
                "message":{"text":format!("{} / {} / {}: {} assignments unresolved under {}",row.candidate,row.client,row.target,row.unresolved.count,row.unresolved.when)}}));
        }
    }
    json!({"version":"2.1.0","$schema":"https://json.schemastore.org/sarif-2.1.0.json",
        "runs":[{"tool":{"driver":{"name":"Branchline","version":env!("CARGO_PKG_VERSION"),
            "rules":[{"id":"branchline.break","shortDescription":{"text":"Downstream build regression"}},
                     {"id":"branchline.unresolved","shortDescription":{"text":"Incomplete comparison"}}]}},
            "results":issues}]})
}

pub fn save(f: &Family, runner: &Runner, study: &Study, rows: &[Comparison]) -> Result<i32> {
    let mut known = 0u128;
    let mut direct = 0u128;
    let mut total = 0u128;
    for w in &study.worlds {
        total += f.bdd.count(w.support) as u128;
        known += (f.bdd.count(w.passed) + f.bdd.count(w.failed)) as u128;
        direct += w
            .facts
            .iter()
            .filter(|x| {
                matches!(x.kind, "direct" | "features" | "source") && x.status != Status::Unknown
            })
            .count() as u128;
    }
    let regressions = rows.iter().map(|r| r.regressed.count as u128).sum::<u128>();
    let unresolved = rows
        .iter()
        .map(|r| r.unresolved.count as u128)
        .sum::<u128>();
    let exit = if study.disagreements > 0 {
        4
    } else if regressions > 0 {
        1
    } else if unresolved > 0 || study.skipped_audits > 0 || known == 0 {
        3
    } else {
        0
    };
    let ctrl = &runner.settings;
    let path_from_report = |p: &Path| crate::project::relative(&runner.out, p);
    let revisions: Vec<_> = f.paths.iter().map(|p| path_from_report(p)).collect();
    let clients: Vec<_> = f
        .clients
        .iter()
        .map(|c| {
            json!({
                "source": c.source.as_deref().map(path_from_report),
                "project": c.project.as_ref().map(|p| path_from_report(&p.path)),
            })
        })
        .collect();
    let cargo_incremental = match std::env::var("CARGO_INCREMENTAL").as_deref() {
        Ok("0") => Some(false),
        Ok("1") => Some(true),
        _ => None,
    };
    let report = json!({
        "inputs":{"revisions":revisions,"clients":clients},
        "schema":"branchline/1","evidence_version":2,"version":env!("CARGO_PKG_VERSION"),"exit":exit,
        "toolchain":{"rustc":runner.rustc_version,"cargo":version("cargo")?},
        "mode":{"reduction_ranges":true,"cargo_incremental":cargo_incremental,"share_features":ctrl.share_features,"share_revisions":ctrl.share_revisions,"native_driver":ctrl.driver.is_some(),"observe_types":ctrl.observe_types,"direct":ctrl.direct,"audit":ctrl.audit,"profile_queries":ctrl.query_profile,"trace_queries":ctrl.trace_queries,"trace_projects":ctrl.trace_projects,"locality":ctrl.locality,"refine":ctrl.refine,"incremental":ctrl.incremental,"family_cache":ctrl.family_cache,"attribute":ctrl.attribute,"repair":ctrl.repair,"online":ctrl.online,
            "max_checks":ctrl.max_checks,"max_direct":ctrl.max_direct,"max_contexts":ctrl.max_contexts,
            "max_witnesses":ctrl.max_witnesses,"max_reductions":ctrl.max_reductions,"timeout_seconds":ctrl.timeout},
        "family":plan(f),"study":study,"comparisons":rows,"runs":runner.runs,
        "counts":{"builds":total,"classified":known,"direct":direct,"projected":known-direct,
            "unknown_builds":total-known,"regressions":regressions,"unresolved_comparisons":unresolved,
            "cargo_checks":runner.cargo_checks(),"rustc_refinements":runner.runs.len()-runner.cargo_checks(),"audit_checks":study.audit.len()}
    });
    fs::write(
        runner.out.join("summary.md"),
        summary(f, runner, study, rows)?,
    )?;
    fs::write(
        runner.out.join("branchline.sarif"),
        serde_json::to_vec_pretty(&sarif(f, rows))?,
    )?;
    fs::write(runner.out.join("report.html"), crate::web::render(&report)?)?;
    // Publish report.json last. An interrupted output directory is never reused.
    let staged = runner.out.join(".report.pending");
    fs::write(&staged, serde_json::to_vec_pretty(&report)?)?;
    fs::rename(staged, runner.out.join("report.json"))?;
    for row in rows {
        println!(
            "{} → {}  {} [{}]  {}/{} regressed, {} unresolved",
            f.plan.revisions[0].id,
            row.candidate,
            row.client,
            row.target,
            row.regressed.count,
            row.support.count,
            row.unresolved.count
        );
        if let Some(data) = &row.observation {
            println!("  Method results changed on {} retained assignments. {} had no comparable observation.", data.changed.count,data.without_pair.count);
        }
        if row.regressed.count > 0 {
            println!("  Within support: {}", row.within_support);
        }
        for w in &row.witnesses {
            println!("  {}  {}", w.diagnostic.code, w.path);
        }
    }
    println!(
        "{known}/{total} builds classified · {} checks · {} audit disagreements\n{}",
        runner.runs.len(),
        study.disagreements,
        runner.out.join("report.json").display()
    );
    Ok(exit)
}

pub(crate) fn load(path: &Path) -> Result<(Value, Vec<String>, crate::guard::Bdd)> {
    let path = if path.is_dir() {
        path.join("report.json")
    } else {
        path.to_owned()
    };
    let v: Value = serde_json::from_slice(&fs::read(path)?)?;
    if v["schema"] != "branchline/1" {
        return Err("unsupported report format".into());
    }
    let family = &v["family"];
    let names: Vec<String> = serde_json::from_value(family["plan"]["features"].clone())?;
    let nodes: Vec<crate::guard::Node> = serde_json::from_value(family["decision_nodes"].clone())?;
    if names.len() > 48 {
        return Err("too many features".into());
    }
    let mut diagram = crate::guard::Bdd::new(&names);
    for (i, node) in nodes.iter().enumerate() {
        let valid = |child: usize| child < 2 || (child < i + 2 && nodes[child - 2].var > node.var);
        if node.var >= names.len()
            || !valid(node.off)
            || !valid(node.on)
            || diagram.mk(node.var, node.off, node.on) != i + 2
        {
            return Err("invalid guard table".into());
        }
    }
    Ok((v, names, diagram))
}

pub fn explain(
    path: &Path,
    candidate: &str,
    consumer: &str,
    target: &str,
    enabled: &[String],
) -> Result<()> {
    let (v, names, diagram) = load(path)?;
    let limit = diagram.nodes.len() + 2;
    if enabled.iter().any(|n| !names.contains(n)) {
        return Err("undeclared feature".into());
    }
    let mask = names
        .iter()
        .enumerate()
        .filter(|(_, n)| enabled.contains(n))
        .fold(0u64, |m, (i, _)| m | (1u64 << i));
    let holds = |root: &Value| -> Result<bool> {
        let id = serde_json::from_value::<Id>(root.clone())?;
        if id >= limit {
            return Err("invalid root".into());
        }
        Ok(diagram.holds(id, mask))
    };
    let row = v["comparisons"]
        .as_array()
        .ok_or("missing comparisons")?
        .iter()
        .find(|r| r["candidate"] == candidate && r["client"] == consumer && r["target"] == target)
        .ok_or("no comparison for this revision, consumer and target")?;
    if !holds(&row["support"]["root"])? {
        println!("outside declared support");
        return Ok(());
    }
    for key in [
        "retained",
        "regressed",
        "repaired",
        "still_failing",
        "unresolved",
    ] {
        if holds(&row[key]["root"])? {
            let rule = if key == "regressed" {
                row["within_support"].as_str()
            } else {
                None
            };
            println!(
                "{key} within support when {}",
                rule.or_else(|| row[key]["when"].as_str())
                    .ok_or("missing rule")?
            );
        }
    }
    if let Some(changes) = row["observation"]["differences"].as_array() {
        for change in changes {
            if holds(&change["condition"]["root"])? {
                println!(
                    "Both passed. {} result changed from {} to {}.",
                    change["site"]["name"], change["site"]["shape"], change["now"]
                );
                if let Some(path) = change["example"]["path"].as_str() {
                    println!(
                        "Extra client requiring the earlier result failed with E0308 in {path}"
                    );
                }
            }
        }
    }
    if !holds(&row["retained"]["root"])? {
        let goal = serde_json::from_value::<Id>(row["retained"]["root"].clone())?;
        if let Some(safe) = diagram.closest(goal, mask) {
            let swaps: Vec<_> = names
                .iter()
                .enumerate()
                .filter(|(i, _)| (mask ^ safe) & (1 << i) != 0)
                .map(|(i, name)| format!("{}{name}", if safe & (1 << i) == 0 { "-" } else { "+" }))
                .collect();
            println!("Nearest retained assignment: {}", swaps.join(" "));
        }
    }
    for w in row["witnesses"].as_array().ok_or("missing witnesses")? {
        if holds(&w["condition"]["root"])? {
            println!(
                "{} {}  {}",
                w["diagnostic"]["code"], w["diagnostic"]["message"], w["path"]
            );
            if let Some(request) = w["feature_repair"]["request"].as_object() {
                println!("Requested {} features {} on {} for the witness with {}. Both releases compiled.",
                    request["package"].as_str().unwrap_or("?"),
                    request.get("features").or_else(||request.get("feature")).unwrap_or(&Value::Null),
                    request["version"].as_str().unwrap_or("?"),
                    w["features"]);
            }
            if let Some(patch) = w["repair"]["patch"].as_str() {
                println!(
                    "Candidate patch for witness feature set {} in {}",
                    w["features"], patch
                );
            }
        }
    }
    Ok(())
}
