//! Extract a call, private import or trait ambiguity from a consumer. Guesses
//! are only search proposals. Both Cargo builds are the acceptance test.
use crate::{
    compiler::{Build, Diagnostic, Runner, Status},
    model::Family,
    Result,
};
use serde::Serialize;
use std::{fs, path::Path};
use syn::{
    spanned::Spanned,
    visit::{self, Visit},
};

#[derive(Debug, Serialize)]
pub struct Slice {
    pub before: usize,
    pub after: usize,
    pub source_file: String,
    pub source_line: usize,
    pub call: String,
    pub path: String,
}

impl Slice {
    pub fn body(&self) -> String {
        statement(&self.call)
    }
}

fn statement(call: &str) -> String {
    if call.starts_with("use ") {
        format!("{call};")
    } else {
        format!("let _ = {call};")
    }
}

struct Missing<'a> {
    line: usize,
    name: &'a str,
    alias: &'a str,
    arity: Option<usize>,
    method: bool,
    local_traits: Vec<String>,
}

impl<'ast> Visit<'ast> for Missing<'_> {
    fn visit_expr_method_call(&mut self, node: &'ast syn::ExprMethodCall) {
        self.method |= node.method == self.name
            && node.method.span().start().line == self.line
            && node.args.is_empty()
            && node.turbofish.is_none();
        visit::visit_expr_method_call(self, node);
    }

    fn visit_item_trait(&mut self, node: &'ast syn::ItemTrait) {
        if node.items.iter().any(|item| {
            matches!(item, syn::TraitItem::Fn(m)
            if m.sig.ident == self.name && m.sig.inputs.len() == 1
            && m.sig.receiver().is_some_and(|r| r.reference.is_some() && r.mutability.is_none()))
        }) {
            self.local_traits.push(node.ident.to_string());
        }
    }

    fn visit_expr_call(&mut self, node: &'ast syn::ExprCall) {
        if let syn::Expr::Path(path) = &*node.func {
            let p = &path.path.segments;
            if p.len() == 2
                && p[0].ident == self.alias
                && p[1].ident == self.name
                && path.span().start().line <= self.line
                && path.span().end().line >= self.line
            {
                self.arity = Some(node.args.len());
            }
        }
        visit::visit_expr_call(self, node);
    }
}

fn find_call<'a>(
    root: &Path,
    diag: &Diagnostic,
    alias: &'a str,
    name: &'a str,
) -> Result<Option<Missing<'a>>> {
    let mut lookup = Missing {
        line: diag.line,
        name,
        alias,
        arity: None,
        method: false,
        local_traits: Vec::new(),
    };
    let mut work = vec![root.join("src")];
    let mut files = 0;
    let mut matched = false;
    while let Some(dir) = work.pop() {
        if !fs::symlink_metadata(&dir)?.file_type().is_dir() {
            continue;
        }
        for e in fs::read_dir(dir)? {
            let e = e?;
            files += 1;
            if files > 8192 {
                return Ok(None);
            }
            if e.file_name().to_string_lossy().starts_with('.') {
                continue;
            }
            if e.file_type()?.is_dir() {
                work.push(e.path());
            } else if e.file_type()?.is_file()
                && e.file_name().to_str() == Some(diag.file.as_str())
                && e.metadata()?.len() < 4 * 1024 * 1024
            {
                // Diagnostics retain only the basename. Never combine a
                // method call and trait declaration from different files.
                if matched {
                    return Ok(None);
                }
                matched = true;
                if let Ok(ast) = syn::parse_file(&fs::read_to_string(e.path())?) {
                    lookup.visit_file(&ast);
                }
            }
        }
    }
    Ok(Some(lookup))
}

/// Build a generic method lookup without needing a constructor or a concrete
/// implementor. The small example models the use with a fresh local trait.
pub(crate) fn collision(ty: &str, local: &str, name: &str) -> String {
    format!("{{\n    trait {local} {{ fn {name}(&self); }}\n    fn check<Receiver: {ty} + {local}>(value: Receiver) {{\n        let _ = value.{name}();\n    }}\n}}")
}

