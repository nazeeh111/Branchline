//! A default method can have internal callers. If deletion failed, ask rustc
//! which calls lost their method and limit the rename to those identifiers.
use super::{Cause, Edits, Entry, Kind};
use crate::{compiler::Runner, Result};
use serde::Serialize;
use std::{
    collections::BTreeSet,
    ops::Range,
    path::{Path, PathBuf},
};
use syn::visit::{self, Visit};

#[derive(Debug, Serialize)]
pub struct Site {
    pub file: PathBuf,
    pub line: usize,
    range: Range<usize>,
}

#[derive(Debug, Serialize)]
pub struct Rename {
    removed_run: usize,
    method: String,
    replacement: String,
    pub calls: Vec<Site>,
}

struct Calls<'a> {
    method: &'a str,
    ranges: BTreeSet<(usize, usize)>,
}

impl<'ast> Visit<'ast> for Calls<'_> {
    fn visit_expr_method_call(&mut self, call: &'ast syn::ExprMethodCall) {
        if call.method == self.method && call.args.is_empty() && call.turbofish.is_none() {
            let range = call.method.span().byte_range();
            self.ranges.insert((range.start, range.end));
        }
        visit::visit_expr_method_call(self, call);
    }
}

pub(super) fn propose(
    runner: &Runner,
    root: &Path,
    original: &Edits,
    entry: &Entry,
    deletion: &Cause,
) -> Result<Option<(Cause, Edits)>> {
    let Kind::TraitMethod {
        owner,
        token,
        provided: true,
    } = &entry.kind
    else {
        return Ok(None);
    };
    let Some(removed_run) = deletion.intervention else {
        return Ok(None);
    };
    let method = &entry.name;
    let replacement = format!("__branchline_renamed_{method}");
    if !method.is_ascii()
        || method.starts_with("r#")
        || original.values().any(|src| src.contains(&replacement))
    {
        return Ok(None);
    }
    let missing = runner.missing_calls(removed_run, root, method)?;
    if missing.is_empty() || missing.len() > 16 {
        return Ok(None);
    }

    let declaration = token.byte_range();
    if original[&entry.file].get(declaration.clone()) != Some(method.as_str()) {
        return Ok(None);
    }
    let mut edits = Edits::new();
    let mut calls = vec![];
    let mut replacements = vec![(entry.file.clone(), declaration.start, declaration.end)];
    let mut parsed = std::collections::BTreeMap::new();
    for (file, mut a, mut b) in missing {
        // rustc offsets refer to the copy with the method deleted. Translate
        // back to the original checkout before recording any source locations.
        if file == entry.file && a >= entry.range.start {
            a = a
                .checked_add(entry.range.len())
                .ok_or("source offset overflow")?;
            b = b
                .checked_add(entry.range.len())
                .ok_or("source offset overflow")?;
        }
        let Some(source) = original.get(&file) else {
            return Ok(None);
        };
        if source.get(a..b) != Some(method.as_str()) {
            return Ok(None);
        }
        if !parsed.contains_key(&file) {
            let mut lookup = Calls {
                method,
                ranges: BTreeSet::new(),
            };
            lookup.visit_file(&syn::parse_file(source)?);
            parsed.insert(file.clone(), lookup.ranges);
        }
        if !parsed[&file].contains(&(a, b)) {
            return Ok(None);
        }
        calls.push(Site {
            file: file.clone(),
            line: 1 + source[..a].matches('\n').count(),
            range: a..b,
        });
        replacements.push((file, a, b));
    }
    replacements.sort();
    for (file, a, b) in replacements.into_iter().rev() {
        let changed = edits
            .entry(file.clone())
            .or_insert_with(|| original[&file].clone());
        changed.replace_range(a..b, &replacement);
    }
    let line = token.start().line;
    let next = Cause {
        file: deletion.file.clone(),
        first: line,
        last: line,
        edit: format!("rename default method {owner}::{method}"),
        candidate_range: declaration,
        baseline_range: None,
        scope: deletion.scope,
        control: 0,
        intervention: None,
        restored: None,
        verified: false,
        linked: None,
        impl_set: None,
        rename: Some(Rename {
            removed_run,
            method: method.clone(),
            replacement,
            calls,
        }),
    };
    Ok(Some((next, edits)))
}
