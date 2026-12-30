//! Generate a ranked list of feature interventions. Source and diagnostic
//! matches are search hints. They never justify reuse or a repair by themselves.
use super::{build::ErrorSite, lock::Package, units::Unit, Trial};
use crate::model::valid_name;
use proc_macro2::{TokenStream, TokenTree};
use quote::ToTokens;
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet as Set};
use std::path::Path;
use syn::visit::Visit;

const FLAGS: usize = 8;
const FILES: usize = 384;
const MAX_SOURCE: u64 = 4 * 1024 * 1024;

#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize)]
pub struct Hint {
    pub feature: String,
    pub basis: &'static str,
    pub evidence: String,
}

pub struct Candidate {
    pub package: Package,
    pub flags: Vec<String>,
    pub hints: Vec<Hint>,
}

fn terms(errors: &[ErrorSite]) -> Set<String> {
    errors
        .iter()
        .flat_map(|d| d.message.split('`').skip(1).step_by(2))
        .flat_map(|s| s.split(|c: char| !c.is_ascii_alphanumeric() && c != '_'))
        .filter(|s| s.len() > 1 && valid_name(s))
        .map(str::to_owned)
        .collect()
}

fn gates(tokens: TokenStream, out: &mut Set<String>) {
    let mut tokens = tokens.into_iter();
    while let Some(t) = tokens.next() {
        match t {
            TokenTree::Group(g) => gates(g.stream(), out),
            TokenTree::Ident(ident) if ident == "feature" => {
                if let (Some(TokenTree::Punct(eq)), Some(TokenTree::Literal(s))) =
                    (tokens.next(), tokens.next())
                {
                    if eq.as_char() == '=' {
                        if let Ok(name) = syn::parse_str::<syn::LitStr>(&s.to_string()) {
                            if valid_name(&name.value()) {
                                out.insert(name.value());
                            }
                        }
                    }
                }
            }
            _ => {}
        }
    }
}

struct Match<'a> {
    wanted: &'a Set<String>,
    path: &'a str,
    guards: Set<String>,
    found: &'a mut Set<Hint>,
}

impl Match<'_> {
    fn push(&mut self, attrs: &[syn::Attribute]) -> Set<String> {
        let old = self.guards.clone();
        for a in attrs
            .iter()
            .filter(|a| a.path().is_ident("cfg") || a.path().is_ident("cfg_attr"))
        {
            gates(a.meta.to_token_stream(), &mut self.guards);
        }
        old
    }

    fn observe(&mut self, name: &str, attr: &[syn::Attribute]) {
        if !self.wanted.contains(name) {
            return;
        }
        let old = self.push(attr);
        for feature in &self.guards {
            self.found.insert(Hint {
                feature: feature.clone(),
                basis: "source",
                evidence: format!("{} · {}", self.path, name),
            });
        }
        self.guards = old;
    }
}

impl<'ast> Visit<'ast> for Match<'_> {
    fn visit_item_mod(&mut self, item: &'ast syn::ItemMod) {
        let old = self.push(&item.attrs);
        self.observe(&item.ident.to_string(), &[]);
        if let Some((_, items)) = &item.content {
            for i in items {
                self.visit_item(i);
            }
        }
        self.guards = old;
    }
    fn visit_item_impl(&mut self, item: &'ast syn::ItemImpl) {
        let old = self.push(&item.attrs);
        if let syn::Type::Path(ty) = item.self_ty.as_ref() {
            if let Some(seg) = ty.path.segments.last() {
                self.observe(&seg.ident.to_string(), &[]);
            }
        }
        for i in &item.items {
            if let syn::ImplItem::Fn(f) = i {
                self.observe(&f.sig.ident.to_string(), &f.attrs);
            }
        }
        self.guards = old;
    }
    fn visit_item_fn(&mut self, i: &'ast syn::ItemFn) {
        self.observe(&i.sig.ident.to_string(), &i.attrs);
    }
    fn visit_item_struct(&mut self, i: &'ast syn::ItemStruct) {
        self.observe(&i.ident.to_string(), &i.attrs);
    }
    fn visit_item_enum(&mut self, i: &'ast syn::ItemEnum) {
        self.observe(&i.ident.to_string(), &i.attrs);
    }
    fn visit_item_type(&mut self, i: &'ast syn::ItemType) {
        self.observe(&i.ident.to_string(), &i.attrs);
    }
    fn visit_item_trait(&mut self, i: &'ast syn::ItemTrait) {
        self.observe(&i.ident.to_string(), &i.attrs);
    }
}

