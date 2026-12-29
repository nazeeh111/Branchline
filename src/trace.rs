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

// Rebuild the coordinator's lane assignment. An unsuccessful invocation may
// have changed rustc's cache, so it interrupts adjacency even without a graph.
fn predecessors(report: &Value, runs: &[Value]) -> Result<Vec<Option<usize>>> {
    let family = match report["mode"].get("family_cache") {
        None => false,
        Some(flag) => flag.as_bool().ok_or("invalid family cache mode")?,
    };
    if report["mode"]["direct"] != false {
        return Err("a direct build cannot trace compiler batches".into());
    }
    let plan = &report["family"]["plan"];
    let targets: BTreeSet<String> = serde_json::from_value(plan["targets"].clone())?;
    let revisions = plan["revisions"].as_array().ok_or("missing revisions")?;
    let mut keys = BTreeMap::new();
    let mut latest = BTreeMap::new();
    let mut previous = vec![None; runs.len()];
    for (i, r) in runs.iter().enumerate() {
        if r["id"] != i
            || !revisions.iter().any(|v| v["id"] == r["revision"])
            || !r["target"].as_str().is_some_and(|t| targets.contains(t))
            || !matches!(r["status"].as_str(), Some("pass" | "fail" | "unknown"))
        {
            return Err("invalid run identity".into());
        }
        let batch = r["role"] == "batch";
        let eligible = batch && r["status"] == "pass";
        if eligible != r.get("query_graph").is_some() {
            return Err("missing or unexpected graph evidence".into());
        }
        if !batch {
            if !r["lane"].is_null() {
                return Err("non-batch build used a private compiler cache".into());
            }
            continue;
        }
        let requested: Vec<String> = serde_json::from_value(r["requested"].clone())?;
        let items: Vec<usize> = serde_json::from_value(r["items"].clone())?;
        let key = (
            r["target"].as_str().unwrap(),
            (!family).then_some((requested, items)),
        );
        let next = keys.len();
        let lane = *keys.entry(key).or_insert(next);
        if r["lane"] != lane
            || !r["compiler_parent"].is_null()
            || (eligible && r["wrapper"] != true)
        {
            return Err("inconsistent cache lane or missing compiler invocation".into());
        }
        let prior = latest.remove(&lane);
        if eligible {
            previous[i] = prior;
            latest.insert(lane, i);
        }
    }
    Ok(previous)
}

fn read_graph(base: &Path, i: usize, run: &Value, reads: &[Demand]) -> Result<Graph> {
    let path = base.join("query-graphs").join(format!("{i}.json"));
    if path.is_symlink() {
        return Err("unexpected graph symlink".into());
    }
    let src = File::open(path)?;
    let mut graph: Graph = serde_json::from_reader(BufReader::new(src))?;
    let summary: Summary = serde_json::from_value(run["query_graph"].clone())?;
    if graph.run != i || graph.propagate(reads, true)? != summary {
        return Err("graph summary disagrees with the dependency file".into());
    }
    Ok(graph)
}

