//! Project feature equivalence using edges declared by Cargo.
//! Observed feature unions alone are never a proof of implication.
use crate::guard::{Bdd, Id, NO, YES};
use serde::Serialize;
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Debug, Clone, Serialize, serde::Deserialize)]
pub struct Closure {
    pub defaults: bool,
    pub edges: BTreeMap<String, Vec<String>>,
    pub resolved: Vec<String>,
}

impl Closure {
    pub fn new(package: &Value, node: &Value, defaults: bool) -> Option<Self> {
        let mut edges: BTreeMap<String, Vec<String>> =
            serde_json::from_value(package["features"].clone()).ok()?;
        let names: BTreeSet<_> = edges.keys().cloned().collect();
        for list in edges.values_mut() {
            // Keep only edges to other features of this package. In particular
            // dep:name and dependency?/feature can never prove local activation.
            list.retain(|name| !name.contains([':', '/', '?']) && names.contains(name));
            list.sort();
            list.dedup();
        }
        Some(Self {
            defaults,
            edges,
            resolved: serde_json::from_value(node["features"].clone()).ok()?,
        })
    }

    fn reachable<'a>(&'a self, name: &'a str) -> BTreeSet<&'a str> {
        let mut seen = BTreeSet::new();
        let mut work = vec![name];
        while let Some(next) = work.pop() {
            if seen.insert(next) {
                if let Some(edges) = self.edges.get(next) {
                    work.extend(edges.iter().map(String::as_str));
                }
            }
        }
        seen
    }

    /// The entire preimage of the representative's effective local features.
    /// Equality on the requestable names suffices: each set of requests is
    /// contained in the closure of the other, so both closures are equal.
    pub fn class(&self, bdd: &mut Bdd, names: &[String], mask: u64) -> Option<Id> {
        // An absent name belongs to a sibling library. Its only reachable
        // feature is itself, so this class necessarily keeps it off.
        if names.is_empty()
            || names
                .iter()
                .enumerate()
                .any(|(i, name)| mask & (1 << i) != 0 && !self.edges.contains_key(name))
        {
            return None;
        }
        let defaults = if self.defaults && self.edges.contains_key("default") {
            self.reachable("default")
        } else {
            BTreeSet::new()
        };
        let mut enabled: Vec<_> = names
            .iter()
            .map(|n| {
                if defaults.contains(n.as_str()) {
                    YES
                } else {
                    NO
                }
            })
            .collect();
        for (i, name) in names.iter().enumerate() {
            let active = self.reachable(name);
            let var = bdd.var(i);
            for (j, downstream) in names.iter().enumerate() {
                if active.contains(downstream.as_str()) {
                    enabled[j] = bdd.or(enabled[j], var);
                }
            }
        }
        let mut result = YES;
        for (i, predicate) in enabled.into_iter().enumerate() {
            result = if bdd.holds(predicate, mask) {
                if !self.resolved.contains(&names[i]) {
                    return None;
                }
                bdd.and(result, predicate)
            } else {
                bdd.minus(result, predicate)
            };
        }
        Some(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn transitive_edges_and_cycles_cannot_cross_weak_dependency_edges() {
        let package = json!({"features":{
            "default":["std"],"std":[],"full":["chain","x?/unrelated","dep:unrelated"],
            "chain":["peer"],"peer":["chain"],"unrelated":[]
        }});
        let node = json!({"features":["default","std","full","chain","peer","unrelated"]});
        let cert = Closure::new(&package, &node, true).unwrap();
        let names: Vec<_> = ["std", "full", "peer", "unrelated"]
            .map(str::to_owned)
            .into();
        let mut bdd = Bdd::new(&names);
        for mask in 0..16 {
            let region = cert.class(&mut bdd, &names, mask).unwrap();
            for m in 0..16 {
                let expected = |x: u64| x | 1 | if x & 2 != 0 { 4 } else { 0 };
                assert_eq!(bdd.holds(region, m), expected(m) == expected(mask));
            }
        }
        let extra = vec!["std".to_owned(), "exclusive_to_another_client".to_owned()];
        let mut b = Bdd::new(&extra);
        let class = cert.class(&mut b, &extra, 0).unwrap();
        assert!(b.holds(class, 1));
        assert!(!b.holds(class, 2));
        assert!(cert.class(&mut b, &extra, 2).is_none());
        let no_evidence = Closure::new(&package, &json!({"features":[]}), true).unwrap();
        assert!(no_evidence.class(&mut bdd, &names, 2).is_none());
    }
}
