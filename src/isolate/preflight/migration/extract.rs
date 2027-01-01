//! The syntax pass only proposes text. Never substitute an arbitrary compiler
//! suggestion, restore an upstream manifest, or write into a supplied project.
use super::{downstream, Request};
use crate::{
    compiler::{Diagnostic, Runner, Status},
    conditional::{variable, Files},
    evidence::Comparison,
    model::Family,
    Result,
};
use serde::Serialize;
use std::{
    collections::{BTreeMap as Map, BTreeSet as Set},
    fmt::Write,
};
use syn::{
    spanned::Spanned,
    visit::{self, Visit},
    Attribute, Item, UseTree, Visibility,
};

#[derive(Clone, Debug, Eq, Ord, PartialEq, PartialOrd, Serialize)]
pub(super) struct Change {
    path: String,
    start: usize,
    end: usize,
    original: String,
    replacement: String,
    kind: &'static str,
}

#[derive(Debug, Serialize)]
pub(super) struct Adapter {
    file: String,
    name: String,
    alias: String,
    module: String,
    donor: String,
    start: usize,
    end: usize,
    imports: Set<String>,
    features: Set<String>,
}

pub(super) struct Plan {
    pub edits: Vec<Change>,
    pub adapters: Vec<Adapter>,
    pub updated: Files,
}

fn ordinary(s: &str) -> bool {
    s.is_ascii() && !s.starts_with("r#") && syn::parse_str::<syn::Ident>(s).is_ok()
}

fn text<'a>(tree: &'a Files, path: &str) -> Result<&'a str> {
    let bytes = tree
        .get(path)
        .ok_or("the source location is absent from the snapshot")?;
    if !variable(path)
        || !path.ends_with(".rs")
        || bytes.len() > 4 * 1024 * 1024
        || bytes.contains(&0)
    {
        return Err("requires a small Rust library source file".into());
    }
    let s = std::str::from_utf8(bytes)?;
    if s.contains('\r') || s.starts_with('\u{feff}') || !s.ends_with('\n') {
        return Err("migration needs UTF-8 source with LF line endings and a final newline".into());
    }
    Ok(s)
}

// Leave attributes in the old crate. A bare positive feature gate needs
// evidence of that feature in the observed baseline dependency artifact.
fn gates(attrs: &[Attribute]) -> Option<Set<String>> {
    let mut required = Set::new();
    for a in attrs {
        if a.path().is_ident("doc") || a.path().is_ident("inline") {
            continue;
        }
        if !a.path().is_ident("cfg") {
            return None;
        }
        let expr = a.parse_args::<syn::MetaNameValue>().ok()?;
        if !expr.path.is_ident("feature") {
            return None;
        }
        let syn::Expr::Lit(lit) = expr.value else {
            return None;
        };
        let syn::Lit::Str(feature) = lit.lit else {
            return None;
        };
        required.insert(feature.value());
    }
    Some(required)
}

#[derive(Default)]
struct Needs {
    names: Set<String>,
    unsupported: bool,
}

impl<'ast> Visit<'ast> for Needs {
    fn visit_path(&mut self, p: &'ast syn::Path) {
        if let Some(first) = p.segments.first() {
            let name = first.ident.to_string();
            self.unsupported |= matches!(name.as_str(), "crate" | "super" | "self" | "Self");
            self.names.insert(name);
        }
        visit::visit_path(self, p)
    }
    fn visit_attribute(&mut self, _: &'ast Attribute) {
        self.unsupported = true;
    }
    fn visit_expr_unsafe(&mut self, _: &'ast syn::ExprUnsafe) {
        self.unsupported = true;
    }
    fn visit_macro(&mut self, _: &'ast syn::Macro) {
        self.unsupported = true;
    }
    fn visit_item(&mut self, _: &'ast Item) {
        self.unsupported = true;
    }
    fn visit_lit(&mut self, lit: &'ast syn::Lit) {
        self.unsupported |= lit.span().start().line != lit.span().end().line;
    }
}

