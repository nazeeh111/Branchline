//! Cargo owns resolution. This reader extracts identities from the canonical
//! Cargo v3/v4 format and never treats a synthesized lock as verified.
use super::{ensure, Result};
use crate::model::valid_name;
use serde::Serialize;
use std::{collections::BTreeMap, fs, path::Path};

pub const REGISTRY: &str = "registry+https://github.com/rust-lang/crates.io-index";
const LIMIT: usize = 16 * 1024 * 1024;
const HEADER: &str = "[[package]]\n";

#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Serialize)]
pub struct Package {
    pub name: String,
    pub version: String,
    pub checksum: String,
}

impl Package {
    pub fn label(&self) -> String {
        format!("{}@{}", self.name, self.version)
    }
}

pub struct Lock {
    pub text: String,
    pub packages: BTreeMap<Package, String>,
    pub roots: Vec<String>,
}

fn field<'a>(line: Option<&'a str>, prefix: &str) -> Result<&'a str> {
    Ok(line
        .and_then(|s| s.strip_prefix(prefix))
        .and_then(|s| s.strip_suffix('"'))
        .filter(|s| valid_name(s))
        .ok_or("expected a canonical Cargo.lock package field")?)
}

impl Lock {
    pub fn read(path: &Path) -> Result<Self> {
        let meta = fs::metadata(path)?;
        ensure(
            meta.is_file() && meta.len() <= LIMIT as u64,
            "expected a lockfile up to 16 MiB",
        )?;
        Self::parse(fs::read_to_string(path)?.replace("\r\n", "\n"))
    }

    pub fn parse(text: String) -> Result<Self> {
        let mut sections = text.split(HEADER);
        let prefix = sections.next().unwrap_or_default();
        let input: Vec<_> = prefix
            .lines()
            .filter(|s| !s.is_empty() && !s.starts_with('#'))
            .collect();
        ensure(
            matches!(input.as_slice(), ["version = 3"] | ["version = 4"]),
            "use a Cargo-generated v3 or v4 lockfile",
        )?;
        let mut packages = BTreeMap::new();
        let mut roots = vec![];
        let mut names = std::collections::BTreeSet::new();
        for section in sections {
            ensure(
                !section.contains("[[") && !section.contains("[metadata]"),
                "unsupported lockfile section",
            )?;
            let mut lines = section.lines();
            let name = field(lines.next(), "name = \"")?.to_owned();
            let version = field(lines.next(), "version = \"")?.to_owned();
            let marker = lines.next().unwrap_or_default();
            if matches!(marker, "" | "dependencies = [") {
                roots.push(section.to_string());
                continue;
            }
            ensure(
                marker == format!("source = \"{REGISTRY}\""),
                "only crates.io dependencies are supported",
            )?;
            let checksum = field(lines.next(), "checksum = \"")?.to_owned();
            ensure(
                checksum.len() == 64 && checksum.bytes().all(|b| b.is_ascii_hexdigit()),
                "invalid package checksum",
            )?;
            ensure(
                names.insert((name.clone(), version.clone())),
                "duplicate package coordinate",
            )?;
            packages.insert(
                Package {
                    name,
                    version,
                    checksum,
                },
                section.to_string(),
            );
        }
        ensure(
            !packages.is_empty() && !roots.is_empty(),
            "missing root or registry packages",
        )?;
        Ok(Self {
            text,
            packages,
            roots,
        })
    }

    // Auto-select only an unambiguous sole direct dependency of one root.
    pub fn infer(&self) -> Option<&Package> {
        let [root] = self.roots.as_slice() else {
            return None;
        };
        let mut names = root
            .lines()
            .filter_map(|s| s.trim().strip_prefix('"')?.strip_suffix("\","));
        let mut label = names.next()?.split_whitespace();
        if names.next().is_some() {
            return None;
        }
        let name = label.next()?;
        let version = label.next();
        let mut candidates = self
            .packages
            .keys()
            .filter(|p| p.name == name && version.map_or(true, |v| p.version == v));
        let first = candidates.next()?;
        candidates.next().is_none().then_some(first)
    }

    pub fn mix<'a>(&'a self, blocks: impl IntoIterator<Item = &'a String>) -> String {
        let mut text = self
            .text
            .split(HEADER)
            .next()
            .unwrap_or_default()
            .to_owned();
        for s in self.roots.iter().chain(blocks) {
            text.push_str(HEADER);
            text.push_str(s.trim_end());
            text.push_str("\n\n");
        }
        text
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_cargo_records_only() {
        let text = format!("version = 4\n\n{HEADER}name = \"probe\"\nversion = \"0.0.0\"\ndependencies = [\n \"widget\",\n]\n\n{HEADER}name = \"widget\"\nversion = \"1.0.0\"\nsource = \"{REGISTRY}\"\nchecksum = \"{}\"\n", "a".repeat(64));
        let parsed = Lock::parse(text.clone()).unwrap();
        assert_eq!(parsed.infer().unwrap().label(), "widget@1.0.0");
        assert!(Lock::parse(text.replace(REGISTRY, "git+https://example.invalid")).is_err());
        assert!(Lock::parse(text.replace("version = 4", "version = 7")).is_err());
        assert!(Lock::parse(text.replace(&"a".repeat(64), "short")).is_err());
        let back = Lock::parse(parsed.mix(parsed.packages.values())).unwrap();
        assert_eq!(parsed.infer(), back.infer());
    }
}
