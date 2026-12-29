//! Find a direct dependency feature lost through Cargo feature unification.
//! The tree chooses candidates. Only independent compiler checks can accept one.
use crate::{
    compiler::{quoted, Build, Runner, Status},
    evidence::Witness,
    model::{valid_name, Family},
    Result,
};
use serde::Serialize;
use serde_json::Value;
use std::{collections::BTreeMap, fs, path::Path};

const REGISTRY: &str = "registry+https://github.com/rust-lang/crates.io-index";
const LIMIT: usize = 8;

#[derive(Clone, Debug, Serialize, Eq, PartialEq)]
struct Unit {
    package: String,
    version: String,
    features: Vec<String>,
    #[serde(skip)]
    id: String,
    #[serde(skip)]
    seen: usize,
}

#[derive(Clone, Debug, Serialize, Eq, PartialEq)]
pub struct Observation {
    client: Vec<String>,
    normal: Vec<Unit>,
}

fn flags(s: &str) -> Vec<String> {
    let mut v: Vec<_> = s
        .split(',')
        .filter(|f| !f.is_empty())
        .map(str::to_owned)
        .collect();
    v.sort();
    v
}

impl Observation {
    // Metadata identifies the source but can conflate host and target features.
    // Use the normal-only tree for flags and require a matching compiler artifact.
    pub(crate) fn new(data: &Value, client: &str, active: Vec<(&str, &str)>) -> Option<Self> {
        let mut eligible = BTreeMap::new();
        for pkg in data["packages"].as_array()? {
            if pkg["source"] != REGISTRY {
                continue;
            }
            let package = pkg["name"].as_str()?;
            let version = pkg["version"].as_str()?;
            if !valid_name(package)
                || !valid_name(version)
                || package == "branchline_subject"
                || pkg["targets"].as_array()?.iter().any(|t| {
                    t["kind"]
                        .as_array()
                        .is_some_and(|k| k.iter().any(|v| v == "proc-macro"))
                })
            {
                continue;
            }
            let label = format!("{package} v{version}");
            let mut matches = active.iter().filter(|(name, _)| *name == label);
            let Some((_, selected)) = matches.next() else {
                continue;
            };
            let unit = Unit {
                package: package.to_owned(),
                version: version.to_owned(),
                features: flags(selected),
                id: pkg["id"].as_str()?.to_owned(),
                seen: 0,
            };
            // Do not guess which release or alias supplied a feature.
            eligible
                .entry(package)
                .and_modify(|v| *v = None)
                .or_insert_with(|| matches.next().is_none().then_some(unit));
        }
        Some(Self {
            client: flags(client),
            normal: eligible.into_values().flatten().collect(),
        })
    }

    pub(crate) fn observe(&mut self, event: &Value) {
        for unit in &mut self.normal {
            if event["package_id"] != unit.id {
                continue;
            }
            unit.seen += 1;
            let features = serde_json::from_value::<Vec<String>>(event["features"].clone());
            if !features.is_ok_and(|mut flags| {
                flags.sort();
                flags == unit.features
            }) {
                unit.seen += 1;
            }
        }
    }

    pub(crate) fn finish(&mut self) {
        self.normal.retain(|unit| unit.seen == 1);
    }

    fn unit(&self, package: &str, version: &str) -> Option<&Unit> {
        self.normal
            .iter()
            .find(|u| u.package == package && u.version == version)
    }