fn standard_imports(node: &UseTree, parent: &str, names: &Set<String>, out: &mut Set<String>) {
    match node {
        UseTree::Path(p) => {
            let name = p.ident.to_string();
            if parent.is_empty() && !matches!(name.as_str(), "std" | "core") {
                return;
            }
            standard_imports(&p.tree, &format!("{parent}{name}::"), names, out)
        }
        UseTree::Group(g) => {
            for node in &g.items {
                standard_imports(node, parent, names, out)
            }
        }
        UseTree::Name(n) if !parent.is_empty() && names.contains(&n.ident.to_string()) => {
            out.insert(format!("{parent}{}", n.ident));
        }
        _ => {}
    }
}

impl Adapter {
    fn extract(
        old: &str,
        api: &syn::File,
        file: &str,
        name: &str,
        alias: &str,
        active: &Set<String>,
    ) -> Result<Self> {
        if !ordinary(name) || !ordinary(alias) {
            return Err("unsupported function path".into());
        }
        let mut matches = api.items.iter().filter_map(|item| match item {
            Item::Fn(i) if i.sig.ident == name => Some(i),
            _ => None,
        });
        let f = matches
            .next()
            .ok_or("the missing call has no matching baseline root function")?;
        if matches.next().is_some()
            || !matches!(f.vis, Visibility::Public(_))
            || f.sig.unsafety.is_some()
            || f.sig.abi.is_some()
            || f.sig.variadic.is_some()
            || f.sig.asyncness.is_some()
        {
            return Err("requires one ordinary public Rust function".into());
        }
        let features = gates(&f.attrs)
            .filter(|s| s.is_subset(active))
            .ok_or("conditional function is outside the supported baseline gates")?;
        let mut needs = Needs::default();
        needs.visit_signature(&f.sig);
        needs.visit_block(&f.block);
        if needs.unsupported {
            return Err("function body uses unsupported context, attributes or macros".into());
        }
        let mut imports = Set::new();
        for item in &api.items {
            let declaration = match item {
                Item::Struct(i) => Some((&i.ident, &i.vis)),
                Item::Trait(i) => Some((&i.ident, &i.vis)),
                Item::Enum(i) => Some((&i.ident, &i.vis)),
                Item::Type(i) => Some((&i.ident, &i.vis)),
                Item::Const(i) => Some((&i.ident, &i.vis)),
                Item::Fn(i) => Some((&i.sig.ident, &i.vis)),
                Item::Mod(i) => Some((&i.ident, &i.vis)),
                Item::Use(i) if gates(&i.attrs).is_some_and(|s| s.is_subset(active)) => {
                    standard_imports(&i.tree, "", &needs.names, &mut imports);
                    None
                }
                _ => None,
            };
            if let Some((ident, Visibility::Public(_))) = declaration {
                let dep = ident.to_string();
                if needs.names.contains(&dep) && dep != name && ordinary(&dep) {
                    imports.insert(format!("{alias}::{dep}"));
                }
            }
        }
        let start = f.vis.span().byte_range().start;
        let end = f.block.brace_token.span.close().byte_range().end;
        let code = old
            .get(start..end)
            .filter(|s| s.len() <= 16384)
            .ok_or("unsupported baseline source range")?;
        let parsed = syn::parse_str::<syn::ItemFn>(code)?;
        if parsed.sig.ident != name || !matches!(parsed.vis, Visibility::Public(_)) {
            return Err("mismatched baseline function".into());
        }
        Ok(Self {
            file: file.into(),
            name: name.into(),
            alias: alias.into(),
            module: format!("__branchline_{name}"),
            donor: "src/lib.rs".into(),
            start,
            end,
            imports,
            features,
        })
    }

