//! Attribute the disappearance of a dependency feature. Compiler artifacts
//! establish activation. Cargo's inverted normal tree explains the requests.
use super::{build::Builder, ensure, lock::Package, repair::Repair, Result, Trial};
use crate::{
    compiler::{cargo_command, execute, Status},
    feature_repair::Request,
};
use serde::Serialize;
use std::{collections::BTreeSet, fs};

#[derive(Serialize)]
pub struct Evidence {
    pub mask: u64,
    pub feature: String,
    pub active: Option<bool>,
    pub requesters: Vec<String>,
    pub reason: Option<String>,
}

fn parents(tree: &str, package: &Package, feature: &str) -> Result<Vec<String>> {
    let mut lines = tree.lines();
    ensure(
        lines.next() == Some(format!("0{} v{}", package.name, package.version).as_str()),
        "dependency absent from inverted normal tree",
    )?;
    let selector = format!("1{} feature \"{feature}\"", package.name);
    let mut selected = false;
    let mut sources = BTreeSet::new();
    for line in lines {
        let line = line.strip_suffix(" (*)").unwrap_or(line);
        if line.starts_with('1') {
            selected = line == selector;
        } else if selected {
            let Some(raw) = line.strip_prefix('2') else {
                return Err("unexpected depth in inverted tree".into());
            };
            // Cargo prints paths for the reproduction root. Do not export them.
            let item = raw.split_once(" (").map_or(raw, |(label, _)| label);
            ensure(
                !item.is_empty()
                    && item.len() <= 512
                    && !item.contains(['/', '\\', '`', '\t', '\r']),
                "ambiguous requester name",
            )?;
            sources.insert(item.to_string());
        }
    }
    Ok(sources.into_iter().collect())
}

fn tree(builder: &Builder<'_>, index: usize, request: &Request, trial: &Trial) -> Result<String> {
    let source = builder
        .options
        .out
        .join(trial.project.as_deref().ok_or("missing case path")?);
    let dir = builder.scratch.0.join(format!("providers-{index}"));
    let lock = fs::read_to_string(source.join("Cargo.lock"))?;
    builder.project(&dir, &lock)?;
    let mut cmd = cargo_command(builder.options.online, &dir.join("target"), &dir)?;
    cmd.args([
        "tree",
        "--locked",
        "--edges",
        "normal,features",
        "--invert",
        &format!("{}@{}", request.package, request.version),
        "--prefix",
        "depth",
        "--depth",
        "2",
        "--format",
        "{p}",
    ]);
    if let Some(target) = &builder.options.target {
        cmd.args(["--target", target]);
    }
    let exit = execute(&mut cmd, &dir, builder.options.timeout)?;
    ensure(
        exit == Some(0) && fs::read_to_string(dir.join("Cargo.lock"))? == lock,
        "could not confirm the inverted feature tree",
    )?;
    Ok(fs::read_to_string(dir.join("stdout"))?)
}

pub fn inspect(builder: &Builder<'_>, trials: &[Trial], proof: &Repair) -> Vec<Evidence> {
    let mut result = vec![];
    let request = &proof.request;
    let package = Package {
        name: request.package.clone(),
        version: request.version.clone(),
        checksum: proof.checksum.clone(),
    };
    for (i, t) in trials.iter().enumerate() {
        let unit = t.units.get(&package);
        let observed = if t.result.status != Status::Unknown && unit.is_some() {
            tree(builder, i, request, t).map_err(|e| e.to_string())
        } else {
            Err("No unambiguous compiler artifact for this release".into())
        };
        for feature in &request.features {
            let mut obs = Evidence {
                mask: t.mask,
                feature: feature.clone(),
                active: None,
                requesters: vec![],
                reason: None,
            };
            let check = (|| -> Result<_> {
                let raw = observed.as_ref().map_err(|s| s.to_owned())?;
                let sources = parents(raw, &package, feature)?;
                let active = unit
                    .ok_or("missing compiled dependency")?
                    .enabled
                    .contains(feature);
                ensure(
                    active != sources.is_empty(),
                    "Cargo requesters and the compiler observation disagree",
                )?;
                Ok((active, sources))
            })();
            match check {
                Ok((active, sources)) => {
                    obs.active = Some(active);
                    obs.requesters = sources;
                }
                Err(e) => obs.reason = Some(e.to_string()),
            }
            result.push(obs);
        }
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requester_names_are_scoped_and_repeated_edges_deduplicate() {
        let p = Package {
            name: "wire".into(),
            version: "1.2.0".into(),
            checksum: "1".repeat(64),
        };
        let text="0wire v1.2.0\n1wire feature \"on\"\n2a v1.0.0\n2a v1.0.0 (*)\n2b v1.1.0\n1wire feature \"other\"\n2c v1.0.0\n";
        assert_eq!(parents(text, &p, "on").unwrap(), ["a v1.0.0", "b v1.1.0"]);
        assert!(parents(text, &p, "off").unwrap().is_empty());
        assert!(parents(&text.replace("0wire v1.2.0", "0wire v1.2.1"), &p, "on").is_err());
    }
}
