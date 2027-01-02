//! Generate explicit trait calls only for simple identifiers. A successful
//! build alone is insufficient. Check the resolved trait declaration again
//! and account for every other recorded method in the same client.
use super::{Call, Cell, Change, Experiment, Site, Table};
use crate::{
    compiler::Scratch,
    conditional::{isolation_snapshot, Files},
    isolate::{rollback, trees},
    patch::apply,
    Result,
};
use serde::Serialize;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
};
use syn::{
    spanned::Spanned,
    visit::{self, Visit},
};

#[derive(Debug, Serialize)]
struct Edit {
    site: Site,
    start: usize,
    end: usize,
    column: usize,
    original: String,
    replacement: String,
    trait_name: String,
}

struct Locator<'a> {
    file: &'a str,
    source: &'a str,
    requested: &'a BTreeMap<Site, Call>,
    edits: Vec<Edit>,
}
impl<'ast> Visit<'ast> for Locator<'_> {
    fn visit_expr_path(&mut self, node: &'ast syn::ExprPath) {
        if let Some(edit) = self.qualified(node) {
            self.edits.push(edit)
        }
        visit::visit_expr_path(self, node)
    }

    fn visit_expr_method_call(&mut self, node: &'ast syn::ExprMethodCall) {
        if let Some(edit) = self.edit(node) {
            self.edits.push(edit)
        }
        visit::visit_expr_method_call(self, node)
    }
}

fn borrow(call: &Call) -> Option<&'static str> {
    if call.receiver == call.adjusted {
        Some("")
    } else if call.adjusted.strip_prefix("&mut ") == Some(call.receiver.as_str()) {
        Some("&mut ")
    } else if call.adjusted.strip_prefix('&') == Some(call.receiver.as_str()) {
        Some("&")
    } else {
        None
    }
}

impl Locator<'_> {
    fn qualified(&self, path: &syn::ExprPath) -> Option<Edit> {
        if path.qself.is_some() || path.path.segments.len() != 2 {
            return None;
        }
        let name = &path.path.segments.last()?.ident;
        let pos = name.span().start();
        let site = Site {
            file: self.file.into(),
            line: pos.line,
            column: pos.column + 1,
            method: name.to_string(),
        };
        let want = self.requested.get(&site)?;
        if !matches!(want.form.as_str(), "qualified" | "reference")
            || !want.local
            || want.declaration.is_none()
            || syn::parse_str::<syn::Ident>(&want.trait_name).is_err()
        {
            return None;
        }
        let start = path.span().byte_range().start;
        let end = name.span().byte_range().start;
        let raw = self.source.get(start..end)?;
        if raw != format!("{}::", path.path.segments.first()?.ident) {
            return None;
        }
        Some(Edit {
            site,
            start,
            end,
            column: path.span().start().column + 1,
            original: raw.into(),
            replacement: format!("{}::", want.trait_name),
            trait_name: want.trait_name.clone(),
        })
    }

    fn edit(&self, node: &syn::ExprMethodCall) -> Option<Edit> {
        let pos = node.method.span().start();
        let site = Site {
            file: self.file.into(),
            line: pos.line,
            column: pos.column + 1,
            method: node.method.to_string(),
        };
        let want = self.requested.get(&site)?;
        if node.turbofish.is_some()
            || want.declaration.is_none()
            || !want.local
            || syn::parse_str::<syn::Ident>(&want.trait_name).is_err()
        {
            return None;
        }
        let syn::Expr::Path(p) = node.receiver.as_ref() else {
            return None;
        };
        let receiver = p.path.get_ident()?.to_string();
        let start = p.span().byte_range().start;
        let end = node.paren_token.span.open().byte_range().end;
        let raw = self.source.get(start..end)?;
        // No comments or multiline chunks disappear in a replacement.
        if raw != format!("{receiver}.{}(", node.method) || p.qself.is_some() {
            return None;
        }
        let comma = if node.args.is_empty() { "" } else { ", " };
        let replacement = format!(
            "{}::{}({}{receiver}{comma}",
            want.trait_name,
            node.method,
            borrow(want)?
        );
        Some(Edit {
            site,
            start,
            end,
            column: p.span().start().column + 1,
            original: raw.to_owned(),
            replacement,
            trait_name: want.trait_name.clone(),
        })
    }
}