    fn render(&self, old: &str, package: &str) -> Result<String> {
        let mut text=format!("\n// Adapted from {package}::{} in the baseline. Review license and behavior.\nmod {} {{\n",self.name,self.module);
        for name in &self.imports {
            writeln!(text, "    use {name};")?;
        }
        if !self.imports.is_empty() {
            text.push('\n');
        }
        for line in old[self.start..self.end].split('\n') {
            if !line.is_empty() {
                text.push_str("    ");
            }
            writeln!(text, "{line}")?;
        }
        text.push_str("}\n");
        Ok(text)
    }
}

#[derive(Default)]
struct Calls(Map<(usize, usize), (String, String, usize, usize)>);

impl<'ast> Visit<'ast> for Calls {
    fn visit_expr_call(&mut self, expr: &'ast syn::ExprCall) {
        if let syn::Expr::Path(p) = &*expr.func {
            let path = &p.path;
            if p.qself.is_none()
                && path.leading_colon.is_none()
                && path.segments.len() == 2
                && path.segments.iter().all(|s| s.arguments.is_empty())
            {
                let alias = &path.segments[0].ident;
                let name = &path.segments[1].ident;
                let at = name.span().start();
                let range = alias.span().byte_range();
                self.0.insert(
                    (at.line, at.column + 1),
                    (alias.to_string(), name.to_string(), range.start, range.end),
                );
            }
        }
        visit::visit_expr_call(self, expr)
    }
}

fn direct_site(
    calls: &Calls,
    path: &str,
    error: &Diagnostic,
    edge: &str,
) -> Result<(Change, String)> {
    let (alias, name, start, end) = calls
        .0
        .get(&(error.line, error.column))
        .ok_or("expected a direct qualified function call at the compiler's primary span")?;
    let actual = edge
        .split_once(" -> ")
        .and_then(|(_, tail)| tail.split_once(" ("))
        .map(|(n, _)| n);
    if actual != Some(alias.as_str()) || error.message.split('`').nth(1) != Some(name.as_str()) {
        return Err("caller spelling does not match the active dependency and error".into());
    }
    Ok((
        Change {
            path: path.to_owned(),
            start: *start,
            end: *end,
            original: alias.clone(),
            replacement: format!("__branchline_{name}"),
            kind: "redirect",
        },
        name.clone(),
    ))
}

