//! Test proposed syntax changes in a disposable copy, including a controlled
//! rename when the dependency itself already calls a new default method.
mod derive;
mod impl_set;
mod linked;
mod rename;
use crate::{
    compiler::{Build, Diagnostic, Runner, Scratch, Status},
    model::Family,
    Result,
};
use quote::ToTokens;
use serde::Serialize;
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    ops::Range,
    path::{Path, PathBuf},
};
use syn::{
    spanned::Spanned,
    visit::{self, Visit},
};

#[derive(Debug, Serialize)]
pub struct Cause {
    pub file: String,
    pub first: usize,
    pub last: usize,
    pub edit: String,
    /// Half-open UTF-8 byte ranges in the original files.
    pub candidate_range: Range<usize>,
    pub baseline_range: Option<Range<usize>>,
    pub scope: &'static str,
    pub control: usize,
    pub intervention: Option<usize>,
    pub restored: Option<usize>,
    pub verified: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub rename: Option<rename::Rename>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub linked: Option<linked::Linked>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub impl_set: Option<impl_set::ImplSet>,
}

type Edits = BTreeMap<PathBuf, String>;

enum Kind {
    Declaration,
    Impl {
        receiver: Option<String>,
    },
    Derived,
    TraitMethod {
        owner: String,
        provided: bool,
        token: proc_macro2::Span,
    },
}

struct Entry {
    file: PathBuf,
    range: Range<usize>,
    first: usize,
    last: usize,
    key: String,
    name: String,
    text: String,
    kind: Kind,
}

struct Collect<'a> {
    file: &'a Path,
    src: &'a str,
    entries: &'a mut Vec<Entry>,
}

impl Collect<'_> {
    fn add(&mut self, span: proc_macro2::Span, key: String, name: String, kind: Kind) {
        let range = span.byte_range();
        if let Some(text) = self.src.get(range.clone()) {
            self.entries.push(Entry {
                file: self.file.to_owned(),
                range,
                first: span.start().line,
                last: span.end().line,
                key,
                name,
                text: text.into(),
                kind,
            });
        }
    }
    fn function(&mut self, func: &syn::Signature, body: &syn::Block, context: String) {
        // Keep the candidate's visibility, attributes and cfg at the call site.
        let name = func.ident.to_string();
        if let Some(span) = func.span().join(body.span()) {
            self.add(span, format!("{context}::{name}"), name, Kind::Declaration);
        }
    }
}

impl<'ast> Visit<'ast> for Collect<'_> {
    fn visit_item_struct(&mut self, i: &'ast syn::ItemStruct) {
        self.derive(&i.ident, &i.attrs);
    }
    fn visit_item_enum(&mut self, i: &'ast syn::ItemEnum) {
        self.derive(&i.ident, &i.attrs);
    }
    fn visit_item_union(&mut self, i: &'ast syn::ItemUnion) {
        self.derive(&i.ident, &i.attrs);
    }
    fn visit_item_trait(&mut self, i: &'ast syn::ItemTrait) {
        if !matches!(i.vis, syn::Visibility::Public(_)) {
            return;
        }
        for item in &i.items {
            if let syn::TraitItem::Fn(m) = item {
                self.add(
                    m.span(),
                    format!("trait {}::{}", i.ident, m.sig.ident),
                    m.sig.ident.to_string(),
                    Kind::TraitMethod {
                        owner: i.ident.to_string(),
                        provided: m.default.is_some(),
                        token: m.sig.ident.span(),
                    },
                );
            }
        }
    }
    fn visit_item_impl(&mut self, i: &'ast syn::ItemImpl) {
        let receiver = i.self_ty.to_token_stream().to_string();
        if let Some((_, path, _)) = &i.trait_ {
            if let Some(last) = path.segments.last() {
                self.add(
                    i.span(),
                    format!("{} for {receiver}", path.to_token_stream()),
                    last.ident.to_string(),
                    Kind::Impl {
                        receiver: match i.self_ty.as_ref() {
                            syn::Type::Path(p) => {
                                p.path.segments.last().map(|part| part.ident.to_string())
                            }
                            _ => None,
                        },
                    },
                );
            }
        } else {
            for item in &i.items {
                if let syn::ImplItem::Fn(m) = item {
                    if matches!(m.vis, syn::Visibility::Public(_)) {
                        self.function(&m.sig, &m.block, receiver.clone());
                    }
                }
            }
        }
    }
    fn visit_item_fn(&mut self, i: &'ast syn::ItemFn) {
        if matches!(i.vis, syn::Visibility::Public(_)) {
            self.function(&i.sig, &i.block, "free".into());
        }
    }
    fn visit_item_mod(&mut self, i: &'ast syn::ItemMod) {
        if i.ident != "tests" {
            // Restrict the edit to visibility and the module name. Preserve
            // candidate attributes, the entire module body and child files.
            let start = if matches!(i.vis, syn::Visibility::Inherited) {
                i.mod_token.span()
            } else {
                i.vis.span()
            };
            if let Some(span) = start.join(i.ident.span()) {
                self.add(
                    span,
                    format!("mod {}", i.ident),
                    i.ident.to_string(),
                    Kind::Declaration,
                );
            }
            visit::visit_item_mod(self, i);
        }
    }
}

