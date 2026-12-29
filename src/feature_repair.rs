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
        if self.client != after.client {
            return vec![];
        }
        let mut requests = vec![];
        for origin in &self.normal {
            let Some(new) = after.unit(&origin.package, &origin.version) else {
                continue;
            };
            let features: Vec<_> = origin
                .features
                .iter()
                .filter(|f| valid_name(f) && !new.features.contains(f))
                .take(LIMIT)
                .cloned()
                .collect();
            if !features.is_empty() {
                requests.push(Request {
                    package: origin.package.clone(),
                    version: origin.version.clone(),
                    features,
                });
            }
        }
        requests
    }
}

#[derive(Debug, Clone, Serialize, Eq, PartialEq, Ord, PartialOrd)]
pub struct Request {
    pub package: String,
    pub version: String,
    pub features: Vec<String>,
}

impl Request {
    fn subset(&self, features: Vec<String>) -> Self {
        Self {
            package: self.package.clone(),
            version: self.version.clone(),
            features,
        }
    }

    fn without(&self, i: usize) -> Self {
        let mut features = self.features.clone();
        features.remove(i);
        self.subset(features)
    }

    pub(crate) fn augment(&self, manifest: &str) -> Result<String> {
        let header = "\n[dependencies]\n";
        if manifest.matches(header).count() != 1 || self.features.is_empty() {
            return Err("missing or ambiguous witness dependencies".into());
        }
        let line = format!(
            "{header}branchline_restore = {{ package = {}, version = {}, default-features = false, features = {} }}\n",
            quoted(&self.package), quoted(&format!("={}", self.version)), serde_json::to_string(&self.features)?,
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
    /// For a joint request each listed run omits the corresponding feature.
    pub omissions: Vec<usize>,
    /// Previously locked registry packages reached again via optional edges.
    pub reactivated: Vec<String>,
}

// Cargo regenerates the root dependency list and may activate optional edges
// among already locked packages. Preserve the name, version, source and checksum
// of every original package. Fail closed on lockfile syntax outside Cargo's canonical form.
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

#[cfg(test)]
fn same_packages(a: &[u8], b: &[u8]) -> bool {
    matches!((coordinates(a),coordinates(b)), (Some(a),Some(b)) if a == b)
}

// An intervention may reactivate an optional crate from the baseline. It
// cannot upgrade an existing package, drop one, or introduce a third source.
fn additions(origin: &[u8], current: &[u8], old: &[u8]) -> Option<Vec<String>> {
    let (a, b, c) = (
        coordinates(origin)?,
        coordinates(current)?,
        coordinates(old)?,
    );
    if a.iter().any(|p| b.binary_search(p).is_err()) {
        return None;
    }
    let mut extra = vec![];
    for package in b {
        if a.binary_search(&package).is_ok() {
            continue;
        }
        if c.binary_search(&package).is_err()
            || !package.contains(&format!("\nsource = \"{REGISTRY}\""))
            || !package.contains("\nchecksum = \"")
        {
            return None;
        }
        let mut lines = package.lines();
        let name = lines.next()?.strip_prefix("name = \"")?.strip_suffix('"')?;
        let version = lines
            .next()?
            .strip_prefix("version = \"")?
            .strip_suffix('"')?;
        if !valid_name(name) || !valid_name(version) {
            return None;
        }
        extra.push(format!("{name} {version}"));
    }
    extra.sort_unstable();
    Some(extra)
}

fn save(
    runner: &Runner,
    request: &Request,
    root: &Path,
    side: &str,
    dest: &str,
    id: usize,
) -> Result<()> {
    let sibling = root.join(side);
    let dir = root.join(dest);
    let old = fs::read_to_string(sibling.join("Cargo.toml"))?;
    fs::create_dir(&dir)?;
    fs::create_dir(dir.join("src"))?;
    fs::copy(sibling.join("src/lib.rs"), dir.join("src/lib.rs"))?;
    fs::write(dir.join("Cargo.toml"), request.augment(&old)?)?;
    fs::write(dir.join("Cargo.lock"), runner.lock(id)?)?;
    Ok(())
}

struct Search<'a> {
    family: &'a Family,
    runner: &'a mut Runner,
    witness: &'a Witness,
    client: usize,
    revision: usize,
    target: usize,
    // Only identical explicit requests in this one immutable witness can repeat.
    probes: BTreeMap<Request, Option<usize>>,
}

impl Search<'_> {
    fn attempt(&mut self, before: bool, request: Option<&Request>) -> Result<Option<usize>> {
        let (r, original) = if before {
            (0, self.witness.before)
        } else {
            (self.revision, self.witness.after)
        };
        let mut build = Build::new(
            r,
            self.target,
            self.witness.mask,
            vec![],
            if request.is_some() {
                "feature-check"
            } else {
                "feature-withdraw"
            },
        );
        build.client = Some(self.client);
        build.project = self.family.clients[self.client].project.as_ref();
        build.package = Some(&self.family.paths[r]);
        build.lock_from = Some(original);
        build.request = request;
        let Some(id) = self.runner.check(self.family, build)? else {
            return Ok(None);
        };
        self.runner.discard_feature_artifacts(id)?;
        let observed = &self.runner.runs[id];
        let reference = &self.runner.runs[original];
        if observed.status == Status::Unknown
            || observed.dependency_edge != reference.dependency_edge
            || observed.resolved != reference.resolved
        {
            return Ok(None);
        }
        let (Some(found), Some(expected)) =
            (&observed.project_features, &reference.project_features)
        else {
            return Ok(None);
        };
        if found.client != expected.client {
            return Ok(None);
        }
        if let Some(request) = request {
            let Some(unit) = found.unit(&request.package, &request.version) else {
                return Ok(None);
            };
            if !request.features.iter().all(|f| unit.features.contains(f))
                || additions(
                    &self.runner.lock(original)?,
                    &self.runner.lock(id)?,
                    &self.runner.lock(self.witness.before)?,
                )
                .is_none()
                || (before && (expected != found || observed.status != Status::Pass))
            {
                return Ok(None);
            }
        } else if expected != found
            || observed.status != Status::Fail
            || !self.runner.same_lock(id, original)
            || !observed.diagnostics.contains(&self.witness.diagnostic)
        {
            return Ok(None);
        }
        Ok(Some(id))
    }

