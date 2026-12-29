//! Project post-analysis result fingerprints onto the consumer domain.
//! Preserve the original observations. This index is never a cache oracle.
use crate::{
    compiler::{graph::Root, native::Demand},
    evidence::Region,
    guard::{Bdd, Id, NO},
    model::{Plan, Query},
    report, trace, Result,
};
use serde::Serialize;
use serde_json::{json, Value};
use std::{collections::BTreeMap, path::Path};

type World = (usize, usize); // consumer and revision, at a fixed target
type Identity = (String, String); // key and result, for one query kind
type Classes = BTreeMap<Identity, BTreeMap<World, Evidence>>;

#[derive(Default)]
struct Evidence {
    union: Id,
    reads: Vec<Location>,
}
#[derive(Serialize)]
struct Location {
    run: usize,
    node: usize,
    guard: Id,
}
#[derive(Default)]
struct Table {
    covered: BTreeMap<World, Id>,
    typeck: Classes,
    borrowck: Classes,
}

fn add(bdd: &mut Bdd, classes: &mut Classes, id: Identity, world: World, location: Location) {
    let group = classes.entry(id).or_default().entry(world).or_default();
    group.union = bdd.or(group.union, location.guard);
    group.reads.push(location);
}

fn classes(bdd: &Bdd, plan: &Plan, entries: Classes) -> Vec<Value> {
    entries
        .into_iter()
        .map(|((key, result), by_world)| {
            let count: u64 = by_world.values().map(|e| bdd.count(e.union)).sum();
            let members = by_world
                .into_iter()
                .map(|((c, r), e)| {
                    json!({
                        "client":plan.consumers[c].id,"revision":plan.revisions[r].id,
                        "condition":Region::new(bdd,e.union),"reads":e.reads
                    })
                })
                .collect::<Vec<_>>();
            json!({"key":key,"result":result,"count":count,"members":members})
        })
        .collect()
}

fn summarize(
    bdd: &mut Bdd,
    plan: &Plan,
    query: &Query,
    target: &str,
    demand: &[(usize, Id)],
    table: Table,
) -> Result<Value> {
    let mut requested = 0u64;
    let mut observed = 0u64;
    let mut gaps = BTreeMap::<(usize, Id), Vec<&str>>::new();
    for &(c, root) in demand {
        for (r, revision) in plan.revisions.iter().enumerate() {
            let seen = table.covered.get(&(c, r)).copied().unwrap_or(NO);
            if bdd.minus(seen, root) != NO {
                return Err("observed a query outside its declared demand".into());
            }
            // The plan validator bounds the total number of supported builds
            // across all clients, targets and revisions, hence also per item.
            requested += bdd.count(root);
            observed += bdd.count(seen);
            let missing = bdd.minus(root, seen);
            if missing != NO {
                gaps.entry((c, missing)).or_default().push(&revision.id);
            }
        }
    }
    let unobserved = gaps
        .into_iter()
        .map(|((c, g), revisions)| {
            json!({
                "client":plan.consumers[c].id,"condition":Region::new(bdd,g),"revisions":revisions
            })
        })
        .collect::<Vec<_>>();
    Ok(
        json!({"query":query.id,"aliases":query.aliases,"target":target,"requested":requested,
        "observed":observed,"unobserved":unobserved,"without_result":requested-observed,
        "typeck":classes(bdd,plan,table.typeck),"mir_borrowck":classes(bdd,plan,table.borrowck)}),
    )
}

fn calculate(path: &Path, item: Option<usize>) -> Result<Value> {
    let (report, _, mut bdd) = report::load(path)?;
    let data = trace::inspect(path, &report, &mut bdd, None, None, false)?;
    project(&report, &data, &mut bdd, item)
}