fn sources(base: &Path) -> Result<BTreeMap<PathBuf, String>> {
    let mut result = BTreeMap::new();
    let mut dirs = vec![PathBuf::from("src")];
    let mut size = 0u64;
    while let Some(dir) = dirs.pop() {
        if !fs::symlink_metadata(base.join(&dir))?.file_type().is_dir() {
            return Err("non-local source tree".into());
        }
        for entry in fs::read_dir(base.join(&dir))? {
            let e = entry?;
            if e.file_name().to_string_lossy().starts_with('.') {
                continue;
            }
            let rel = dir.join(e.file_name());
            if e.file_type()?.is_dir() {
                dirs.push(rel);
            } else if e.file_type()?.is_file() && rel.extension().is_some_and(|s| s == "rs") {
                size += e.metadata()?.len();
                if size > 20 * 1024 * 1024 || result.len() > 4096 {
                    return Err("source scan limit".into());
                }
                result.insert(rel, fs::read_to_string(e.path())?);
            }
        }
    }
    Ok(result)
}

fn index(tree: &BTreeMap<PathBuf, String>) -> Vec<Entry> {
    let mut entries = vec![];
    for (file, src) in tree {
        if let Ok(ast) = syn::parse_file(src) {
            Collect {
                file,
                src,
                entries: &mut entries,
            }
            .visit_file(&ast);
        }
    }
    entries
}

pub(crate) fn copy_package(from: &Path, to: &Path, quota: &mut u64) -> Result<()> {
    fs::create_dir_all(to)?;
    for entry in fs::read_dir(from)? {
        let e = entry?;
        let name = e.file_name();
        let label = name.to_string_lossy();
        if label.starts_with('.') || matches!(&*label, "target" | "work" | "node_modules" | "dist")
        {
            continue;
        }
        let kind = e.file_type()?;
        if kind.is_dir() {
            copy_package(&e.path(), &to.join(&name), quota)?;
        } else if kind.is_file() {
            *quota = quota
                .checked_sub(e.metadata()?.len() + 128)
                .ok_or("copy quota exceeded")?;
            fs::copy(e.path(), to.join(&name))?;
        } else {
            return Err("attribution does not follow symlinks or special files".into());
        }
    }
    Ok(())
}

pub struct Request<'a> {
    pub client: usize,
    pub after: usize,
    pub revision: usize,
    pub target: usize,
    pub mask: u64,
    pub query: Option<usize>,
    pub body: &'a str,
    pub expected: &'a Diagnostic,
}

