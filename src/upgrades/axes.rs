//! Partition a lockfile difference into explicit, disjoint interventions.
//! A group is an experimental unit, not a claim of resolver necessity.
use super::{
    ensure,
    lock::{Lock, Package, REGISTRY},
    Result,
};
use serde::Serialize;
use serde_json::Value;
use std::collections::{BTreeMap as Map, BTreeSet as Set};

pub struct Graph {
    pub lock: Lock,
    pub client_id: String,
    pub root_id: String,
    pub links: Map<Package, Vec<Package>>,
    pub identities: Map<String, Package>,
    pub declared: Map<String, (std::path::PathBuf, Set<String>)>,
}

fn field<'a>(obj: &'a Value, key: &str) -> Result<&'a str> {
    obj[key]
        .as_str()
        .ok_or_else(|| format!("missing metadata {key}").into())
}

impl Graph {
    pub fn read(
        data: &Value,
        lock: Lock,
        client: &Package,
        extra: Option<&Package>,
    ) -> Result<Self> {
        let root = field(&data["resolve"], "root")?;
        let mut ids = Map::new();
        let mut client_id = None;
        let refs = lock
            .packages
            .keys()
            .map(|p| ((p.name.as_str(), p.version.as_str()), p))
            .collect::<Map<_, _>>();
        for p in data["packages"]
            .as_array()
            .ok_or("missing Cargo packages")?
        {
            let id = field(p, "id")?;
            if id == root {
                continue;
            }
            ensure(
                p["source"] == REGISTRY,
                "unexpected source in projected graph",
            )?;
            let item = *refs
                .get(&(field(p, "name")?, field(p, "version")?))
                .ok_or("package missing from projected lock")?;
            if item == client {
                ensure(
                    p["targets"].as_array().is_some_and(|t| {
                        t.iter().any(|u| {
                            u["kind"]
                                .as_array()
                                .is_some_and(|ks| ks.iter().any(|k| k == "lib" || k == "rlib"))
                        })
                    }),
                    "selected client has no normal library",
                )?;
                client_id = Some(id.to_owned());
            }
            ensure(ids.insert(id, item).is_none(), "duplicate metadata package")?;
        }
        let client_id = client_id.ok_or("client absent from projected graph")?;
        let mut links = Map::new();
        let mut direct = false;
        for n in data["resolve"]["nodes"]
            .as_array()
            .ok_or("missing Cargo dependency nodes")?
        {
            let id = field(n, "id")?;
            let deps = n["dependencies"].as_array().ok_or("missing dependencies")?;
            if id == root {
                direct = deps.iter().any(|d| d == &client_id)
                    && match extra {
                        None => deps.len() == 1,
                        Some(p) => {
                            deps.len() == 2
                                && deps.iter().any(|d| {
                                    d.as_str().and_then(|id| ids.get(id).copied()) == Some(p)
                                })
                                && p != client
                        }
                    };
                continue;
            }
            let item = *ids.get(id).ok_or("dependency origin absent")?;
            let mut targets = Vec::new();
            for dep in deps {
                targets.push(
                    (**ids
                        .get(dep.as_str().ok_or("bad edge")?)
                        .ok_or("edge to unknown package")?)
                    .clone(),
                );
            }
            ensure(
                links.insert(item.clone(), targets).is_none(),
                "duplicate compiler unit",
            )?;
        }
        ensure(
            direct && links.len() == lock.packages.len() && lock.roots.len() == 1,
            "metadata must cover the entire normalized one-client lock",
        )?;
        let identities = ids
            .into_iter()
            .map(|(k, p)| (k.to_owned(), p.clone()))
            .collect();
        Ok(Self {
            identities,
            declared: super::units::declarations(data),
            lock,
            client_id,
            root_id: root.to_owned(),
            links,
        })
    }