pub(crate) fn project(
    report: &Value,
    data: &Value,
    bdd: &mut Bdd,
    item: Option<usize>,
) -> Result<Value> {
    if data["audit_disagreements"] != 0 || data["skipped_audits"] != 0 {
        return Err("fingerprint index withheld after mismatched or skipped audits".into());
    }
    let family = &report["family"];
    let plan: Plan = serde_json::from_value(family["plan"].clone())?;
    let queries = family["queries"].as_array().ok_or("missing query list")?;
    if item.is_some_and(|q| q >= queries.len()) {
        return Err("unknown query number".into());
    }
    let mut demand = vec![vec![]; queries.len()];
    for (ci, c) in family["clients"]
        .as_array()
        .ok_or("missing consumers")?
        .iter()
        .enumerate()
    {
        for (id, guard) in c["demands"].as_object().ok_or("missing demands")? {
            let q = id.parse::<usize>()?;
            let root: Id = serde_json::from_value(guard.clone())?;
            if root != NO && item.is_none_or(|only| q == only) {
                demand[q].push((ci, root));
            }
        }
    }
    let mut tables = BTreeMap::<(usize, usize), Table>::new();
    for b in data["batches"].as_array().ok_or("missing trace batches")? {
        let i: usize = serde_json::from_value(b["run"].clone())?;
        let r = &report["runs"][i];
        let target = plan
            .targets
            .iter()
            .position(|t| r["target"] == *t)
            .ok_or("unknown target")?;
        let revision = plan
            .revisions
            .iter()
            .position(|v| r["revision"] == v.id)
            .ok_or("unknown revision")?;
        let owners: Vec<Root> = serde_json::from_value(b["roots"].clone())?;
        let keys: Vec<String> = serde_json::from_value(b["owner_keys"].clone())?;
        let inputs: Vec<Demand> = serde_json::from_value(r["compiler_reads"].clone())?;
        for d in inputs {
            if item.is_some_and(|q| q != d.query) {
                continue;
            }
            let ix = owners
                .binary_search_by_key(&d.query, |o| o.query)
                .map_err(|_| "missing compiler owner")?;
            let owner = &owners[ix];
            let key = &keys[ix];
            let (Some(t), Some(borrow)) = (&owner.typeck_result, &owner.borrowck_result) else {
                return Err("this trace predates result fingerprints, capture a new trace with the matching driver".into());
            };
            let table = tables.entry((d.query, target)).or_default();
            let world = (d.client, revision);
            let covered = table.covered.entry(world).or_insert(NO);
            if bdd.and(*covered, d.guard) != NO {
                return Err("overlapping observations of the same query in one build".into());
            }
            *covered = bdd.or(*covered, d.guard);
            let location = |node| Location {
                run: i,
                node,
                guard: d.guard,
            };
            add(
                bdd,
                &mut table.typeck,
                (key.clone(), t.clone()),
                world,
                location(owner.typeck),
            );
            add(
                bdd,
                &mut table.borrowck,
                (key.clone(), borrow.clone()),
                world,
                location(owner.borrowck),
            );
        }
    }
    let mut rows = vec![];
    for (q, clients) in demand.iter().enumerate() {
        if clients.is_empty() {
            continue;
        }
        let query: Query = serde_json::from_value(queries[q].clone())?;
        for (ti, target) in plan.targets.iter().enumerate() {
            rows.push(summarize(
                bdd,
                &plan,
                &query,
                target,
                clients,
                tables.remove(&(q, ti)).unwrap_or_default(),
            )?);
        }
    }
    if !tables.is_empty() {
        return Err("unbound result fingerprint".into());
    }
    if item.is_some() && rows.is_empty() {
        return Err("this item has no supported demand".into());
    }
    Ok(
        json!({"schema":"branchline-values/1","features":plan.features,"decision_nodes":bdd.nodes,
        "toolchain":report["toolchain"],"items":rows}),
    )
}

pub fn run(path: &Path, args: &[String]) -> Result<()> {
    let (indices, json_output) = match args {
        [rest @ .., opt] if opt == "--json" => (rest, true),
        _ => (args, false),
    };
    if indices.len() > 1 {
        return Err("usage: branchline values REPORT [ITEM] [--json]".into());
    }
    let id = indices.first().map(|s| s.parse()).transpose()?;
    let data = calculate(path, id)?;
    if json_output {
        println!("{}", serde_json::to_string_pretty(&data)?);
        return Ok(());
    }
    println!("Observed compiler result fingerprints · missing observations do not establish build failure");
    for row in data["items"].as_array().unwrap() {
        println!(
            "Item {} {} [{}] · {}/{} demands observed · {} without a result",
            row["query"],
            row["aliases"],
            row["target"].as_str().unwrap(),
            row["observed"],
            row["requested"],
            row["without_result"]
        );
        for kind in ["typeck", "mir_borrowck"] {
            let buckets = row[kind].as_array().unwrap();
            println!("  {kind} · {} fingerprints", buckets.len());
            if id.is_none() {
                continue;
            }
            for c in buckets {
                println!(
                    "    {} · {} builds",
                    c["result"].as_str().unwrap(),
                    c["count"]
                );
                for member in c["members"].as_array().unwrap() {
                    println!(
                        "      {} / {} · {} · {}",
                        member["revision"].as_str().unwrap(),
                        member["client"].as_str().unwrap(),
                        member["condition"]["count"],
                        member["condition"]["when"].as_str().unwrap()
                    );
                }
            }
        }
        if id.is_some() {
            for missing in row["unobserved"].as_array().unwrap() {
                println!(
                    "  Unobserved · {} / {} · {}",
                    missing["revisions"],
                    missing["client"].as_str().unwrap(),
                    missing["condition"]["when"].as_str().unwrap()
                );
            }
        }
    }
    Ok(())
}
