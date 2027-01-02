//! Keep ordinary and instrumented builds comparable. Never persist values
//! provided by build scripts (they can contain absolute paths or credentials).
use super::{library, same_manifest, Runner};
use crate::Result;
use serde_json::Value;
use std::{
    collections::BTreeMap,
    fs,
    path::{Path, PathBuf},
};

#[derive(Default, PartialEq, Eq)]
pub(crate) struct Context {
    // Cargo may schedule independent units in a different order.
    artifacts: Vec<String>,
    environment: BTreeMap<String, Vec<String>>,
    scripts: BTreeMap<String, BTreeMap<PathBuf, Vec<u8>>>,
}

fn tracked_env(event: &Value, target: &Path) -> Result<Vec<String>> {
    let files = event["filenames"]
        .as_array()
        .ok_or("missing Cargo artifacts")?;
    let metadata = files
        .iter()
        .filter_map(|p| p.as_str())
        .map(Path::new)
        .find(|p| p.extension().is_some_and(|s| s == "rmeta"))
        .ok_or("missing metadata")?;
    let stem = metadata
        .file_stem()
        .and_then(|s| s.to_str())
        .and_then(|s| s.strip_prefix("lib"))
        .ok_or("missing artifact stem")?;
    let file = metadata
        .with_file_name(format!("{stem}.d"))
        .canonicalize()?;
    file.strip_prefix(target)?;
    if fs::metadata(&file)?.len() > 4 * 1024 * 1024 {
        return Err("oversized dep-info".into());
    }
    let mut inputs: Vec<_> = fs::read_to_string(file)?
        .lines()
        .filter(|s| s.starts_with("# env-dep:"))
        .map(str::to_owned)
        .collect();
    inputs.sort();
    Ok(inputs)
}

fn collect(
    root: &Path,
    dir: &Path,
    left: &mut usize,
    files: &mut BTreeMap<PathBuf, Vec<u8>>,
    depth: usize,
) -> Result<()> {
    if depth > 40 {
        return Err("deep build output".into());
    }
    for entry in fs::read_dir(dir)? {
        let entry = entry?;
        let path = entry.path();
        let kind = entry.file_type()?;
        if kind.is_dir() {
            collect(root, &path, left, files, depth + 1)?
        } else if kind.is_file() && files.len() < 8192 && entry.metadata()?.len() <= *left as u64 {
            let bytes = fs::read(&path)?;
            *left = left.checked_sub(bytes.len()).ok_or("build output limit")?;
            files.insert(path.strip_prefix(root)?.into(), bytes);
        } else {
            return Err("large or non-regular build output".into());
        }
    }
    Ok(())
}

impl Runner {
    pub(crate) fn dispatch_context(&self, id: usize, client: &Path, dep: &Path) -> Result<Context> {
        let dir = self.scratch.0.join(format!("unit{id}"));
        let mut result = Context::default();
        let target = dir
            .join(if self.runs[id].role == "dispatch" {
                "project-target"
            } else {
                "controlled-target"
            })
            .canonicalize()?;
        let mut budget = 32 * 1024 * 1024;
        let mut counts = [0, 0];
        for line in fs::read_to_string(dir.join("stdout"))?.lines() {
            let event: Value = serde_json::from_str(line)?;
            match event["reason"].as_str() {
                Some("build-script-executed") => {
                    let mut files = BTreeMap::new();
                    let path = PathBuf::from(event["out_dir"].as_str().ok_or("missing OUT_DIR")?)
                        .canonicalize()?;
                    path.strip_prefix(&target)?;
                    collect(&path, &path, &mut budget, &mut files, 0)?;
                    let mut row = event;
                    row.as_object_mut().unwrap().remove("out_dir");
                    if result.scripts.insert(row.to_string(), files).is_some() {
                        return Err("ambiguous build script".into());
                    }
                }
                Some("compiler-artifact") if !same_manifest(&event, &dir) => {
                    for (count, root) in counts.iter_mut().zip([client, dep]) {
                        if library(&event) && same_manifest(&event, root) {
                            if event["fresh"] != false {
                                return Err("unobserved library".into());
                            }
                            let key = event["package_id"].to_string();
                            result
                                .environment
                                .insert(key, tracked_env(&event, &target)?);
                            *count += 1;
                        }
                    }
                    result.artifacts.push(
                        serde_json::json!([
                            event["package_id"],
                            event["target"],
                            event["features"],
                            event["profile"]
                        ])
                        .to_string(),
                    );
                }
                _ => {}
            }
        }
        if counts != [1, 1] {
            return Err("expected one fresh downstream and API library".into());
        }
        result.artifacts.sort();
        Ok(result)
    }

    pub(crate) fn discard_dispatch_target(&self, id: usize) -> Result<()> {
        self.discard_private_target(id)?;
        let dir = self.scratch.0.join(format!("unit{id}/project-target"));
        if dir.exists() {
            fs::remove_dir_all(dir)?;
        }
        // Dispatch uses isolated lanes, never remove an incremental lane
        // shared with a later measurement.
        if !self.settings.family_cache {
            if let Some(unit) = &self.runs[id].project_unit {
                let cache = self.scratch.0.join(format!("project-cache-{}", unit.lane));
                if cache.exists() {
                    fs::remove_dir_all(cache)?;
                }
            }
        }
        Ok(())
    }
}