pub fn test(f: &Family, runner: &mut Runner, req: Request<'_>) -> Result<Vec<Cause>> {
    let old = sources(&f.paths[0])?;
    let new = sources(&f.paths[req.revision])?;
    let left = index(&old);
    let right = index(&new);
    let words: BTreeSet<_> = req
        .body
        .split(|c: char| !c.is_alphanumeric() && c != '_')
        .collect();
    let origin = f
        .plan
        .probes
        .iter()
        .find(|p| req.query.is_some_and(|q| p.body == f.queries[q].body))
        .and_then(|p| p.origin.as_ref());
    let orig = origin.and_then(|o| o.after.as_deref());
    // A discovery span describes the seed's endpoint, which may be far
    // from the first affected release. Also match the impl receiver and
    // trait so a line change does not hide the intervention we should try.
    let impl_hint = origin.and_then(|o| {
        let kind = match o.rule.as_str() {
            "infer-equality" | "infer-parse" => "PartialEq",
            "infer-order" => "PartialOrd",
            "infer-from" => "From",
            "infer-borrow" | "infer-lookup" => "Borrow",
            "infer-borrow-mut" => "BorrowMut",
            "infer-extend" => "Extend",
            "infer-collect" => "FromIterator",
            "infer-index" => "Index",
            "infer-as-mut" => "AsMut",
            "as-ref-inference" => "AsRef",
            "reference-clone" => "Clone",
            _ => return None,
        };
        Some((kind, o.symbol.rsplit("::").next()?))
    });
    let impl_hint = impl_hint.or_else(|| {
        if !matches!(
            req.expected.code.as_str(),
            "E0282" | "E0283" | "E0284" | "E0277"
        ) {
            return None;
        }
        // A hand-written client can also name the trait and the receiver.
        // Only choose one unambiguous combination. Rustc still checks every edit.
        let mut choices = BTreeSet::new();
        for entry in &right {
            if let Kind::Impl { receiver: Some(ty) } = &entry.kind {
                if words.contains(entry.name.as_str()) && words.contains(ty.as_str()) {
                    choices.insert((entry.name.as_str(), ty.as_str()));
                }
            }
        }
        (choices.len() == 1).then(|| choices.into_iter().next().unwrap())
    });
    let mut candidates = vec![];
    for next in &right {
        let same: Vec<_> = left
            .iter()
            .filter(|old| old.key == next.key && old.file == next.file)
            .collect();
        let semantic = match (&next.kind, impl_hint) {
            (
                Kind::Impl {
                    receiver: Some(name),
                },
                Some((kind, ty)),
            ) => next.name == kind && name == ty,
            (Kind::Derived, Some(("Clone", ty))) => next.name == ty,
            _ => false,
        };
        let explicit = semantic
            || orig.is_some_and(|o| {
                o.starts_with(&format!("{}:", next.file.display()))
                    && o.ends_with(&format!("-{}", next.last))
            });
        let mut named = words.contains(next.name.as_str());
        named |= matches!(next.name.as_str(), "AsRef" | "Clone")
            && words.contains(if next.name == "AsRef" {
                "as_ref"
            } else {
                "clone"
            });
        if !explicit && !named {
            continue;
        }
        match &next.kind {
            Kind::Derived if same.is_empty() && words.contains("clone") => {
                candidates.push((!explicit, next, None, format!("remove {}", next.key)));
            }
            Kind::Impl { .. } if same.is_empty() => {
                candidates.push((!explicit, next, None, format!("remove impl {}", next.key)));
            }
            Kind::TraitMethod {
                owner,
                provided: true,
                ..
            } if same.is_empty()
                && req.expected.code == "E0034"
                && req.expected.trait_candidates.contains(owner)
                && req.expected.label.split('`').nth(1) == Some(next.name.as_str()) =>
            {
                candidates.push((
                    !explicit,
                    next,
                    None,
                    format!("remove default method {owner}::{}", next.name),
                ));
            }
            Kind::Declaration if same.len() == 1 && same[0].text != next.text => {
                candidates.push((
                    !explicit,
                    next,
                    Some(same[0]),
                    format!("restore {}", next.key),
                ));
            }
            _ => {}
        }
    }
    candidates.sort_by_key(|(inferred, entry, _, _)| (*inferred, entry.file.clone(), entry.first));
    let mut causes = vec![];
    if candidates.is_empty() {
        return Ok(causes);
    }
    let scratch = Scratch::new()?;
    let dir = scratch.0.join("candidate");
    copy_package(&f.paths[req.revision], &dir, &mut (64 * 1024 * 1024))?;
    let check = |runner: &mut Runner, role| -> Result<usize> {
        let mut b = Build::new(
            req.revision,
            req.target,
            req.mask,
            runner.runs[req.after].items.clone(),
            role,
        );
        b.client = Some(req.client);
        b.project = f.clients[req.client].project.as_ref();
        // In project mode the slice only helps find candidate edits. Test
        // each edit with the original client and its dependency choices.
        if b.project.is_none() && req.query.is_some() {
            b.replacement = Some(req.body);
        }
        b.package = Some(&dir);
        runner
            .check(f, b)?
            .ok_or_else(|| "attribution budget".into())
    };
    let matches = |runner: &Runner, id: usize| {
        runner.runs[id].status == Status::Fail
            && runner.same_lock(id, req.after)
            && runner.runs[id].resolved == runner.runs[req.after].resolved
            && runner.runs[id].dependency_edge == runner.runs[req.after].dependency_edge
            && runner.runs[id]
                .diagnostics
                .iter()
                .any(|d| req.expected.matches(d))
    };
    let attempt = |runner: &mut Runner, mut cause: Cause, changes: Edits| -> Result<Cause> {
        for (path, text) in &changes {
            if fs::read_to_string(dir.join(path))? != new[path] {
                return Err("candidate copy changed during attribution".into());
            }
            syn::parse_file(text)?;
        }
        cause.control = check(runner, "control")?;
        if matches(runner, cause.control) {
            for (path, text) in &changes {
                if fs::read_to_string(dir.join(path))? != new[path] {
                    return Err("control changed its own source".into());
                }
                fs::write(dir.join(path), text)?;
            }
            let intervention = check(runner, "intervention")?;
            cause.intervention = Some(intervention);
            for (path, text) in &changes {
                if fs::read_to_string(dir.join(path))? != *text {
                    return Err("modified copy changed during check".into());
                }
                fs::write(dir.join(path), &new[path])?;
            }
            let restored = check(runner, "restored")?;
            cause.restored = Some(restored);
            cause.verified = runner.runs[intervention].status == Status::Pass
                && runner.same_lock(intervention, req.after)
                && runner.runs[intervention].resolved == runner.runs[req.after].resolved
                && runner.runs[intervention].dependency_edge
                    == runner.runs[req.after].dependency_edge
                && matches(runner, restored);
        }
        Ok(cause)
    };
    for (_, entry, replacement, edit) in candidates.into_iter().take(4) {
        if runner.left() < 3 {
            break;
        }
        let mut edited = new[&entry.file].clone();
        edited.replace_range(
            entry.range.clone(),
            replacement.map_or("", |original| original.text.as_str()),
        );
        let proposal = Cause {
            file: entry.file.to_string_lossy().into_owned(),
            first: entry.first,
            last: entry.last,
            edit,
            candidate_range: entry.range.clone(),
            baseline_range: replacement.map(|original| original.range.clone()),
            scope: if f.clients[req.client].project.is_some() {
                "project"
            } else {
                "witness"
            },
            control: 0,
            intervention: None,
            restored: None,
            verified: false,
            rename: None,
            linked: None,
            impl_set: None,
        };
        let cause = attempt(
            runner,
            proposal,
            Edits::from([(entry.file.clone(), edited)]),
        )?;
        let follow = if !cause.verified && runner.left() >= 3 {
            rename::propose(runner, &dir, &new, entry, &cause)?
        } else {
            None
        };
        causes.push(cause);
        if let Some((why, patches)) = follow {
            causes.push(attempt(runner, why, patches)?);
        } else if runner.left() >= 4 && !causes.last().unwrap().verified {
            if let Some(mut test) =
                linked::propose(runner, &new, &right, entry, causes.last().unwrap())
            {
                let path = dir.join(&entry.file);
                if fs::read_to_string(&path)? != new[&entry.file] {
                    return Err("candidate changed before linked control".into());
                }
                fs::write(&path, &test.secondary)?;
                let control = check(runner, "linked-control")?;
                if fs::read_to_string(&path)? != test.secondary {
                    return Err("linked control changed its own source".into());
                }
                fs::write(&path, &new[&entry.file])?;
                if matches(runner, control) {
                    test.proposal.linked.as_mut().unwrap().control = control;
                    causes.push(attempt(runner, test.proposal, test.changes)?);
                }
            }
        }
        if causes.last().is_some_and(|c| c.verified) {
            break;
        }
    }
    if !causes.iter().any(|c| c.verified) {
        if let Some((proposal, edits)) = impl_hint
            .and_then(|hint| impl_set::propose(&new, &left, &right, hint, causes.first()?.scope))
        {
            let file = PathBuf::from(&proposal.file);
            let path = dir.join(&file);
            let source = &new[&file];
            if runner.left() >= 3 + proposal.impl_set.as_ref().unwrap().sites.len() {
                let mut group = attempt(runner, proposal, edits)?;
                if group.verified {
                    let set = group.impl_set.as_mut().unwrap();
                    for idx in 0..set.sites.len() {
                        // Keep just this member of the proposed set. A failure in
                        // the library itself can never confirm a client conflict.
                        let Some(text) = set.remove(source, Some(idx)) else {
                            continue;
                        };
                        if fs::read_to_string(&path)? != *source {
                            return Err("candidate changed before implementation control".into());
                        }
                        fs::write(&path, &text)?;
                        let run = check(runner, "impl-control")?;
                        if fs::read_to_string(&path)? != text {
                            return Err("implementation control changed its own source".into());
                        }
                        fs::write(&path, source)?;
                        if matches(runner, run) {
                            set.sites[idx].retained = Some(run);
                        }
                    }
                    group.verified = set.sites.iter().any(|site| site.retained.is_some());
                }
                causes.push(group);
            }
        }
    }
    Ok(causes)
}
