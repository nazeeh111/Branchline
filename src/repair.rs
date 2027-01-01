//! A compiler suggestion is a search hint. A patch requires a passing baseline,
//! a failing candidate, two passing patched builds and a restored failure.
use crate::{
    cause::copy_package,
    compiler::{Build, Runner, Scratch, Status},
    evidence::Witness,
    model::{Family, Project},
    Result,
};
use serde::Serialize;
use std::{
    fs,
    ops::Range,
    path::{Component, Path, PathBuf},
};

#[derive(Debug, Serialize)]
pub struct Repair {
    pub patch: String,
    pub(crate) file: PathBuf,
    line: usize,
    pub(crate) range: Range<usize>,
    pub(crate) original: String,
    pub(crate) replacement: String,
    qualified_trait: String,
    /// Control before/after, patched before/after and restored candidate.
    checks: [usize; 5],
}

/// Keep one-line, zero-argument method calls on a simple receiver. Never run
/// arbitrary suggestion text. Independently construct the only accepted form.
fn proposed(
    span: &serde_json::Value,
    project: &Project,
    copy: &Path,
    w: &Witness,
    method: &str,
    local: &str,
) -> Option<Repair> {
    let path = Path::new(span["file_name"].as_str()?);
    let rel = if path.is_absolute() {
        path.strip_prefix(&project.path).ok()?
    } else {
        path
    };
    if !rel.starts_with("src")
        || rel.file_name()?.to_str()? != w.diagnostic.file
        || w.diagnostic
            .source_path
            .as_deref()
            .is_some_and(|p| Path::new(p) != rel)
        || !rel.components().all(|c| matches!(c, Component::Normal(_)))
        || !rel
            .to_str()?
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_-./".contains(&b))
        || span["line_start"] != w.diagnostic.line
        || span["line_end"] != w.diagnostic.line
    {
        return None;
    }
    let data = fs::read_to_string(copy.join(rel)).ok()?;
    let a: usize = span["byte_start"].as_u64()?.try_into().ok()?;
    let b: usize = span["byte_end"].as_u64()?.try_into().ok()?;
    let original = data.get(a..b)?;
    if data.contains(['\r', '\0'])
        || !data.ends_with('\n')
        || data[..a].matches('\n').count() + 1 != w.diagnostic.line
    {
        return None;
    }
    let receiver = original.strip_suffix(&format!(".{method}()"))?;
    let ident = syn::parse_str::<syn::Ident>(receiver).ok()?;
    if ident != receiver || !receiver.is_ascii() || !local.is_ascii() {
        return None;
    }
    let replacement = format!("{local}::{method}(&{receiver})");
    if span["suggested_replacement"].as_str()? != replacement {
        return None;
    }
    Some(Repair {
        patch: format!("{}/repair.patch", w.path),
        file: rel.to_owned(),
        line: w.diagnostic.line,
        range: a..b,
        original: original.to_owned(),
        replacement,
        qualified_trait: local.to_owned(),
        checks: [0; 5],
    })
}

fn unified(repair: &Repair, source: &str, edited: &str) -> String {
    let file = repair.file.display();
    let lines: Vec<_> = source.lines().collect();
    let i = repair.line - 1;
    let start = i.saturating_sub(3);
    let end = lines.len().min(i + 4);
    let chunk = format!("{},{}", start + 1, end - start);
    let mut text = format!("--- a/{file}\n+++ b/{file}\n@@ -{chunk} +{chunk} @@\n");
    let changed = edited.lines().nth(i).expect("checked line");
    for (index, line) in lines.iter().enumerate().take(end).skip(start) {
        if index == i {
            text.push_str(&format!("-{line}\n+{changed}\n"));
        } else {
            text.push_str(&format!(" {line}\n"));
        }
    }
    text
}