pub(super) fn plan(
    req: &Request,
    f: &Family,
    checks: &Runner,
    rows: &[Comparison],
    index: usize,
) -> Result<Plan> {
    let base = &req.inputs[0];
    let client = &req.clients[index];
    let mut changes = Set::new();
    let mut direct: Map<String, Calls> = Map::new();
    let mut requested: Map<(String, String, String), Set<String>> = Map::new();
    for (i, c) in f.plan.consumers.iter().enumerate().filter(|(_, c)| {
        c.project
            .as_ref()
            .is_some_and(|p| p.path == downstream::input(index))
    }) {
        let row = rows
            .iter()
            .find(|r| r.client == c.id)
            .ok_or("missing client result")?;
        if row.regressed.count == 0 {
            continue;
        }
        let [w] = row.witnesses.as_slice() else {
            return Err("expected a replayed failure".into());
        };
        let before = &checks.runs[w.before];
        let after = &checks.runs[w.after];
        if before.status != Status::Pass
            || after.status != Status::Fail
            || after.diagnostics.is_empty()
        {
            return Err("the replay did not reproduce a downstream failure".into());
        }
        for d in &after.diagnostics {
            let file = d
                .source_path
                .as_ref()
                .ok_or("missing primary span in client source")?;
            let source = text(client, file)?;
            match d.code.as_str() {
                "E0425" => {
                    if !direct.contains_key(file) {
                        let mut calls = Calls::default();
                        calls.visit_file(&syn::parse_file(source)?);
                        direct.insert(file.to_owned(), calls);
                    }
                    let (edit, name) = direct_site(
                        &direct[file],
                        file,
                        d,
                        after
                            .dependency_edge
                            .as_deref()
                            .ok_or("missing dependency edge")?,
                    )?;
                    let key = (file.clone(), name, edit.original.clone());
                    let active = requested
                        .entry(key)
                        .or_insert_with(|| before.resolved.iter().cloned().collect());
                    active.retain(|v| before.resolved.contains(v));
                    changes.insert(edit);
                }
                "E0034" if *d == w.diagnostic => {
                    let q = crate::repair::qualification(f, checks, w, i)?
                        .ok_or("no unambiguous local trait qualification")?;
                    if q.file != std::path::Path::new(file) {
                        return Err("qualification belongs to another file".into());
                    }
                    changes.insert(Change {
                        path: file.clone(),
                        start: q.range.start,
                        end: q.range.end,
                        original: q.original,
                        replacement: q.replacement,
                        kind: "qualify",
                    });
                }
                _ => {
                    return Err(
                        format!("no migration rule for all downstream errors in {}", c.id).into(),
                    )
                }
            }
            if changes.len() > 128 || requested.len() > 16 {
                return Err("migration exceeds 128 sites or 16 local adapters".into());
            }
        }
    }
    if changes.is_empty() {
        return Err("no supported migration sites".into());
    }
    let mut adapters = vec![];
    if !requested.is_empty() {
        let old = text(base, "src/lib.rs")?;
        let api = syn::parse_file(old)?;
        let mut additions: Map<String, String> = Map::new();
        for ((path, name, alias), active) in requested {
            let adapter = Adapter::extract(old, &api, &path, &name, &alias, &active)?;
            if text(client, &path)?.contains(&adapter.module) {
                return Err("local adapter name already used".into());
            }
            additions
                .entry(path)
                .or_default()
                .push_str(&adapter.render(old, &f.plan.package)?);
            adapters.push(adapter);
        }
        for (path, replacement) in additions {
            let end = client[&path].len();
            changes.insert(Change {
                path,
                start: end,
                end,
                original: String::new(),
                replacement,
                kind: "adapter",
            });
        }
    }
    let edits: Vec<_> = changes.into_iter().collect();
    let mut updated = client.clone();
    for path in edits.iter().map(|e| &e.path).collect::<Set<_>>() {
        let mut src = text(client, path)?.to_owned();
        let mut end = src.len();
        for edit in edits.iter().filter(|e| &e.path == path).rev() {
            if edit.end > end || src.get(edit.start..edit.end) != Some(edit.original.as_str()) {
                return Err("overlapping or stale source sites".into());
            }
            src.replace_range(edit.start..edit.end, &edit.replacement);
            end = edit.start;
        }
        syn::parse_file(&src)?;
        updated.insert(path.clone(), src.into_bytes().into());
    }
    Ok(Plan {
        edits,
        adapters,
        updated,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn accepts_a_simple_qualified_call_only() {
        let src = "pub trait Report { fn print() { wire::send(1); } }";
        let mut calls = Calls::default();
        calls.visit_file(&syn::parse_file(src).unwrap());
        let (a, b, start, end) = calls.0.get(&(1, src.find("send").unwrap() + 1)).unwrap();
        assert_eq!(a, "wire");
        assert_eq!(b, "send");
        assert_eq!(&src[*start..*end], "wire");
    }
    #[test]
    fn rejects_macros_negative_cfg_and_ambiguous_baselines() {
        let attempt = |s: &str| {
            Adapter::extract(
                s,
                &syn::parse_file(s).unwrap(),
                "src/lib.rs",
                "convert",
                "source",
                &Set::new(),
            )
        };
        assert!(attempt("pub fn convert(){println!(\"outside\");}").is_err());
        assert!(attempt("#[cfg(not(feature=\"x\"))] pub fn convert(){}").is_err());
        assert!(attempt("#[cfg(feature=\"x\")] pub fn convert(){}").is_err());
        assert!(attempt("pub fn convert(){} pub fn convert(){}").is_err());
        assert!(attempt("pub unsafe fn convert(){}").is_err());
        assert!(attempt("pub fn convert(){unsafe{}}").is_err());
        assert!(attempt("pub fn convert()->u8 { 9 }").is_ok());
    }
}
