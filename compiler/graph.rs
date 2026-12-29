//! Optional observation of rustc's real provider calls and retained query graph.
//! Roots and node keys are evidence for this compiler session. Neither a key
//! fingerprint nor a debug edge licenses importing a result into another TyCtxt.
use rustc_hir::def_id::LocalDefId;
use rustc_interface::interface;
use rustc_middle::dep_graph::{DepKind, DepNode};
use rustc_middle::query::Providers;
use rustc_middle::ty::TyCtxt;
use std::collections::{BTreeMap, HashMap};
use std::io::{BufWriter, Write};
use std::path::Path;
use std::sync::{LazyLock, Mutex, OnceLock};

// The driver processes exactly one rustc invocation. Store only original
// function pointers and counts. Do not keep any arena-owned value globally.
static ORIGINAL: OnceLock<Providers> = OnceLock::new();
static CALLS: LazyLock<Mutex<HashMap<LocalDefId, [usize; 2]>>> =
    LazyLock::new(|| Mutex::new(HashMap::new()));

pub fn counts(owner: LocalDefId) -> [usize; 2] {
    CALLS
        .lock()
        .unwrap()
        .get(&owner)
        .copied()
        .unwrap_or_default()
}

fn completed(owner: LocalDefId, kind: usize) {
    CALLS.lock().unwrap().entry(owner).or_default()[kind] += 1;
}

pub fn configure(config: &mut interface::Config) {
    assert!(
        config.override_queries.is_none(),
        "another provider override is active"
    );
    config.opts.unstable_opts.query_dep_graph = true;
    config.opts.unstable_opts.incremental_verify_ich = true;
    config.override_queries = Some(|_, providers| {
        assert!(
            ORIGINAL.set(providers.queries).is_ok(),
            "more than one compiler session"
        );
        providers.queries.typeck = |tcx, key| {
            let v = (ORIGINAL.get().unwrap().typeck)(tcx, key);
            completed(key, 0);
            v
        };
        providers.queries.mir_borrowck = |tcx, key| {
            let v = (ORIGINAL.get().unwrap().mir_borrowck)(tcx, key);
            completed(key, 1);
            v
        };
    });
}

pub fn save(
    tcx: TyCtxt<'_>,
    path: &Path,
    owners: &BTreeMap<usize, LocalDefId>,
    fingerprints: &BTreeMap<usize, (String, String)>,
) -> std::io::Result<()> {
    assert!(
        tcx.dep_graph.is_fully_enabled(),
        "query graph requires incremental compilation"
    );
    let calls = CALLS.lock().unwrap().clone();
    let mut roots = Vec::new();
    for (&q, &owner) in owners {
        let hash = tcx.def_path_hash(owner.to_def_id());
        let pair = [DepKind::typeck, DepKind::mir_borrowck]
            .map(|kind| DepNode::from_def_path_hash(tcx, hash, kind));
        roots.push((q, pair, calls.get(&owner).copied().unwrap_or_default()));
    }
    let retained = std::cell::OnceCell::new();
    // Copy the minimal reachable subgraph while the debug graph is locked.
    // Do not call back into the query system while holding this lock.
    tcx.dep_graph.with_retained_dep_graph(|g| {
        let mut starts = Vec::new();
        let mut nodes = BTreeMap::new();
        let mut pending = Vec::new();
        for &(q, pair, called) in &roots {
            let ids = pair.map(|node| g.indices[&node]);
            starts.push((q, ids.map(|ix| ix.0), called));
            pending.extend(ids);
        }
        while let Some(ix) = pending.pop() {
            if nodes.contains_key(&ix.0) {
                continue;
            }
            let node = *g.inner.node_data(ix);
            let mut deps = Vec::new();
            for child in g.inner.successor_nodes(ix) {
                assert!(child.0 < ix.0, "forward dependency in retained graph");
                pending.push(child);
                deps.push(child.0);
            }
            deps.sort_unstable();
            deps.dedup();
            nodes.insert(ix.0, (node, deps));
        }
        assert!(retained.set((starts, nodes)).is_ok());
    });
    let (starts, nodes) = retained.into_inner().expect("missing retained graph");
    assert_eq!(starts.len(), owners.len(), "no retained graph");
    let ids: HashMap<_, _> = nodes
        .keys()
        .copied()
        .enumerate()
        .map(|(i, k)| (k, i))
        .collect();
    let mut out = BufWriter::new(std::fs::File::create_new(path.join("graph.tsv"))?);
    writeln!(out, "branchline-graph-v2")?;
    for (q, [types, loans], [t, b]) in starts {
        let (ty, borrow) = &fingerprints[&q];
        writeln!(
            out,
            "O\t{q}\t{}\t{}\t{t}\t{b}\t{ty}\t{borrow}",
            ids[&types], ids[&loans]
        )?;
    }
    for (ix, (node, deps)) in nodes {
        let color = if tcx.dep_graph.is_green(&node) {
            "green"
        } else if tcx.dep_graph.is_red(&node) {
            "red"
        } else {
            "unmarked"
        };
        let disk = usize::from(tcx.dep_graph.debug_was_loaded_from_disk(node));
        write!(
            out,
            "N\t{}\t{:?}\t{}\t{color}\t{disk}",
            ids[&ix], node.kind, node.key_fingerprint
        )?;
        for dep in deps {
            write!(out, "\t{}", ids[&dep])?;
        }
        writeln!(out)?;
    }
    out.flush()
}