    // Treat all path packages in a Cargo workspace as a single starting vertex.
    // Only crates.io package coordinates can be switched by the search.
    pub fn workspace(data: &Value, lock: Lock, origin: &Package) -> Result<Self> {
        let mut identities = Map::new();
        let mut locals = Set::new();
        let by_name = lock
            .packages
            .keys()
            .map(|p| ((p.name.as_str(), p.version.as_str()), p))
            .collect::<Map<_, _>>();
        let mut declared = Set::new();
        for pkg in data["packages"].as_array().ok_or("no workspace metadata")? {
            let id = field(pkg, "id")?.to_string();
            let key = (field(pkg, "name")?, field(pkg, "version")?);
            if pkg["source"].is_null() {
                locals.insert(id);
            } else {
                ensure(
                    pkg["source"] == REGISTRY,
                    "unsupported package source in workspace",
                )?;
                let found = *by_name
                    .get(&key)
                    .ok_or("workspace package is not in selected Cargo.lock")?;
                ensure(
                    declared.insert(found.clone()),
                    "duplicate registry coordinate",
                )?;
                identities.insert(id, found.clone());
            }
        }
        ensure(
            !locals.is_empty() && declared.len() == lock.packages.len(),
            "workspace graph disagrees with its lockfile",
        )?;
        let mut links = Map::<Package, Set<Package>>::new();
        for node in data["resolve"]["nodes"]
            .as_array()
            .ok_or("no workspace dependency edges")?
        {
            let id = field(node, "id")?;
            let key = if locals.contains(id) {
                origin
            } else {
                identities.get(id).ok_or("unknown source node")?
            };
            let edges = links.entry(key.clone()).or_default();
            for dep in node["dependencies"]
                .as_array()
                .ok_or("missing workspace links")?
            {
                let to = dep.as_str().ok_or("bad dependency")?;
                if !locals.contains(to) {
                    edges.insert(identities.get(to).ok_or("missing registry node")?.clone());
                }
            }
        }
        Ok(Self {
            lock,
            client_id: String::new(),
            root_id: String::new(),
            identities,
            declared: Map::new(),
            links: links
                .into_iter()
                .map(|(k, v)| (k, v.into_iter().collect()))
                .collect(),
        })
    }

    fn entries(
        &self,
        start: &Package,
        changes: &Set<Package>,
        candidates: &Set<String>,
    ) -> Set<String> {
        let mut work = vec![start];
        let mut seen = Set::new();
        let mut first = Set::new();
        while let Some(p) = work.pop() {
            if !seen.insert(p) {
                continue;
            }
            if changes.contains(p) && candidates.contains(&p.name) {
                first.insert(p.name.clone());
            } else if let Some(children) = self.links.get(p) {
                work.extend(children);
            }
        }
        first
    }

    // Label each changed coordinate by the frontiers which can reach it.
    // Walk through shared nodes as a changed request can affect their optional edges.
    fn ownership(&self, changes: &Set<Package>, heads: &Set<String>) -> Map<Package, Set<String>> {
        let mut map = Map::<_, Set<_>>::new();
        for p in changes.iter().filter(|p| heads.contains(&p.name)) {
            let mut work = vec![p];
            let mut seen = Set::new();
            while let Some(node) = work.pop() {
                if !seen.insert(node) {
                    continue;
                }
                if changes.contains(node) {
                    map.entry(node.clone()).or_default().insert(p.name.clone());
                }
                if let Some(next) = self.links.get(node) {
                    work.extend(next);
                }
            }
        }
        map
    }
}

#[derive(Serialize, Debug, Clone, PartialEq, Eq)]
pub struct Axis {
    pub name: String,
    pub heads: Vec<String>,
    pub before: Vec<Package>,
    pub after: Vec<Package>,
}

pub struct Space {
    pub axes: Vec<Axis>,
    pub fixed: Vec<Package>,
    pub conservative: bool,
}

fn unique(packages: &Set<Package>) -> Set<String> {
    let mut names = Map::<String, usize>::new();
    for p in packages {
        *names.entry(p.name.clone()).or_default() += 1;
    }
    names
        .into_iter()
        .filter_map(|(n, c)| (c == 1).then_some(n))
        .collect()
}