fn source(root: &Path, wanted: &Set<String>, found: &mut Set<Hint>) {
    let mut left = MAX_SOURCE;
    let mut paths = Set::from([root.join("src")]);
    for _ in 0..FILES {
        let Some(file) = paths.pop_first() else { break };
        let Ok(stat) = file.symlink_metadata() else {
            continue;
        };
        if stat.is_dir() {
            if let Ok(items) = std::fs::read_dir(&file) {
                for entry in items.take(FILES).flatten() {
                    paths.insert(entry.path());
                }
            }
            continue;
        }
        if !stat.is_file()
            || file.extension().and_then(|s| s.to_str()) != Some("rs")
            || stat.len() > left
            || stat.len() > 512 * 1024
        {
            continue;
        }
        left -= stat.len();
        let Ok(s) = std::fs::read_to_string(&file) else {
            continue;
        };
        if !s.contains("feature") || !wanted.iter().any(|name| s.contains(name)) {
            continue;
        }
        let Ok(tree) = syn::parse_file(&s) else {
            continue;
        };
        let Ok(path) = file.strip_prefix(root) else {
            continue;
        };
        Match {
            wanted,
            path: &path.to_string_lossy().replace('\\', "/"),
            guards: Set::new(),
            found,
        }
        .visit_file(&tree);
    }
}

fn eligible(unit: &Unit, name: &String) -> bool {
    unit.available.contains(name) && !unit.enabled.contains(name) && valid_name(name)
}

pub fn candidates(before: &Trial, after: &Trial) -> Vec<Candidate> {
    ranked(&before.units, &after.units, &after.result.errors)
}

pub fn ranked(
    before: &BTreeMap<Package, Unit>,
    after: &BTreeMap<Package, Unit>,
    errors: &[ErrorSite],
) -> Vec<Candidate> {
    let names = terms(errors);
    let mut result = vec![];
    let mut remaining = 10;
    for (p, new) in after {
        let old = before.get(p);
        let mut hints = Set::new();
        if let Some(u) = old {
            for f in &u.enabled {
                if eligible(new, f) {
                    hints.insert(Hint {
                        feature: f.clone(),
                        basis: "lost",
                        evidence: p.label(),
                    });
                }
            }
        }
        // Inspect only changed direct libraries or crates named in a diagnostic.
        if old.is_none()
            && remaining > 0
            && (new.direct || names.contains(&p.name.replace('-', "_")))
            && new.available.iter().any(|f| eligible(new, f))
        {
            remaining -= 1;
            source(&new.root, &names, &mut hints);
        }
        hints.retain(|h| eligible(new, &h.feature));
        if hints.is_empty() {
            continue;
        }
        // A token in a compiler message can refer to a crate, type, method,
        // or feature. It may prioritize an observed loss or an actual source
        // gate, but it can never nominate an unrelated feature by itself.
        let rank = |h: &Hint| {
            // When the compiler names a specific operation and the new
            // library has a matching source gate, prefer that exact match
            // over unrelated losses on a different release of the same crate.
            let tier = match h.basis {
                "source" if names.contains(&h.feature) => 0,
                "lost" if new.direct && names.contains(&p.name.replace('-', "_")) => 1,
                "source" if names.contains(&p.name.replace('-', "_")) => 2,
                "lost" if new.direct => 3,
                "source" => 4,
                _ => 5,
            };
            (h.feature == "default", tier, !names.contains(&h.feature))
        };
        let mut sorted: Vec<_> = hints.iter().collect();
        sorted.sort_by_key(|h| rank(h));
        let first = rank(sorted[0]);
        let mut flags = vec![];
        for h in sorted {
            if !flags.contains(&h.feature) && flags.len() < FLAGS {
                flags.push(h.feature.clone());
            }
        }
        let c = Candidate {
            package: p.clone(),
            flags,
            hints: hints.into_iter().collect(),
        };
        result.push(((first, !new.direct, p.label()), c));
    }
    result.sort_by(|a, b| a.0.cmp(&b.0));
    result.into_iter().map(|(_, c)| c).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn names_from_errors_find_gated_derives_and_impls_in_nested_modules() {
        let source = r#"
        #[cfg_attr(feature="shape", derive(Show))]
        pub struct Number;
        #[cfg(feature="transport")]
        mod codecs { impl Decode for Number { fn receive() {} } }
        #[cfg(feature="unrelated")] struct Other;
        "#;
        let mut out = Set::new();
        let wanted = Set::from(["Number".into()]);
        Match {
            wanted: &wanted,
            path: "src/number.rs",
            guards: Set::new(),
            found: &mut out,
        }
        .visit_file(&syn::parse_file(source).unwrap());
        assert_eq!(
            out.into_iter().map(|h| h.feature).collect::<Vec<_>>(),
            ["shape", "transport"]
        );
    }
}
