//! The input contract and the compiler query isolation boundary.
use crate::{
    guard::{Bdd, Id, NO},
    Result,
};
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
};
use syn::visit::{self, Visit};

fn always() -> String {
    "true".into()
}
fn host() -> Vec<String> {
    vec!["host".into()]
}
fn yes() -> bool {
    true
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Plan {
    pub schema: u32,
    pub package: String,
    pub revisions: Vec<Revision>,
    #[serde(default)]
    pub features: Vec<String>,
    #[serde(default = "always")]
    pub support: String,
    #[serde(default = "host")]
    pub targets: Vec<String>,
    #[serde(default = "yes")]
    pub default_features: bool,
    #[serde(default)]
    pub forward: BTreeMap<String, String>,
    #[serde(default)]
    pub probes: Vec<Probe>,
    #[serde(default)]
    pub consumers: Vec<Consumer>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Revision {
    pub id: String,
    pub path: PathBuf,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Probe {
    pub id: String,
    #[serde(default = "always")]
    pub when: String,
    pub body: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub origin: Option<Origin>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Origin {
    pub rule: String,
    pub symbol: String,
    pub before: Option<String>,
    pub after: Option<String>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Project {
    pub package: String,
    pub path: PathBuf,
    #[serde(default = "yes")]
    pub default_features: bool,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Consumer {
    pub id: String,
    #[serde(default = "always")]
    pub support: String,
    #[serde(default)]
    pub probes: Vec<String>,
    /// A real Rust library root is always passed straight through to Cargo.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source: Option<PathBuf>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub project: Option<Project>,
}

pub struct Client {
    pub id: String,
    pub support: Id,
    pub unsafe_region: Id,
    pub source_partition: Option<crate::source::Partition>,
    pub demands: BTreeMap<usize, Id>,
    pub source: Option<PathBuf>,
    pub project: Option<Project>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Query {
    pub id: usize,
    pub body: String,
    pub aliases: Vec<String>,
    pub barrier: Option<String>,
}

pub struct Family {
    pub plan: Plan,
    pub paths: Vec<PathBuf>,
    pub bdd: Bdd,
    pub queries: Vec<Query>,
    pub clients: Vec<Client>,
    pub forward: BTreeMap<String, Id>,
    pub support: Id,
}

pub fn valid_name(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 128
        && s.as_bytes()[0].is_ascii_alphanumeric()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_-+.".contains(&b))
}

fn unique<'a>(what: &str, names: impl Iterator<Item = &'a str>) -> Result<()> {
    let mut seen = BTreeSet::new();
    for s in names {
        if !valid_name(s) || !seen.insert(s) {
            return Err(format!("invalid or duplicate {what} name {s:?}").into());
        }
    }
    Ok(())
}

impl Plan {
    pub fn read(path: &Path) -> Result<Self> {
        let plan: Self = serde_json::from_slice(&fs::read(path)?)?;
        Ok(plan)
    }
    pub fn validate(&self) -> Result<()> {
        if self.schema != 1 {
            return Err("expected Branchline plan schema 1".into());
        }
        if !valid_name(&self.package) {
            return Err("invalid package".into());
        }
        if !(2..=64).contains(&self.revisions.len()) {
            return Err("specify one baseline and 1 to 63 proposed revisions".into());
        }
        if !(1..=16).contains(&self.targets.len()) {
            return Err("expected 1 to 16 targets".into());
        }
        if self.features.len() > 48
            || self
                .features
                .iter()
                .any(|s| matches!(s.as_str(), "true" | "false" | "default"))
        {
            return Err("at most 48 local features, excluding true, false and default".into());
        }
        if self.probes.len() > 4096 || self.consumers.len() > 256 {
            return Err("maximum 4096 probes and 256 consumers per plan".into());
        }
        unique("revision", self.revisions.iter().map(|r| r.id.as_str()))?;
        unique("target", self.targets.iter().map(String::as_str))?;
        unique("feature", self.features.iter().map(String::as_str))?;
        unique(
            "dependency feature",
            self.forward.keys().map(String::as_str),
        )?;
        unique("probe", self.probes.iter().map(|p| p.id.as_str()))?;
        unique("consumer", self.consumers.iter().map(|c| c.id.as_str()))?;
        Ok(())
    }
    pub fn resolve(&self, base: &Path) -> Result<Vec<PathBuf>> {
        self.revisions
            .iter()
            .map(|r| {
                let dir = base
                    .join(&r.path)
                    .canonicalize()
                    .map_err(|e| format!("revision {} at {}: {e}", r.id, r.path.display()))?;
                if !dir.join("Cargo.toml").is_file() {
                    return Err(format!("no Cargo.toml at {}", dir.display()).into());
                }
                Ok(dir)
            })
            .collect()
    }
}

impl Family {
    pub fn load(path: &Path) -> Result<Self> {
        let base = path.parent().unwrap_or(Path::new("."));
        Self::compile(Plan::read(path)?, base)
    }
    pub fn compile(plan: Plan, base: &Path) -> Result<Self> {
        plan.validate()?;
        let bdd = Bdd::new(&plan.features);
        Self::bind(plan, Some(base), bdd)
    }

    /// Validate a recorded plan without accessing any recorded filesystem path.
    pub(crate) fn from_record(plan: Plan) -> Result<Self> {
        plan.validate()?;
        let bdd = Bdd::new(&plan.features);
        Self::bind(plan, None, bdd)
    }

    /// Rebuild the declared probe, support and forwarding guards in the saved
    /// BDD. Reading a trace must never follow a checkout path in the report.
    pub(crate) fn check_bindings(family: &serde_json::Value, bdd: &mut Bdd) -> Result<()> {
        let plan: Plan = serde_json::from_value(family["plan"].clone())?;
        plan.validate()?;
        let expected = Self::bind(plan, None, std::mem::take(bdd))?;
        let clients = family["clients"].as_array().ok_or("missing clients")?;
        if serde_json::to_value(&expected.queries)? != family["queries"]
            || serde_json::to_value(&expected.forward)? != family["forward"]
            || expected.clients.len() != clients.len()
            || family["supported"]["root"] != expected.support
        {
            return Err("trace queries or feature conditions differ from the plan".into());
        }
        for (c, record) in expected.clients.iter().zip(clients) {
            if record["id"] != c.id
                || record["support"]["root"] != c.support
                || record["needs_direct"]["root"] != c.unsafe_region
                || record["demands"] != serde_json::to_value(&c.demands)?
            {
                return Err("trace consumer demands differ from the plan".into());
            }
        }
        *bdd = expected.bdd;
        Ok(())
    }

    fn bind(mut plan: Plan, base: Option<&Path>, mut bdd: Bdd) -> Result<Self> {
        let paths = match base {
            Some(dir) => plan.resolve(dir)?,
            None => vec![],
        };
        let global = bdd.parse(&plan.support)?;
        if global == NO {
            return Err("empty global support".into());
        }
        let mut forward = BTreeMap::new();
        for (feature, guard) in &plan.forward {
            forward.insert(feature.clone(), bdd.parse(guard)?);
        }
        let mut queries: Vec<Query> = Vec::new();
        let mut intern = BTreeMap::new();
        let mut bindings = BTreeMap::new();
        for p in &plan.probes {
            let guard = bdd.parse(&p.when)?;
            // Exact bytes are the identity. A digest collision must never merge queries.
            let id = *intern.entry(p.body.as_str()).or_insert_with(|| {
                let id = queries.len();
                queries.push(Query {
                    id,
                    body: p.body.clone(),
                    aliases: vec![],
                    barrier: None,
                });
                id
            });
            if queries[id].aliases.is_empty() {
                queries[id].barrier =
                    isolation(&p.body).map_err(|e| format!("probe {}: {e}", p.id))?;
            }
            queries[id].aliases.push(p.id.clone());
            bindings.insert(p.id.clone(), (id, guard));
        }
        if plan.consumers.is_empty() {
            plan.consumers.push(Consumer {
                id: "consumer".into(),
                support: always(),
                probes: plan.probes.iter().map(|p| p.id.clone()).collect(),
                source: None,
                project: None,
            });
        }
        let mut clients = vec![];
        let mut all = NO;
        for c in &plan.consumers {
            let local = bdd.parse(&c.support)?;
            let support = bdd.and(global, local);
            if support == NO {
                return Err(format!("empty support for {}", c.id).into());
            }
            all = bdd.or(all, support);
            let mut project = c.project.clone();
            if let Some(p) = &mut project {
                if let Some(dir) = base {
                    p.path = dir.join(&p.path).canonicalize()?;
                }
                if base.is_some() && !p.path.join("Cargo.toml").is_file()
                    || !valid_name(&p.package)
                    || c.source.is_some()
                    || !c.probes.is_empty()
                    || !plan.forward.is_empty()
                {
                    return Err("a project needs a Cargo package and excludes probes, source and explicit upstream forwarding".into());
                }
            }
            let source = match (&c.source, base) {
                (Some(path), Some(dir)) => Some(dir.join(path).canonicalize()?),
                _ => c.source.clone(),
            };
            if let Some(s) = &source {
                if (base.is_some() && !s.is_file()) || !c.probes.is_empty() {
                    return Err("source must be a file and excludes probes".into());
                }
            }
            unique("consumer probe", c.probes.iter().map(String::as_str))?;
            let mut demands = BTreeMap::new();
            let mut unsafe_region = if source.is_some() || project.is_some() {
                support
            } else {
                NO
            };
            for name in &c.probes {
                let &(id, when) = bindings
                    .get(name)
                    .ok_or_else(|| format!("unknown probe {name:?} in consumer {}", c.id))?;
                let region = bdd.and(when, support);
                let demand = demands.entry(id).or_insert(NO);
                *demand = bdd.or(*demand, region);
                if queries[id].barrier.is_some() {
                    unsafe_region = bdd.or(unsafe_region, region);
                }
            }
            let source_partition = base
                .and(source.as_ref())
                .map(|path| crate::source::Partition::inspect(path, &plan.features, &mut bdd));
            clients.push(Client {
                id: c.id.clone(),
                source_partition,
                support,
                unsafe_region,
                demands,
                source,
                project,
            });
        }
        // Every per-region count fits in 48 bits. A Cartesian product of
        // consumers, revisions and targets may exceed JSON's u64 value range.
        let assignments: u128 = clients
            .iter()
            .map(|c| u128::from(bdd.count(c.support)))
            .sum();
        if assignments * plan.revisions.len() as u128 * plan.targets.len() as u128
            > u64::MAX as u128
        {
            return Err("supported build count exceeds u64; split the consumers or revisions into separate plans".into());
        }
        Ok(Self {
            plan,
            paths,
            bdd,
            queries,
            clients,
            forward,
            support: all,
        })
    }
    pub fn dependency_features(&self, mask: u64) -> Vec<String> {
        self.forward
            .iter()
            .filter(|(_, g)| self.bdd.holds(**g, mask))
            .map(|(n, _)| n.clone())
            .collect()
    }
    /// One cofactor of the dependency feature vector, without enumerating local flags.
    pub fn context(&mut self, mask: u64) -> Id {
        let mut id = self.support;
        for &g in self.forward.values() {
            id = if self.bdd.holds(g, mask) {
                self.bdd.and(id, g)
            } else {
                self.bdd.minus(id, g)
            };
        }
        id
    }
    pub fn active(&self, client: usize, mask: u64) -> Vec<usize> {
        self.clients[client]
            .demands
            .iter()
            .filter(|(_, g)| self.bdd.holds(**g, mask))
            .map(|(&id, _)| id)
            .collect()
    }
}

struct Barrier(Option<String>);
impl Barrier {
    fn mark(&mut self, msg: &str) {
        self.0.get_or_insert_with(|| msg.to_owned());
    }
}
impl<'ast> Visit<'ast> for Barrier {
    fn visit_attribute(&mut self, _: &'ast syn::Attribute) {
        self.mark("attribute");
    }
    fn visit_macro(&mut self, _: &'ast syn::Macro) {
        self.mark("macro expansion");
    }
    fn visit_item(&mut self, i: &'ast syn::Item) {
        if !matches!(i, syn::Item::Use(_)) {
            self.mark("item or implementation");
        }
        visit::visit_item(self, i);
    }
    fn visit_ident(&mut self, i: &'ast syn::Ident) {
        let name = i.to_string();
        let raw = name.strip_prefix("r#").unwrap_or(&name);
        if raw.starts_with("__bl_") || matches!(raw, "crate" | "super") {
            self.mark("cross-item name");
        }
    }
    fn visit_expr(&mut self, e: &'ast syn::Expr) {
        if matches!(e, syn::Expr::Verbatim(_)) {
            self.mark("unparsed expression");
        }
        visit::visit_expr(self, e);
    }
    fn visit_type(&mut self, t: &'ast syn::Type) {
        if matches!(t, syn::Type::Verbatim(_)) {
            self.mark("unparsed type");
        }
        visit::visit_type(self, t);
    }
}

pub fn parse_body(body: &str) -> Result<syn::Block> {
    Ok(syn::parse_str(&format!("{{\n{body}\n}}"))?)
}
fn isolation(body: &str) -> Result<Option<String>> {
    let block = parse_body(body)?;
    let mut check = Barrier(None);
    check.visit_block(&block);
    Ok(check.0)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn isolation_fails_closed() {
        assert_eq!(
            isolation("use api::Read; let _ = api::open(1);").unwrap(),
            None
        );
        for source in [
            "probe!();",
            "let _ = cfg!(test);",
            "#[cfg(test)] let x = 1;",
            "fn g() {}",
            "crate::__bl_2();",
            "r#__bl_5();",
            "type Foo = u8;",
        ] {
            assert!(isolation(source).unwrap().is_some(), "{source}");
        }
        assert!(isolation("} fn escape() {").is_err());
    }
}