impl Space {
    pub fn infer(a: &Graph, b: &Graph, client: &Package) -> Result<Self> {
        let old = a.lock.packages.keys().cloned().collect::<Set<_>>();
        let new = b.lock.packages.keys().cloned().collect::<Set<_>>();
        let fixed = old.intersection(&new).cloned().collect::<Vec<_>>();
        let removed = old.difference(&new).cloned().collect::<Set<_>>();
        let added = new.difference(&old).cloned().collect::<Set<_>>();
        ensure(
            !removed.is_empty() || !added.is_empty(),
            "no registry package change reaches the selected client",
        )?;
        let coordinates = added
            .iter()
            .map(|p| (&p.name, &p.version))
            .collect::<Set<_>>();
        ensure(
            !removed
                .iter()
                .any(|p| coordinates.contains(&(&p.name, &p.version))),
            "checksum changed for an unchanged release",
        )?;
        let pairs = unique(&removed)
            .intersection(&unique(&added))
            .cloned()
            .collect();
        let left = a.entries(client, &removed, &pairs);
        let right = b.entries(client, &added, &pairs);
        let heads = left.intersection(&right).cloned().collect::<Set<_>>();
        ensure(
            heads.len() <= 60,
            "over 60 release groups reach this client, narrow the lockfile comparison",
        )?;
        let mut links = a.ownership(&removed, &heads);
        links.extend(b.ownership(&added, &heads));
        // A changed node with no cut ancestor can be caused by feature
        // unification in another branch. Never assign it to a guessed parent.
        if heads.is_empty() || links.len() != removed.len() + added.len() {
            return Ok(Self {
                axes: vec![Axis {
                    name: "all_updates".into(),
                    heads: heads.into_iter().collect(),
                    before: removed.into_iter().collect(),
                    after: added.into_iter().collect(),
                }],
                fixed,
                conservative: true,
            });
        }
        // Merge overlapping affected subgraphs. No coordinate can switch twice.
        let mut components = heads
            .iter()
            .map(|h| Set::from([h.clone()]))
            .collect::<Vec<_>>();
        for owners in links.values().filter(|s| s.len() > 1) {
            let mut union = Set::new();
            components.retain(|s| {
                if s.is_disjoint(owners) {
                    true
                } else {
                    union.extend(s.iter().cloned());
                    false
                }
            });
            components.push(union);
        }
        components.sort();
        let mut axes = Vec::new();
        for group in components {
            let select = |set: &Set<Package>| {
                set.iter()
                    .filter(|p| !links[*p].is_disjoint(&group))
                    .cloned()
                    .collect()
            };
            let heads = group.iter().cloned().collect::<Vec<_>>();
            let name = heads.join("+");
            axes.push(Axis {
                name,
                heads,
                before: select(&removed),
                after: select(&added),
            });
        }
        Ok(Self {
            axes,
            fixed,
            conservative: false,
        })
    }

    pub fn full(&self) -> u64 {
        (1 << self.axes.len()) - 1
    }

    pub fn assemble(&self, a: &Graph, b: &Graph, mask: u64) -> (String, Set<Package>) {
        let mut blocks = Map::new();
        for p in &self.fixed {
            blocks.insert(p.clone(), &a.lock.packages[p]);
        }
        for (i, axis) in self.axes.iter().enumerate() {
            let (packages, source) = if mask & (1 << i) == 0 {
                (&axis.before, a)
            } else {
                (&axis.after, b)
            };
            for p in packages {
                blocks.insert(p.clone(), &source.lock.packages[p]);
            }
        }
        let text = match mask {
            0 => a.lock.text.clone(),
            m if m == self.full() => b.lock.text.clone(),
            _ => a.lock.mix(blocks.values().copied()),
        };
        (text, blocks.into_keys().collect())
    }
}
