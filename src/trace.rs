//! Inspect the actual retained dependency graph without running Cargo.
//! A graph is identified by its batch. Keys alone are not cross-session proof.
use crate::{
    compiler::{
        graph::{Graph, Summary},
        native::Demand,
    },
    guard::{Bdd, Id, NO, YES},
    report, Result,
};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::File,
    io::BufReader,
    path::Path,
};

fn demands(family: &Value, run: &Value, bdd: &mut Bdd, limit: usize) -> Result<Vec<Demand>> {
    let root = |v: &Value| -> Result<Id> {
        let i: Id = serde_json::from_value(v.clone())?;
        if i >= limit {
            return Err("guard outside saved decision table".into());
        }
        Ok(i)
    };
    let mut requested: BTreeSet<String> = serde_json::from_value(run["requested"].clone())?;
    let mut context = YES;
    for (name, node) in family["forward"]
        .as_object()
        .ok_or("missing Cargo forwarding")?
    {
        let mut condition = root(node)?;
        if !requested.remove(name) {
            condition = bdd.not(condition);
        }
        context = bdd.and(context, condition);
    }
    if !requested.is_empty() {
        return Err("unrecognized Cargo request".into());
    }
    let items: Vec<usize> = serde_json::from_value(run["items"].clone())?;
    if items.windows(2).any(|v| v[0] >= v[1]) {
        return Err("invalid batch ordering".into());
    }
    let mut expected = vec![];
    for (client, c) in family["clients"]
        .as_array()
        .ok_or("no consumer index")?
        .iter()
        .enumerate()
    {
        let scope = bdd.and(context, root(&c["support"]["root"])?);
        let eligible = bdd.minus(scope, root(&c["needs_direct"]["root"])?);
        for &query in &items {
            let Some(node) = c["demands"].get(query.to_string()) else {
                continue;
            };
            let guard = bdd.and(eligible, root(node)?);
            if guard != NO {
                expected.push(Demand {
                    query,
                    client,
                    guard,
                });
            }
        }
    }
    let reads: Vec<Demand> = serde_json::from_value(run["compiler_reads"].clone())?;
    let owners = reads.iter().map(|r| r.query).collect::<BTreeSet<_>>();
    if reads != expected
        || owners.iter().copied().ne(items)
        || reads.iter().any(|d| d.guard >= limit)
    {
        return Err("compiler reads do not match the guarded workload".into());
    }
    Ok(reads)
}

fn usage(family: &Value, reads: &[Demand], group: &[usize], bdd: &mut Bdd) -> Vec<Value> {
    let mut users = BTreeMap::new();
    for &index in group {
        let d = reads[index];
        let (set, sources) = users.entry(d.client).or_insert((NO, vec![]));
        *set = bdd.or(*set, d.guard);
        sources.push(json!({"item":d.query,"root":d.guard}));
    }
    users
        .into_iter()
        .map(|(client, (set, sources))| {
            json!({
                "client":family["clients"][client]["id"],"count":bdd.count(set),
                "minimum":bdd.minimum(set).map(|m|bdd.features(m)),
                "when":bdd.expression(set),"source_guards":sources
            })
        })
        .collect()
}