    fn lost(&self, after: &Self) -> Vec<Request> {
        let mut requests = vec![];
        if self.client != after.client {
            return requests;
        }
        for origin in &self.normal {
            let Some(new) = after.unit(&origin.package, &origin.version) else {
                continue;
            };
            for feature in &origin.features {
                if valid_name(feature) && !new.features.contains(feature) {
                    requests.push(Request {
                        package: origin.package.clone(),
                        version: origin.version.clone(),
                        feature: feature.clone(),
                    });
                }
            }
        }
        // Prefer a single specific feature to the whole default bundle.
        requests.sort_by_key(|r| r.feature == "default");
        requests
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct Request {
    pub package: String,
    pub version: String,
    pub feature: String,
}

impl Request {
    pub(crate) fn augment(&self, manifest: &str) -> Result<String> {
        let header = "\n[dependencies]\n";
        if manifest.matches(header).count() != 1 {
            return Err("missing or ambiguous witness dependencies".into());
        }
        let line = format!(
            "{header}branchline_restore = {{ package = {}, version = {}, default-features = false, features = [{}] }}\n",
            quoted(&self.package), quoted(&format!("={}", self.version)), quoted(&self.feature),
        );
        Ok(manifest.replacen(header, &line, 1))
    }
}

#[derive(Debug, Serialize)]
pub struct Repair {
    pub request: Request,
    /// Upgraded package with the request, old package with the same request,
    /// then original upgraded package without the request. All fresh targets.
    pub checks: [usize; 3],
}

// Cargo regenerates the root dependency list and may activate optional edges
// among already locked packages. Reject any coordinate, source or checksum
// difference. Fail closed on lockfile syntax outside Cargo's canonical form.
fn coordinates(bytes: &[u8]) -> Option<Vec<&str>> {
    let text = std::str::from_utf8(bytes).ok()?;
    let (header, pkgs) = text.split_once("[[package]]\n")?;
    if !header
        .lines()
        .any(|s| matches!(s, "version = 3" | "version = 4"))
    {
        return None;
    }
    let mut out = vec![];
    for block in pkgs.split("[[package]]\n") {
        let header = block
            .split_once("dependencies = [\n")
            .map_or(block, |(h, _)| h)
            .trim();
        if !header.starts_with("name = \"")
            || !header.contains("\nversion = \"")
            || header.contains("[[")
        {
            return None;
        }
        out.push(header);
    }
    out.sort_unstable();
    Some(out)
}

fn same_packages(a: &[u8], b: &[u8]) -> bool {
    matches!((coordinates(a),coordinates(b)), (Some(a),Some(b)) if a == b)
}

fn save(runner: &Runner, request: &Request, root: &Path, side: &str, id: usize) -> Result<()> {
    let sibling = root.join(side);
    let dir = root.join(format!("feature-{side}"));
    let old = fs::read_to_string(sibling.join("Cargo.toml"))?;
    fs::create_dir(&dir)?;
    fs::create_dir(dir.join("src"))?;
    fs::copy(sibling.join("src/lib.rs"), dir.join("src/lib.rs"))?;
    fs::write(dir.join("Cargo.toml"), request.augment(&old)?)?;
    fs::write(dir.join("Cargo.lock"), runner.lock(id)?)?;
    Ok(())
}

pub(crate) fn test(
    f: &Family,
    runner: &mut Runner,
    w: &Witness,
    client: usize,
    revision: usize,
    target: usize,
) -> Result<Option<Repair>> {
    let Some(project) = &f.clients[client].project else {
        return Ok(None);
    };
    let (Some(before), Some(after)) = (
        &runner.runs[w.before].project_features,
        &runner.runs[w.after].project_features,
    ) else {
        return Ok(None);
    };
    'candidate: for request in before.lost(after).into_iter().take(LIMIT) {
        if runner.left() < 3 {
            break;
        }
        let mut checks = [0; 3];
        for (i, (r, original)) in [(revision, w.after), (0, w.before), (revision, w.after)]
            .into_iter()
            .enumerate()
        {
            let restore = i < 2;
            let mut b = Build::new(
                r,
                target,
                w.mask,
                vec![],
                if restore {
                    "feature-check"
                } else {
                    "feature-withdraw"
                },
            );
            b.client = Some(client);
            b.project = Some(project);
            b.package = Some(&f.paths[r]);
            b.lock_from = Some(original);
            b.request = restore.then_some(&request);
            let id = runner
                .check(f, b)?
                .ok_or("feature intervention budget exhausted")?;
            let observed = &runner.runs[id];
            let reference = &runner.runs[original];
            if observed.status != if restore { Status::Pass } else { Status::Fail }
                || observed.dependency_edge != reference.dependency_edge
                || observed.resolved != reference.resolved
            {
                continue 'candidate;
            }
            let (Some(found), Some(expected)) =
                (&observed.project_features, &reference.project_features)
            else {
                continue 'candidate;
            };
            let Some(selected) = found.unit(&request.package, &request.version) else {
                continue 'candidate;
            };
            if found.client != expected.client
                || selected.features.contains(&request.feature) != restore
            {
                continue 'candidate;
            }
            if restore {
                if !same_packages(&runner.lock(original)?, &runner.lock(id)?)
                    || (i == 1 && expected != found)
                {
                    continue 'candidate;
                }
            } else if expected != found
                || !runner.same_lock(id, original)
                || !observed.diagnostics.contains(&w.diagnostic)
            {
                continue 'candidate;
            }
            checks[i] = id;
        }
        let root = runner.out.join(&w.path);
        save(runner, &request, &root, "after", checks[0])?;
        save(runner, &request, &root, "before", checks[1])?;
        return Ok(Some(Repair { request, checks }));
    }
    Ok(None)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn only_one_matching_artifact_counts() {
        let graph = json!({"packages":[{"id":"serde-id","name":"serde","version":"1.0.230","source":REGISTRY,"targets":[{"kind":["lib"]}]}]});
        let event = json!({"package_id":"serde-id","features":["std","derive"]});
        for n in 0..=2 {
            let mut obs =
                Observation::new(&graph, "", vec![("serde v1.0.230", "derive,std")]).unwrap();
            for _ in 0..n {
                obs.observe(&event)
            }
            obs.finish();
            assert_eq!(!obs.normal.is_empty(), n == 1);
        }
        let mut wrong = Observation::new(&graph, "", vec![("serde v1.0.230", "std")]).unwrap();
        wrong.observe(&event);
        wrong.finish();
        assert!(wrong.normal.is_empty());
    }

    #[test]
    fn locked_coordinates_include_checksums() {
        let lock =
            "version = 4\n\n[[package]]\nname = \"flags\"\nversion = \"1.0.0\"\nchecksum = \"1\"\n";
        let with_edge = format!("{lock}dependencies = [\n \"derive\",\n]\n");
        assert!(same_packages(lock.as_bytes(), with_edge.as_bytes()));
        for edit in [
            lock.replace("1.0.0", "1.0.1"),
            lock.replace("\"1\"", "\"2\""),
            String::new(),
        ] {
            assert!(!same_packages(with_edge.as_bytes(), edit.as_bytes()));
        }
    }
}