pub(crate) fn inspect(
    path: &Path,
    v: &Value,
    bdd: &mut Bdd,
    which: Option<usize>,
    selected: Option<usize>,
    embed: bool,
) -> Result<Value> {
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
    let runs = v["runs"].as_array().ok_or("missing runs")?;
    crate::model::Family::check_bindings(family, bdd)?;
    let previous = predecessors(v, runs)?;
    let filter = if embed { None } else { which };
    let needed = filter.and_then(|i| previous.get(i).copied().flatten());
    let mut batches = vec![];
    // Only the owner identities are needed after each graph has been verified.
    let mut identities = BTreeMap::new();
    for (i, r) in runs.iter().enumerate() {
        if r.get("query_graph").is_none() || (filter.is_some_and(|n| i != n) && needed != Some(i)) {
            continue;
        }
        let reads = demands(family, r, bdd, limit)?;
        let graph = read_graph(base, i, r, &reads)?;
        let roots: BTreeMap<_, _> = graph
            .roots
            .iter()
            .map(|o| {
                (
                    o.query,
                    (
                        graph.nodes[o.typeck].key.clone(),
                        o.typeck,
                        o.typeck_result.clone(),
                    ),
                )
            })
            .collect();
        identities.insert(i, roots);
        if needed == Some(i) {
            continue;
        }
        let mut pairs = vec![];
        let mut adjacent = Value::Null;
        if let Some(p) = previous[i] {
            let old = &runs[p];
            let changed = r["requested"] != old["requested"];
            let mut loads = 0;
            for owner in &graph.roots {
                let n = &graph.nodes[owner.typeck];
                if let Some((_, prev, previous_value)) = identities[&p]
                    .get(&owner.query)
                    .filter(|(key, ..)| *key == n.key)
                {
                    if n.loaded && previous_value != &owner.typeck_result {
                        return Err("disk load differs from previous type-check fingerprint".into());
                    }
                    loads += usize::from(n.loaded);
                    pairs.push(
                        json!({"item":owner.query,"key":n.key,"previous_typeck":prev,
                        "typeck":owner.typeck,"loaded":n.loaded}),
                    );
                } else if n.loaded {
                    return Err("loaded typeck key absent from adjacent successful batch".into());
                }
            }
            adjacent = json!({"run":p, "revision":old["revision"],
                "requested":old["requested"],"resolved":old["resolved"],
                "changed_request":changed,"changed_revision":r["revision"]!=old["revision"],
                "changed_resolution":r["resolved"]!=old["resolved"],"typeck_loads":loads,"matches":pairs});
            identities.remove(&p);
        }
        let keys: Vec<_> = graph
            .roots
            .iter()
            .map(|root| &graph.nodes[root.typeck].key)
            .collect();
        let mut row = json!({"owner_keys":keys,"run":i,"revision":r["revision"],"target":r["target"],"lane":r["lane"],
            "requested":r["requested"],"resolved":r["resolved"],"previous":adjacent,
            "summary":r["query_graph"],"roots":graph.roots});
        if embed {
            // Compute once per distinct group using the same BDD as the text
            // view. The web viewer needs neither a compiler nor network access.
            let groups: Vec<_> = graph
                .groups
                .iter()
                .map(|g| usage(family, &reads, g, bdd))
                .collect();
            row["groups"] = json!(groups);
            row["nodes"] = serde_json::to_value(&graph.nodes)?;
        } else if let Some(id) = selected {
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
            let provider = graph.roots.iter().find_map(|r| {
                if r.typeck == id {
                    Some((r.typeck_calls, &r.typeck_result))
                } else if r.borrowck == id {
                    Some((r.borrowck_calls, &r.borrowck_result))
                } else {
                    None
                }
            });
            let users = usage(family, &reads, &graph.groups[node.group], bdd);
            row["node"] = json!({"id":id,"kind":node.kind,"key":node.key,"color":node.color,
                "loaded":node.loaded,"provider_calls":provider.map(|(calls,_)|calls),"result":provider.and_then(|(_,fp)|fp.as_deref()),"dependencies":node.dependencies,
                "used_by":used_by,"demand":users});
        }
        batches.push(row);
    }
    if let Some(id) = which {
        let row = batches
            .iter()
            .find(|b| b["run"] == id)
            .ok_or("no successful traced batch for this run")?;
        if embed && selected.is_some_and(|j| row["nodes"].get(j).is_none()) {
            return Err("node does not exist in this batch".into());
        }
    } else if embed && batches.is_empty() {
        return Err("no successful compiler batches to display".into());
    }
    let mut data = json!({"schema":"branchline-trace/1","batches":batches,
        "audit_disagreements":v["study"]["disagreements"],"skipped_audits":v["study"]["skipped_audits"]});
    if embed {
        data["view"] = json!({"run":which,"node":selected,"package":family["plan"]["package"],
            "queries":family["queries"],"features":family["plan"]["features"],
            "decision_nodes":family["decision_nodes"],"family_cache":v["mode"]["family_cache"]==true,
            "omitted":runs.iter().filter(|r|r["role"]=="batch" && r["status"]!="pass").count()});
    }
    Ok(data)
}

pub fn run(path: &Path, rest: &[String]) -> Result<()> {
    let (machine, page, indices) = match rest {
        [indices @ .., flag, path] if flag == "--html" => (false, Some(Path::new(path)), indices),
        [indices @ .., flag] if flag == "--json" => (true, None, indices),
        _ => (false, None, rest),
    };
    if indices.len() > 2 {
        return Err("usage: branchline trace REPORT [RUN [NODE]] [--json | --html FILE]".into());
    }
    let id = indices.first().map(|s| s.parse()).transpose()?;
    let selected = indices.get(1).map(|s| s.parse()).transpose()?;
    let (report, _, mut bdd) = report::load(path)?;
    let mut data = inspect(path, &report, &mut bdd, id, selected, page.is_some())?;
    if let Some(target) = page {
        let complete = data["batches"].as_array().unwrap().iter().all(|batch| {
            batch["roots"]
                .as_array()
                .unwrap()
                .iter()
                .all(|root| root["typeck_result"].is_string())
        });
        if complete && data["audit_disagreements"] == 0 && data["skipped_audits"] == 0 {
            data["values"] = crate::values::project(&report, &data, &mut bdd, None)?;
        }
        return crate::web::trace(&data, target);
    }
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
        let prior = &b["previous"];
        if !prior.is_null() && (prior["changed_request"] == true || id.is_some()) {
            println!(
                "  Previous run {} · {} · requests {} → {} · typeck loads on matching owners {}",
                prior["run"],
                prior["revision"].as_str().unwrap_or("?"),
                prior["requested"],
                b["requested"],
                prior["typeck_loads"]
            );
            if let Some(node) = selected {
                if let Some(pair) = prior["matches"]
                    .as_array()
                    .and_then(|rows| rows.iter().find(|m| m["typeck"] == node))
                {
                    println!(
                        "  Same item {} and key in run {} at node {} · resolved features {} → {}",
                        pair["item"],
                        prior["run"],
                        pair["previous_typeck"],
                        prior["resolved"],
                        b["resolved"]
                    );
                }
            }
        }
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
            if let Some(result) = n["result"].as_str() {
                println!("  Key {} · result {}", n["key"].as_str().unwrap(), result);
            }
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
