//! Per-session query dependency evidence. Project the observed demand of
//! guarded function bodies through rustc's retained graph. No result is
//! transferred between worlds by this observer.
use super::native::Demand;
use crate::Result;
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    io::{BufWriter, Write},
    path::Path,
};

#[derive(Clone, Debug, Default, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Summary {
    pub nodes: usize,
    pub edges: usize,
    pub groups: usize,
    pub shared_by_items: usize,
    pub shared_by_clients: usize,
    pub owners: usize,
    pub typeck_computed: usize,
    pub typeck_loaded: usize,
    pub green_recomputed: usize,
    pub borrowck_computed: usize,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Root {
    pub query: usize,
    pub typeck: usize,
    pub borrowck: usize,
    pub typeck_calls: usize,
    pub borrowck_calls: usize,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub typeck_result: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub borrowck_result: Option<String>,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Node {
    pub kind: String,
    pub key: String,
    pub color: String,
    pub loaded: bool,
    pub dependencies: Vec<usize>,
    pub group: usize,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Graph {
    pub schema: String,
    pub run: usize,
    pub roots: Vec<Root>,
    // Each number indexes compiler_reads in this same run. Take the union
    // of these guards separately for each (client, target, revision).
    pub groups: Vec<Vec<usize>>,
    pub nodes: Vec<Node>,
}

// Every edge is visited once. Intern the sets of incoming demands and memoize
// joins, so a dense subgraph under one guard does not copy every read per edge.
#[derive(Default)]
struct Pool {
    values: Vec<Vec<usize>>,
    ids: BTreeMap<Vec<usize>, usize>,
    joins: BTreeMap<(usize, usize), usize>,
}

impl Pool {
    fn intern(&mut self, set: Vec<usize>) -> usize {
        if let Some(&id) = self.ids.get(&set) {
            return id;
        }
        let id = self.values.len();
        self.values.push(set.clone());
        self.ids.insert(set, id);
        id
    }
    fn join(&mut self, a: usize, b: usize) -> usize {
        if a == b || b == 0 {
            return a;
        }
        if a == 0 {
            return b;
        }
        let pair = (a.min(b), a.max(b));
        if let Some(&id) = self.joins.get(&pair) {
            return id;
        }
        let mut set = self.values[a].clone();
        set.extend_from_slice(&self.values[b]);
        set.sort_unstable();
        set.dedup();
        let id = self.intern(set);
        self.joins.insert(pair, id);
        id
    }
}

pub(super) fn key_ok(key: &str) -> bool {
    let Some((a, b)) = key.split_once('-') else {
        return false;
    };
    [a, b]
        .iter()
        .all(|s| (1..=16).contains(&s.len()) && s.bytes().all(|x| x.is_ascii_hexdigit()))
}

impl Graph {
    fn parse(run: usize, raw: &str) -> Result<Self> {
        let mut lines = raw.lines();
        let version = match lines.next() {
            Some("branchline-graph-v1") => 1,
            Some("branchline-graph-v2") => 2,
            _ => return Err("missing graph header".into()),
        };
        let mut nodes = Vec::new();
        let mut roots = Vec::new();
        for line in lines {
            let v: Vec<_> = line.split('\t').collect();
            match v.as_slice() {
                ["O", item, t, b, tc, bc, hashes @ ..]
                    if nodes.is_empty() && hashes.len() == 2 * (version - 1) =>
                {
                    roots.push(Root {
                        query: item.parse()?,
                        typeck: t.parse()?,
                        borrowck: b.parse()?,
                        typeck_calls: tc.parse()?,
                        borrowck_calls: bc.parse()?,
                        typeck_result: hashes.first().map(|s| s.to_string()),
                        borrowck_result: hashes.get(1).map(|s| s.to_string()),
                    })
                }
                ["N", index, kind, key, color, loaded, rest @ ..]
                    if index.parse::<usize>()? == nodes.len() =>
                {
                    nodes.push(Node {
                        kind: (*kind).into(),
                        key: (*key).into(),
                        color: (*color).into(),
                        loaded: match *loaded {
                            "0" => false,
                            "1" => true,
                            _ => return Err("invalid load marker".into()),
                        },
                        dependencies: rest
                            .iter()
                            .map(|s| s.parse())
                            .collect::<std::result::Result<_, _>>()?,
                        group: 0,
                    })
                }
                _ => return Err("unexpected dependency graph record".into()),
            }
        }
        Ok(Self {
            schema: format!("branchline-dependencies/{version}"),
            run,
            roots,
            groups: vec![],
            nodes,
        })
    }

    pub fn propagate(&mut self, reads: &[Demand], verify: bool) -> Result<Summary> {
        let values = match self.schema.as_str() {
            "branchline-dependencies/1" => false,
            "branchline-dependencies/2" => true,
            _ => return Err("unsupported compiler dependency format".into()),
        };
        let mut seeds: BTreeMap<usize, Vec<usize>> = BTreeMap::new();
        for (i, d) in reads.iter().enumerate() {
            seeds.entry(d.query).or_default().push(i);
        }
        if seeds.keys().copied().ne(self.roots.iter().map(|r| r.query)) {
            return Err("graph roots differ from requested items".into());
        }
        let mut pool = Pool::default();
        pool.intern(vec![]);
        let mut reach = vec![0; self.nodes.len()];
        let mut identities = BTreeSet::new();
        let mut stats = Summary {
            owners: self.roots.len(),
            nodes: self.nodes.len(),
            ..Summary::default()
        };
        for root in &self.roots {
            let t = self.nodes.get(root.typeck).ok_or("missing typeck root")?;
            let b = self
                .nodes
                .get(root.borrowck)
                .ok_or("missing borrowck root")?;
            if [&root.typeck_result, &root.borrowck_result]
                .iter()
                .any(|hash| match hash {
                    Some(value) => !values || !key_ok(value),
                    None => values,
                })
            {
                return Err("missing or invalid compiler result fingerprint".into());
            }
            if t.kind != "typeck"
                || b.kind != "mir_borrowck"
                || t.key != b.key
                || !identities.insert(&t.key)
                || root.typeck_calls != usize::from(!t.loaded)
                || root.borrowck_calls != 1
                || b.loaded
                || (t.loaded && t.color != "green")
            {
                return Err("invalid owner or provider observation".into());
            }
            stats.typeck_computed += root.typeck_calls;
            stats.typeck_loaded += usize::from(t.loaded);
            stats.green_recomputed += usize::from(!t.loaded && t.color == "green");
            stats.borrowck_computed += root.borrowck_calls;
            let direct = pool.intern(seeds.remove(&root.query).unwrap());
            reach[root.typeck] = direct;
            reach[root.borrowck] = direct;
        }
        for i in (0..self.nodes.len()).rev() {
            let n = &self.nodes[i];
            if reach[i] == 0
                || n.kind.is_empty()
                || !n
                    .kind
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || c == b'_')
                || !key_ok(&n.key)
                || !matches!(n.color.as_str(), "unmarked" | "green" | "red")
                || n.dependencies.windows(2).any(|pair| pair[0] >= pair[1])
            {
                return Err("unreachable or malformed dependency node".into());
            }
            for &dep in &n.dependencies {
                if dep >= i {
                    return Err("non-topological dependency".into());
                }
                reach[dep] = pool.join(reach[dep], reach[i]);
                stats.edges += 1;
            }
        }
        let mut ids = BTreeMap::new();
        let mut groups = Vec::new();
        for (node, g) in self.nodes.iter_mut().zip(reach) {
            let (id, items, clients) = *ids.entry(g).or_insert_with(|| {
                let set = &pool.values[g];
                let first = reads[set[0]];
                let items = set.iter().any(|&k| reads[k].query != first.query);
                let clients = set.iter().any(|&k| reads[k].client != first.client);
                groups.push(set.clone());
                (groups.len() - 1, items, clients)
            });
            if verify && node.group != id {
                return Err("incorrect node demand".into());
            }
            node.group = id;
            stats.shared_by_items += usize::from(items);
            stats.shared_by_clients += usize::from(clients);
        }
        if verify && self.groups != groups {
            return Err("changed demand partition".into());
        }
        self.groups = groups;
        stats.groups = self.groups.len();
        Ok(stats)
    }
}

pub fn capture(dir: &Path, out: &Path, run: usize, reads: &[Demand]) -> Result<Summary> {
    let mut graph = Graph::parse(run, &fs::read_to_string(dir.join("graph.tsv"))?)?;
    let stats = graph.propagate(reads, false)?;
    let base = out.join("query-graphs");
    fs::create_dir_all(&base)?;
    let mut file = BufWriter::new(fs::File::create_new(base.join(format!("{run}.json")))?);
    serde_json::to_writer(&mut file, &graph)?;
    file.flush()?;
    Ok(stats)
}

#[cfg(test)]
mod tests {
    use super::*;

    const SAMPLE:&str="branchline-graph-v1\nO\t0\t1\t2\t1\t1\nO\t1\t3\t4\t0\t1\nN\t0\ttype_of\t9-1\tgreen\t0\nN\t1\ttypeck\t1-1\tgreen\t0\t0\nN\t2\tmir_borrowck\t1-1\tgreen\t0\t1\nN\t3\ttypeck\t2-2\tgreen\t1\t0\nN\t4\tmir_borrowck\t2-2\tred\t0\t0\t3\n";
    const READS: [Demand; 3] = [
        Demand {
            query: 0,
            client: 0,
            guard: 1,
        },
        Demand {
            query: 0,
            client: 1,
            guard: 4,
        },
        Demand {
            query: 1,
            client: 0,
            guard: 3,
        },
    ];

    #[test]
    fn distinguish_result_fingerprints_from_owner_keys() {
        let with_hashes = SAMPLE
            .replacen("graph-v1", "graph-v2", 1)
            .replace("\nO\t1", "\ta-b\tc-d\nO\t1")
            .replace("\nN\t0", "\te-f\t0-1\nN\t0");
        let mut g = Graph::parse(0, &with_hashes).unwrap();
        g.propagate(&READS, false).unwrap();
        assert_eq!(g.roots[0].typeck_result.as_deref(), Some("a-b"));
        assert_eq!(g.nodes[1].key, "1-1");
        g.roots[1].borrowck_result = None;
        assert!(g.propagate(&READS, true).is_err());
        assert!(Graph::parse(0, &SAMPLE.replace("graph-v1", "graph-v2")).is_err());
    }

    #[test]
    fn dependency_diamond_preserves_demand_provenance() {
        let mut graph = Graph::parse(3, SAMPLE).unwrap();
        let stats = graph.propagate(&READS, false).unwrap();
        assert_eq!(graph.groups, vec![vec![0, 1, 2], vec![0, 1], vec![2]]);
        assert_eq!(stats.shared_by_items, 1);
        assert_eq!(stats.shared_by_clients, 3);
        assert_eq!(stats.green_recomputed, 1);
        assert_eq!(stats.typeck_loaded, 1);
        assert_eq!(graph.propagate(&READS, true).unwrap(), stats);
        graph.nodes[0].group = 2;
        assert!(graph.propagate(&READS, true).is_err());
    }

    #[test]
    fn graph_is_fail_closed() {
        for bad in [
            SAMPLE.replace("N\t0", "N\t2"),
            SAMPLE.replace("typeck\t1-1", "typeck\t1-9"),
            SAMPLE.replace("typeck\t2-2\tgreen\t1", "typeck\t2-2\tgreen\t0"),
            SAMPLE.replace("O\t1", "O\t2"),
            SAMPLE.replace(
                "N\t2\tmir_borrowck\t1-1\tgreen\t0\t1",
                "N\t2\tmir_borrowck\t1-1\tgreen\t0\t2",
            ),
            format!("{SAMPLE}N\t5\tother\t0-0\tred\t0\n"),
        ] {
            assert!(Graph::parse(1, &bad)
                .and_then(|mut g| g.propagate(&READS, false))
                .is_err());
        }
    }
}