fn plan(files: &Files, requested: &BTreeMap<Site, Call>) -> Result<(Files, Vec<Edit>)> {
    let mut updated = files.clone();
    let mut edits = vec![];
    for name in requested.keys().map(|s| &s.file).collect::<BTreeSet<_>>() {
        if !crate::conditional::variable(name) {
            return Err("the call is outside the library source tree".into());
        }
        let source = std::str::from_utf8(&files[name])?;
        if source.contains('\r') || source.starts_with('\u{feff}') || source.len() > 4 * 1024 * 1024
        {
            return Err("expected UTF-8 library source with LF line endings".into());
        }
        let mut locator = Locator {
            file: name,
            source,
            requested,
            edits: vec![],
        };
        locator.visit_file(&syn::parse_file(source)?);
        locator.edits.sort_by_key(|e| e.start);
        let mut text = source.to_owned();
        let mut bound = text.len();
        for edit in locator.edits.iter().rev() {
            if edit.end > bound {
                return Err("overlapping receiver edits".into());
            }
            text.replace_range(edit.start..edit.end, &edit.replacement);
            bound = edit.start;
        }
        syn::parse_file(&text)?;
        updated.insert(name.clone(), text.into_bytes().into());
        edits.extend(locator.edits);
    }
    if edits.is_empty() || edits.len() > 128 || edits.iter().map(|e| &e.site).ne(requested.keys()) {
        return Err("could not safely qualify every changed call. The supported receiver is a plain identifier with no turbofish or nested adjustment.".into());
    }
    Ok((updated, edits))
}

fn translated(site: &Site, edits: &[Edit]) -> (Site, bool) {
    let mut dest = site.clone();
    let mut edited = false;
    for e in edits
        .iter()
        .filter(|e| e.site.file == site.file && e.site.line == site.line)
    {
        if site.column > e.site.column {
            dest.column = dest.column + e.replacement.chars().count() - e.original.chars().count();
        } else if site == &e.site {
            dest.column = dest.column + e.column + e.trait_name.chars().count() + 2 - site.column;
            edited = true;
        }
    }
    (dest, edited)
}

fn preserves(base: &Table, original: &Table, proposed: &Table, edits: &[Edit]) -> bool {
    if original.calls.len() != proposed.calls.len()
        || edits
            .iter()
            .any(|e| base.calls.contains_key(&e.site) != original.calls.contains_key(&e.site))
    {
        return false;
    }
    let mut seen = BTreeSet::new();
    for (site, old) in &original.calls {
        let (dest, changed) = translated(site, edits);
        if !seen.insert(dest.clone()) {
            return false;
        }
        let Some(actual) = proposed.calls.get(&dest) else {
            return false;
        };
        if changed {
            let Some(expected) = base.calls.get(site) else {
                return false;
            };
            if !expected.local
                || expected.trait_name.is_empty()
                || expected.declaration.is_none()
                || old.form != expected.form
                || expected.instance.is_empty()
                || expected.implementation.is_none()
                || actual.arguments != expected.arguments
                || actual.instance != expected.instance
                || actual.implementation != expected.implementation
                || actual.form
                    != if expected.form == "reference" {
                        "reference"
                    } else {
                        "qualified"
                    }
                || !actual.local
                || actual.trait_name != expected.trait_name
                || actual.declaration != expected.declaration
                || actual.path != expected.path
                || actual.krate != expected.krate
                || actual.adjusted != expected.adjusted
                || actual.output != expected.output
            {
                return false;
            }
        } else if old != actual {
            return false;
        }
    }
    true
}