fn inspect(path: &Path, which: Option<usize>, selected: Option<usize>) -> Result<Value> {
    let (v, _, mut bdd) = report::load(path)?;
    let limit = bdd.nodes.len() + 2;
    let family = &v["family"];
    if ["trace_queries", "native_driver", "incremental"]
        .iter()
        .any(|k| v["mode"][k] != true)
    {
        return Err("this report has no compiler graph, use --trace-queries with --driver and --incremental".into());
    }
    let base = if path.is_dir() {
        path
    } else {
        path.parent().ok_or("no report directory")?
    };
    let mut batches = vec![];
    for (i, r) in v["runs"]
        .as_array()
        .ok_or("missing runs")?
        .iter()
        .enumerate()
    {
        if r["id"] != i {
            return Err("incorrect run order".into());
        }
        let eligible = r["role"] == "batch" && r["status"] == "pass";
        if eligible != r.get("query_graph").is_some() {
            return Err("missing or unexpected graph evidence".into());
        }
        if !eligible || which.is_some_and(|n| i != n) {
            continue;
        }
        let reads = demands(family, r, &mut bdd, limit)?;
        let src = File::open(base.join("query-graphs").join(format!("{i}.json")))?;
        let mut graph: Graph = serde_json::from_reader(BufReader::new(src))?;
        let summary: Summary = serde_json::from_value(r["query_graph"].clone())?;
        if graph.run != i || graph.propagate(&reads, true)? != summary {
            return Err("graph summary disagrees with the dependency file".into());
        }
        let mut row = json!({"run":i,"revision":r["revision"],"target":r["target"],"lane":r["lane"],
            "requested":r["requested"],"summary":summary,"roots":graph.roots});
        if let Some(id) = selected {
            let node = graph
                .nodes
                .get(id)
                .ok_or("node does not exist in this batch")?;
            let used_by: Vec<_> = graph
                .nodes
                .iter()
                .enumerate()
                .filter_map(|(j, n)| n.dependencies.binary_search(&id).ok().map(|_| j))
                .collect();
            let providers = graph.roots.iter().find_map(|r| {
                if r.typeck == id {
                    Some(r.typeck_calls)
                } else if r.borrowck == id {
                    Some(r.borrowck_calls)
                } else {
                    None
                }
            });
            let users = usage(family, &reads, &graph.groups[node.group], &mut bdd);
            row["node"] = json!({"id":id,"kind":node.kind,"key":node.key,"color":node.color,
                "loaded":node.loaded,"provider_calls":providers,"dependencies":node.dependencies,
                "used_by":used_by,"demand":users});
        }
        batches.push(row);
    }
    if which.is_some() && batches.is_empty() {
        return Err("no successful traced batch for this run".into());
    }
    Ok(json!({"schema":"branchline-trace/1","batches":batches,
        "audit_disagreements":v["study"]["disagreements"],"skipped_audits":v["study"]["skipped_audits"]}))
}

pub fn run(path: &Path, rest: &[String]) -> Result<()> {
    let (machine, indices) = match rest.last().map(String::as_str) {
        Some("--json") => (true, &rest[..rest.len() - 1]),
        _ => (false, rest),
    };
    if indices.len() > 2 {
        return Err("usage: branchline trace REPORT [RUN [NODE]] [--json]".into());
    }
    let id = indices.first().map(|s| s.parse()).transpose()?;
    let selected = indices.get(1).map(|s| s.parse()).transpose()?;
    let data = inspect(path, id, selected)?;
    if machine {
        println!("{}", serde_json::to_string_pretty(&data)?);
        return Ok(());
    }
    println!("Observed compiler demand in successful batches");
    if data["audit_disagreements"] != 0 || data["skipped_audits"] != 0 {
        println!("Warning: audits disagree or were skipped. Check the report before relying on verdicts.");
    }
    for b in data["batches"].as_array().unwrap() {
        let s = &b["summary"];
        println!(
            "Run {} · {} [{}] · {} nodes, {} edges · typeck computed {}, loaded {}",
            b["run"],
            b["revision"].as_str().unwrap_or("?"),
            b["target"].as_str().unwrap_or("?"),
            s["nodes"],
            s["edges"],
            s["typeck_computed"],
            s["typeck_loaded"]
        );
        if let Some(n) = b.get("node") {
            println!(
                "  Node {} · {} · {} · disk load {} · provider calls {}",
                n["id"],
                n["kind"].as_str().unwrap(),
                n["color"].as_str().unwrap(),
                n["loaded"],
                n["provider_calls"]
                    .as_u64()
                    .map(|n| n.to_string())
                    .unwrap_or_else(|| "unobserved".into())
            );
            for user in n["demand"].as_array().unwrap() {
                println!(
                    "  {} · {} assignments · {}",
                    user["client"].as_str().unwrap_or("?"),
                    user["count"],
                    user["when"].as_str().unwrap()
                );
            }
            println!("  Reads {} · used by {}", n["dependencies"], n["used_by"]);
        } else if id.is_some() {
            for q in b["roots"].as_array().unwrap() {
                println!(
                    "  Item {} · typeck node {} · borrow-check node {}",
                    q["query"], q["typeck"], q["borrowck"]
                );
            }
        }
    }
    Ok(())
}
