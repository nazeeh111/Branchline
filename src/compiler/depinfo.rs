//! Strict reader for rustc's Makefile dep-info next to a fresh library
//! metadata output. This runs only on our own two-crate Cargo invocations.
//! It never opens a path supplied by a saved report.
use super::{leaf_artifacts, same_manifest, Runner, Status};
use crate::conditional::Reads;
use std::{
    collections::BTreeSet,
    fs,
    path::{Component, Path},
};

impl Runner {
    pub(crate) fn source_dependencies(&self, run: usize, package: &Path) -> Option<Reads> {
        let unit = self.scratch.0.join(format!("unit{run}"));
        let log = fs::read_to_string(unit.join("stdout")).ok()?;
        let status = self.runs[run].status;
        if status == Status::Unknown || !leaf_artifacts(&log, &unit, status) {
            return None;
        }
        for line in log.lines() {
            let v: serde_json::Value = serde_json::from_str(line).ok()?;
            if v["reason"] != "compiler-artifact" || !same_manifest(&v, package) {
                continue;
            }
            let [meta] = v["filenames"].as_array()?.as_slice() else {
                return None;
            };
            let meta = Path::new(meta.as_str()?);
            if meta.extension()? != "rmeta"
                || !meta.starts_with(unit.join("controlled-target"))
                || !meta.is_file()
            {
                return None;
            }
            let stem = meta.file_stem()?.to_str()?.strip_prefix("lib")?;
            let deps = meta.with_file_name(format!("{stem}.d"));
            if deps.canonicalize().ok()?.as_path() != deps
                || deps.metadata().ok()?.len() > 4 * 1024 * 1024
            {
                return None;
            }
            let data = fs::read_to_string(&deps).ok()?;
            let paths = parse(&data, package, &deps, meta)?;
            if !paths.iter().all(|s| package.join(s).is_file()) {
                return None;
            }
            return Some(Reads::from_dependencies(paths));
        }
        None
    }
}

// rustc writes identical prerequisites for both outputs, then one phony
// target per input. Check all three records rather than splitting an escaped
// list on spaces. Environment records and unfamiliar formats force a retry
// per selection. No path aliases, parent traversal or external reads.
fn parse(data: &str, root: &Path, deps: &Path, meta: &Path) -> Option<BTreeSet<String>> {
    if !data.ends_with('\n') || data.contains('\r') {
        return None;
    }
    let mut lines = data.lines();
    let mut outputs = vec![];
    for _ in 0..2 {
        outputs.push(lines.next()?);
        if !lines.next()?.is_empty() {
            return None;
        }
    }
    let mut paths = BTreeSet::new();
    let mut targets = vec![];
    for line in lines {
        let encoded = line.strip_suffix(':')?;
        let absolute = encoded.replace("\\ ", " ");
        if absolute.contains('\\')
            || absolute.chars().any(char::is_control)
            || absolute.replace(' ', "\\ ") != encoded
        {
            return None;
        }
        let relative = Path::new(&absolute).strip_prefix(root).ok()?;
        if relative.as_os_str().is_empty()
            || !relative
                .components()
                .all(|c| matches!(c, Component::Normal(_)))
            || root.join(relative).as_os_str() != absolute.as_str()
            || !paths.insert(relative.to_str()?.to_string())
            || paths.len() > 16384
        {
            return None;
        }
        targets.push(encoded);
    }
    if !paths.contains("src/lib.rs") {
        return None;
    }
    let inputs = targets.join(" ");
    let mut wanted = [
        format!("{}: {inputs}", deps.to_str()?),
        format!("{}: {inputs}", meta.to_str()?),
    ];
    wanted.sort();
    outputs.sort();
    (outputs == wanted).then_some(paths)
}

#[cfg(test)]
mod tests {
    use super::*;
    const SOURCE: &str = "/unit/src/lib.rs";
    const BLOB: &str = "/unit/src/binary\\ file";
    fn read(data: &str) -> Option<BTreeSet<String>> {
        parse(
            data,
            Path::new("/unit"),
            Path::new("/out/q.d"),
            Path::new("/out/libq.rmeta"),
        )
    }
    #[test]
    fn bind_both_products_and_every_input() {
        let log = format!(
            "/out/q.d: {SOURCE} {BLOB}\n\n/out/libq.rmeta: {SOURCE} {BLOB}\n\n{SOURCE}:\n{BLOB}:\n"
        );
        assert_eq!(
            read(&log).unwrap(),
            BTreeSet::from(["src/lib.rs".into(), "src/binary file".into()])
        );
        for bad in [
            log.trim_end().to_owned(),
            log.replace("/out/q.d:", "/out/unrelated.d:"),
            log.replacen(BLOB, "/unit/src/new", 1),
            log.replace(BLOB, "/unit/../other"),
            log.replace(BLOB, "/elsewhere/foo.rs"),
            log.replace(BLOB, SOURCE),
            log.replace(SOURCE, "/unit/other.rs"),
            format!("{log}\n# env-dep:CARGO_TARGET_DIR=x\n"),
        ] {
            assert!(read(&bad).is_none());
        }
    }
}