fn ambiguous(lookup: &Missing<'_>, traits: &[String]) -> Option<String> {
    let [a, b] = traits else { return None };
    if !lookup.method || a == b {
        return None;
    }
    // Require direct syntax evidence of the extension trait in the reported
    // file. Third-party and macro-generated traits remain full witnesses.
    let (local, api) = match (
        lookup.local_traits.contains(a),
        lookup.local_traits.contains(b),
    ) {
        (true, false) => (a, b),
        (false, true) => (b, a),
        _ => return None,
    };
    Some(collision(
        &format!("{}::{api}", lookup.alias),
        local,
        lookup.name,
    ))
}

fn guesses(n: usize) -> Vec<&'static str> {
    match n {
        0 => vec![""],
        1 => vec!["0u8", "\"\"", "&[]", "()"],
        2 => vec![
            "&mut Vec::<u8>::new(), 1u8",
            "&mut String::new(), 1u8",
            "0u8, 0u8",
            "\"\", \"\"",
        ],
        _ => vec![],
    }
}

pub fn minimize(
    f: &Family,
    runner: &mut Runner,
    client: usize,
    mask: u64,
    path: &str,
    old_new: (usize, usize),
    witness: (&Diagnostic, usize, usize),
) -> Result<Option<Slice>> {
    let (diag, old_run, new_run) = witness;
    let Some(project) = &f.clients[client].project else {
        return Ok(None);
    };
    if !matches!(diag.code.as_str(), "E0425" | "E0603" | "E0034") || !diag.file.ends_with(".rs") {
        return Ok(None);
    }
    let alias = f.plan.package.replace('-', "_");
    let text = if diag.code == "E0034" {
        &diag.label
    } else {
        &diag.message
    };
    let Some(name) = text.split('`').nth(1) else {
        return Ok(None);
    };
    if syn::parse_str::<syn::Ident>(name).is_err() || syn::parse_str::<syn::Ident>(&alias).is_err()
    {
        return Ok(None);
    }
    let calls = if diag.code == "E0603" {
        vec![format!("use {alias}::{name}")]
    } else {
        let Some(lookup) = find_call(&project.path, diag, &alias, name)? else {
            return Ok(None);
        };
        if diag.code == "E0034" {
            ambiguous(&lookup, &diag.trait_candidates)
                .into_iter()
                .collect()
        } else {
            lookup
                .arity
                .into_iter()
                .flat_map(guesses)
                .map(|args| format!("{alias}::{name}({args})"))
                .collect()
        }
    };
    let (revision, target) = old_new;
    for call in calls.into_iter().take(runner.settings.max_reductions) {
        if runner.left() < 2 {
            break;
        }
        let body = statement(&call);
        let dest = format!("{path}/minimal");
        let check = |runner: &mut Runner, r, side: &str| -> Result<usize> {
            let mut build = Build::new(r, target, mask, vec![], "slice");
            let replay = if r == 0 { old_run } else { new_run };
            build.client = Some(client);
            build.api_features = Some(runner.runs[replay].resolved.clone());
            build.replacement = Some(&body);
            build.save = Some(runner.out.join(&dest).join(side));
            runner
                .check(f, build)?
                .ok_or_else(|| "slice check budget exhausted".into())
        };
        let before = check(runner, 0, "before")?;
        if runner.runs[before].status != Status::Pass
            || runner.runs[before].resolved != runner.runs[old_run].resolved
        {
            continue;
        }
        let after = check(runner, revision, "after")?;
        let observed = &runner.runs[after];
        if observed.status == Status::Fail
            && observed.resolved == runner.runs[new_run].resolved
            && observed.diagnostics.iter().any(|d| d.matches(diag))
        {
            let metadata = Slice {
                before,
                after,
                source_file: diag.file.clone(),
                source_line: diag.line,
                call,
                path: dest.clone(),
            };
            fs::write(
                runner.out.join(&dest).join("slice.json"),
                serde_json::to_vec_pretty(&metadata)?,
            )?;
            return Ok(Some(metadata));
        }
    }
    Ok(None)
}