pub(crate) fn qualification(
    f: &Family,
    runner: &Runner,
    w: &Witness,
    client: usize,
) -> Result<Option<Repair>> {
    let (Some(project), Some(slice)) = (&f.clients[client].project, &w.slice) else {
        return Ok(None);
    };
    let diag = &w.diagnostic;
    if diag.code != "E0034" || diag.trait_candidates.len() != 2 {
        return Ok(None);
    }
    let method = diag.label.split('`').nth(1).ok_or("missing method name")?;
    if !method.is_ascii() {
        return Ok(None);
    }
    let alias = f.plan.package.replace('-', "_");
    let Some(local) = diag.trait_candidates.iter().enumerate().find_map(|(i, t)| {
        let ty = format!("{alias}::{}", diag.trait_candidates[1 - i]);
        (slice.call == crate::slice::collision(&ty, t, method)).then_some(t)
    }) else {
        return Ok(None);
    };
    let messages = runner.library_errors(w.after, &project.path)?;
    let mut candidates = vec![];
    for message in messages {
        if message["code"]["code"] != "E0034" {
            continue;
        }
        for help in message["children"].as_array().into_iter().flatten() {
            if help["level"] != "help" {
                continue;
            }
            let Some([span]) = help["spans"].as_array().map(Vec::as_slice) else {
                continue;
            };
            if let Some(p) = proposed(span, project, &project.path, w, method, local) {
                candidates.push(p);
            }
        }
    }
    let [repair]: [Repair; 1] = match candidates.try_into() {
        Ok(v) => v,
        Err(_) => return Ok(None),
    };
    Ok(Some(repair))
}

pub fn test(
    f: &Family,
    runner: &mut Runner,
    w: &Witness,
    client: usize,
    revision: usize,
    target: usize,
) -> Result<Option<Repair>> {
    if runner.left() < 5 {
        return Ok(None);
    }
    let Some(mut repair) = qualification(f, runner, w, client)? else {
        return Ok(None);
    };
    let project = f.clients[client]
        .project
        .as_ref()
        .ok_or("missing downstream project")?;
    let diag = &w.diagnostic;
    let scratch = Scratch::new()?;
    let root = scratch.0.join("client");
    copy_package(&project.path, &root, &mut (64 * 1024 * 1024))?;
    let path = root.join(&repair.file);
    let source = fs::read_to_string(&path)?;
    if source.get(repair.range.clone()) != Some(repair.original.as_str()) {
        return Ok(None);
    }
    let mut edited = source.clone();
    edited.replace_range(repair.range.clone(), &repair.replacement);
    syn::parse_file(&edited)?;
    let copy = Project {
        path: root,
        ..project.clone()
    };
    let steps = [
        (0, w.before, "repair-control", Status::Pass),
        (revision, w.after, "repair-control", Status::Fail),
        (0, w.before, "repair-check", Status::Pass),
        (revision, w.after, "repair-check", Status::Pass),
        (revision, w.after, "repair-restored", Status::Fail),
    ];
    for (i, (r, expected, role, status)) in steps.into_iter().enumerate() {
        if i == 2 {
            fs::write(&path, &edited)?;
        }
        if i == 4 {
            fs::write(&path, &source)?;
        }
        let mut build = Build::new(r, target, w.mask, vec![], role);
        build.project = Some(&copy);
        build.client = Some(client);
        // Force a fresh target directory for every test of the edit.
        build.package = Some(&f.paths[r]);
        let id = runner.check(f, build)?.ok_or("repair budget exhausted")?;
        let run = &runner.runs[id];
        let origin = &runner.runs[expected];
        let wanted = if (2..4).contains(&i) {
            &edited
        } else {
            &source
        };
        if run.status != status
            || run.dependency_edge != origin.dependency_edge
            || run.resolved != origin.resolved
            || !runner.same_lock(expected, id)
            || fs::read_to_string(&path)? != *wanted
            || status == Status::Fail && !run.diagnostics.contains(diag)
        {
            return Ok(None);
        }
        repair.checks[i] = id;
    }
    fs::write(
        runner.out.join(&repair.patch),
        unified(&repair, &source, &edited),
    )?;
    Ok(Some(repair))
}
