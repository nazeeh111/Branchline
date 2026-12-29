//! Match normal Cargo feature requests to compiled library artifacts.
//! A target-specific tree establishes demand. The build confirms its execution.
use super::{axes::Graph, ensure, lock::Package, Result};
use serde_json::Value;
use std::{
    collections::{BTreeMap as Map, BTreeSet as Set},
    path::PathBuf,
};

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Unit {
    pub package: Package,
    pub enabled: Vec<String>,
    pub available: Set<String>,
    pub root: PathBuf,
    pub direct: bool,
}

#[derive(Default, Debug, PartialEq, Eq)]
pub struct Footprint {
    pub flags: Vec<String>,
    pub units: Map<Package, Unit>,
}

pub fn declarations(data: &Value) -> Map<String, (PathBuf, Set<String>)> {
    let mut result = Map::new();
    for package in data["packages"].as_array().into_iter().flatten() {
        if let (Some(id), Some(file), Some(flags)) = (
            package["id"].as_str(),
            package["manifest_path"].as_str(),
            package["features"].as_object(),
        ) {
            let mut root = PathBuf::from(file);
            if root.pop() {
                result.insert(id.to_string(), (root, flags.keys().cloned().collect()));
            }
        }
    }
    result
}

pub fn normal(tree: &str) -> Map<String, Set<Vec<String>>> {
    let mut units = Map::<String, Set<Vec<String>>>::new();
    for line in tree.lines() {
        let Some((name, raw)) = line
            .trim_end_matches(" (*)")
            .strip_suffix('|')
            .and_then(|x| x.rsplit_once('\t'))
        else {
            continue;
        };
        let mut flags: Vec<_> = raw
            .split(',')
            .filter(|f| !f.is_empty())
            .map(str::to_owned)
            .collect();
        flags.sort();
        units.entry(name.to_string()).or_default().insert(flags);
    }
    units
}

pub fn label(p: &Package) -> String {
    format!("{} v{}", p.name, p.version)
}

pub fn active(tree: &Map<String, Set<Vec<String>>>, package: &Package) -> Result<Vec<String>> {
    let rows = tree
        .get(&label(package))
        .ok_or("dependency absent in normal tree")?;
    ensure(rows.len() == 1, "ambiguous features in normal tree")?;
    Ok(rows.first().expect("one feature list").clone())
}

pub fn measure(
    graph: &Graph,
    client: &Package,
    tree: &Map<String, Set<Vec<String>>>,
    log: &str,
    flags: Vec<String>,
) -> Result<Footprint> {
    let mut units = Map::new();
    let mut ambiguous = Set::new();
    for line in log.lines() {
        let item: Value = serde_json::from_str(line)?;
        if item["reason"] != "compiler-artifact"
            || !item["target"]["kind"]
                .as_array()
                .is_some_and(|ks| ks.iter().any(|k| k == "lib" || k == "rlib"))
        {
            continue;
        }
        let Some(id) = item["package_id"].as_str() else {
            continue;
        };
        let Some(p) = graph.identities.get(id) else {
            continue;
        };
        if p == client || ambiguous.contains(p) {
            continue;
        }
        if units.remove(p).is_some() {
            ambiguous.insert(p.clone());
            continue;
        }
        let Ok(enabled) = active(tree, p) else {
            continue;
        };
        let mut observed: Vec<String> = serde_json::from_value(item["features"].clone())?;
        observed.sort();
        if observed != enabled {
            ambiguous.insert(p.clone());
            continue;
        }
        let Some((root, available)) = graph.declared.get(id) else {
            continue;
        };
        let direct = graph.links.get(client).is_some_and(|ds| ds.contains(p));
        units.insert(
            p.clone(),
            Unit {
                package: p.clone(),
                enabled,
                available: available.clone(),
                root: root.clone(),
                direct,
            },
        );
    }
    Ok(Footprint { flags, units })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn repeated_edges_can_agree_but_distinct_feature_sets_are_ambiguous() {
        let p = Package {
            name: "shared".into(),
            version: "2.0.1".into(),
            checksum: "a".repeat(64),
        };
        let same = normal("shared v2.0.1\ty,x|\nshared v2.0.1\tx,y| (*)\n");
        assert_eq!(active(&same, &p).unwrap(), ["x", "y"]);
        assert!(active(&normal("shared v2.0.1\ty|\nshared v2.0.1\tx|"), &p).is_err());
    }
}