fn attempt(
    exp: &mut Experiment<'_>,
    index: usize,
    control: &[Cell],
    wanted: &BTreeMap<Site, Call>,
    trials: &mut Vec<Cell>,
) -> Result<(String, Vec<Edit>)> {
    let rows: Vec<_> = control.iter().filter(|c| c.package == index).collect();
    if !rows.iter().all(|r| r.complete()) {
        return Err("client coverage is incomplete".into());
    }
    if exp.checks.left() < 4 * rows.len() {
        return Err("insufficient budget to test and reverse a client patch".into());
    }
    let original = &exp.req.clients[index];
    let (fixed, edits) = plan(original, wanted)?;
    let scratch = Scratch::new()?;
    let root = scratch.0.join("client");
    let diff = rollback::delta(&scratch.0, original, &fixed)?;
    let path = scratch.0.join("fix.patch");
    fs::write(&path, &diff)?;
    trees::write(&root, original)?;
    let mut valid = true;
    for (phase, undo, expected) in [("patched", false, &fixed), ("reversed", true, original)] {
        apply(&root, &path, undo)?;
        if isolation_snapshot(&root, exp.req.allow_script)? != *expected {
            return Err("wrong client bytes after Git apply".into());
        }
        for &row in &rows {
            let now = exp.cell(
                row.client,
                row.release,
                phase,
                Some((&root, expected)),
                row.lock.as_deref(),
            )?;
            if exp.req.allow_script && isolation_snapshot(&root, true)? != *expected {
                return Err("build changed edited client".into());
            }
            let same = now.complete()
                && now.lock == row.lock
                && row.stock.zip(now.stock).is_some_and(|(a, b)| {
                    super::super::release::same(&exp.checks.runs[a], &exp.checks.runs[b])
                });
            let verified = if !same {
                false
            } else if undo {
                row.methods == now.methods
            } else {
                let base = control
                    .iter()
                    .find(|c| c.client == row.client && c.release == 0)
                    .unwrap();
                preserves(
                    base.methods.as_ref().unwrap(),
                    row.methods.as_ref().unwrap(),
                    now.methods.as_ref().unwrap(),
                    &edits,
                )
            };
            trials.push(now);
            valid &= verified;
        }
        if isolation_snapshot(&root, exp.req.allow_script)? != *expected {
            return Err("a build changed the client source".into());
        }
    }
    if !valid {
        return Err(
            "method implementation, generic arguments, other calls or reversal did not match in every build".into(),
        );
    }
    Ok((diff, edits))
}

pub(super) fn patches(
    exp: &mut Experiment<'_>,
    cells: &[Cell],
    changes: &BTreeMap<Change, Vec<usize>>,
) -> Result<Vec<Value>> {
    let mut results = vec![];
    for i in 0..exp.req.clients.len() {
        let mut wanted = BTreeMap::new();
        let mut ambiguous = false;
        for event in changes
            .keys()
            .filter(|e| e.package == i && super::classify(&e.before, &e.after) == Some("shadow"))
        {
            let prior = wanted.insert(event.site.clone(), event.before.clone());
            ambiguous |= prior.is_some_and(|old| old != event.before);
        }
        if wanted.is_empty() {
            continue;
        }
        let mut trials = vec![];
        let mut record = json!({"package":i,"file":null});
        let outcome = if ambiguous {
            Err("the same source location requires different qualifications".into())
        } else {
            attempt(exp, i, cells, &wanted, &mut trials)
        };
        super::assert_inputs(exp.req, exp.out)?;
        match outcome {
            Ok((diff, edits)) => {
                let file = format!("qualify-{i:03}.patch");
                fs::write(exp.out.join(&file), &diff)?;
                record["file"] = json!(file);
                record["diff"] = json!(diff);
                record["edits"] = json!(edits);
            }
            Err(e) => record["reason"] = json!(e.to_string()),
        }
        record["trials"] = json!(trials);
        results.push(record);
    }
    Ok(results)
}