    fn probe(&mut self, request: &Request) -> Result<Option<usize>> {
        if let Some(result) = self.probes.get(request) {
            return Ok(*result);
        }
        // Leave room for the baseline and the withdrawal.
        if self.runner.left() < 3 || self.probes.len() >= 32 {
            return Ok(None);
        }
        let id = self.attempt(false, Some(request))?;
        self.probes.insert(request.clone(), id);
        Ok(id)
    }

    fn minimize(&mut self, mut selected: Request, mut passing: usize) -> Result<Option<Repair>> {
        // Revisit every deletion after a successful shrink. Do not assume
        // monotonicity: a smaller set may enable a different cfg expression.
        let mut omissions = vec![];
        'again: while selected.features.len() > 1 {
            omissions.clear();
            let mut incomplete = false;
            for i in (0..selected.features.len()).rev() {
                let smaller = selected.without(i);
                let Some(id) = self.probe(&smaller)? else {
                    incomplete = true;
                    continue;
                };
                if self.runner.runs[id].status == Status::Pass {
                    passing = id;
                    selected = smaller;
                    omissions.clear();
                    continue 'again;
                }
                omissions.push(id);
            }
            if incomplete {
                return Ok(None);
            }
            break;
        }
        omissions.reverse();
        let Some(old) = self.attempt(true, Some(&selected))? else {
            return Ok(None);
        };
        let Some(withdrawn) = self.attempt(false, None)? else {
            return Ok(None);
        };
        let reactivated = additions(
            &self.runner.lock(self.witness.after)?,
            &self.runner.lock(passing)?,
            &self.runner.lock(self.witness.before)?,
        )
        .ok_or("restored package inventory drift")?;
        let root = self.runner.out.join(&self.witness.path);
        save(
            self.runner,
            &selected,
            &root,
            "after",
            "feature-after",
            passing,
        )?;
        save(
            self.runner,
            &selected,
            &root,
            "before",
            "feature-before",
            old,
        )?;
        for (i, id) in omissions.iter().enumerate() {
            save(
                self.runner,
                &selected.without(i),
                &root,
                "after",
                &format!("feature-minus-{i}"),
                *id,
            )?;
        }
        Ok(Some(Repair {
            request: selected,
            checks: [passing, old, withdrawn],
            omissions,
            reactivated,
        }))
    }
}

pub(crate) fn test(
    f: &Family,
    runner: &mut Runner,
    w: &Witness,
    client: usize,
    revision: usize,
    target: usize,
) -> Result<Option<Repair>> {
    let (Some(before), Some(after)) = (
        &runner.runs[w.before].project_features,
        &runner.runs[w.after].project_features,
    ) else {
        return Ok(None);
    };
    let groups = before.lost(after);
    let mut search = Search {
        family: f,
        runner,
        witness: w,
        client,
        revision,
        target,
        probes: BTreeMap::new(),
    };
    for group in groups {
        // Try specific requests before the default feature bundle. If none
        // succeeds, test the combined loss and seek a one-deletion minimum.
        let mut choices: Vec<_> = group
            .features
            .iter()
            .map(|f| group.subset(vec![f.clone()]))
            .collect();
        choices.sort_by_key(|r| r.features[0] == "default");
        if group.features.len() > 1 {
            choices.push(group)
        }
        for candidate in choices {
            if let Some(id) = search.probe(&candidate)? {
                if search.runner.runs[id].status == Status::Pass {
                    if let Some(proof) = search.minimize(candidate, id)? {
                        return Ok(Some(proof));
                    }
                }
            }
        }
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
