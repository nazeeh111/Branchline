//! Stable-toolchain caller proposals from unexpanded Rust. A name seen in
//! source may be private, cfg-disabled, aliased or generated differently.
//! Never classify a build here. Cargo evaluates both sides of every probe.
use crate::{
    conditional::Files,
    model::{Origin, Probe},
};
use quote::ToTokens;
use std::collections::{BTreeMap as Map, BTreeSet as Set};
use syn::{spanned::Spanned, FnArg, GenericParam, Item, Type, UseTree, Visibility};

#[derive(Default)]
struct Index {
    modules: Set<String>,
    exports: Vec<(String, String, String)>,
    definitions: Map<String, (String, String)>,
    functions: Map<String, (String, String)>,
    methods: Map<(String, String), (usize, String)>,
    traits: Map<(String, String), Set<String>>,
    slices: Map<String, Set<String>>,
    writes: Map<String, String>,
    variants: Map<(String, String), String>,
    missed: Vec<String>,
}

fn public(v: &Visibility) -> bool {
    matches!(v, Visibility::Public(_))
}

fn type_name(ty: &Type) -> Option<String> {
    let Type::Path(path) = ty else { return None };
    Some(path.path.segments.last()?.ident.to_string())
}

fn args(g: &syn::Generics) -> String {
    let args: Vec<_> = g
        .params
        .iter()
        .map(|p| match p {
            GenericParam::Lifetime(_) => "'static",
            GenericParam::Type(_) => "u32",
            GenericParam::Const(k) => match type_name(&k.ty).as_deref() {
                Some("bool") => "false",
                Some("char") => "'x'",
                _ => "16",
            },
        })
        .collect();
    if args.is_empty() {
        String::new()
    } else {
        format!("<{}>", args.join(", "))
    }
}

fn primitive(t: &Type) -> Option<String> {
    let s = type_name(t)?;
    matches!(
        s.as_str(),
        "bool"
            | "char"
            | "usize"
            | "isize"
            | "u8"
            | "u16"
            | "u32"
            | "u64"
            | "u128"
            | "i8"
            | "i16"
            | "i32"
            | "i64"
            | "i128"
            | "f32"
            | "f64"
    )
    .then_some(s)
}

fn signature(f: &syn::Signature) -> Option<String> {
    if f.unsafety.is_some()
        || f.abi.is_some()
        || f.asyncness.is_some()
        || !f.generics.params.is_empty()
    {
        return None;
    }
    let inputs = f
        .inputs
        .iter()
        .map(|arg| match arg {
            FnArg::Typed(t) => primitive(&t.ty),
            _ => None,
        })
        .collect::<Option<Vec<_>>>()?;
    let result = match &f.output {
        syn::ReturnType::Default => "()".into(),
        syn::ReturnType::Type(_, t) => primitive(t)?,
    };
    Some(format!("fn({}) -> {result}", inputs.join(", ")))
}

fn imports(tree: &UseTree, out: &mut Vec<(String, String)>) {
    match tree {
        UseTree::Path(v) => imports(&v.tree, out),
        UseTree::Group(v) => v.items.iter().for_each(|p| imports(p, out)),
        UseTree::Name(v) => out.push((v.ident.to_string(), v.ident.to_string())),
        UseTree::Rename(v) => out.push((v.ident.to_string(), v.rename.to_string())),
        UseTree::Glob(_) => {}
    }
}

impl Index {
    fn read(files: &Files) -> Self {
        let mut index = Self::default();
        for (path, bytes) in files {
            if !crate::conditional::variable(path) || !path.ends_with(".rs") {
                continue;
            }
            let module = path.trim_start_matches("src/").trim_end_matches(".rs");
            let prefix = if path == "src/lib.rs" {
                String::new()
            } else {
                format!("{}::", module.trim_end_matches("/mod").replace('/', "::"))
            };
            match std::str::from_utf8(bytes)
                .ok()
                .and_then(|s| syn::parse_file(s).ok())
            {
                Some(source) => index.collect(&source.items, &prefix, path),
                None => index.missed.push(path.clone()),
            }
        }
        index
    }

    fn collect(&mut self, items: &[Item], module: &str, file: &str) {
        for item in items {
            let loc = format!("{file}:{}", item.span().start().line);
            let info = match item {
                Item::Struct(s) if public(&s.vis) => Some((&s.ident, &s.generics, &s.attrs)),
                Item::Enum(e) if public(&e.vis) => {
                    for v in &e.variants {
                        if let syn::Fields::Unit = v.fields {
                            self.variants
                                .insert((e.ident.to_string(), v.ident.to_string()), loc.clone());
                        }
                    }
                    Some((&e.ident, &e.generics, &e.attrs))
                }
                _ => None,
            };
            if let Some((ident, generics, attrs)) = info {
                let name = ident.to_string();
                self.definitions
                    .insert(name.clone(), (args(generics), loc.clone()));
                self.exports
                    .push((module.to_owned(), name.clone(), name.clone()));
                for attr in attrs.iter().filter(|a| a.path().is_ident("derive")) {
                    if let Ok(list) = attr.parse_args_with(
                        syn::punctuated::Punctuated::<syn::Path, syn::Token![,]>::parse_terminated,
                    ) {
                        for t in list {
                            if let Some(s) = t.segments.last() {
                                self.traits
                                    .entry((name.clone(), s.ident.to_string()))
                                    .or_default()
                                    .insert(s.ident.to_string());
                            }
                        }
                    }
                }
            }
            match item {
                Item::Mod(m) => {
                    let next = format!("{module}{}::", m.ident);
                    if public(&m.vis) {
                        self.modules.insert(next.clone());
                    }
                    if let Some((_, members)) = &m.content {
                        self.collect(members, &next, file);
                    }
                }
                Item::Use(u) if public(&u.vis) => {
                    let mut names = vec![];
                    imports(&u.tree, &mut names);
                    for (from, to) in names {
                        if from != "self" && to != "_" {
                            self.exports.push((module.to_owned(), from, to));
                        }
                    }
                }
                Item::Fn(f) if public(&f.vis) => {
                    let name = f.sig.ident.to_string();
                    self.exports
                        .push((module.to_owned(), name.clone(), name.clone()));
                    if let Some(sig) = signature(&f.sig) {
                        self.functions.insert(name, (sig, loc));
                    }
                }
                Item::Trait(t) if public(&t.vis) => {
                    let name = t.ident.to_string();
                    self.exports
                        .push((module.to_owned(), name.clone(), name.clone()));
                    for m in &t.items {
                        if let syn::TraitItem::Fn(m) = m {
                            let mut iter = m.sig.inputs.iter();
                            if let (Some(FnArg::Receiver(r)), Some(FnArg::Typed(arg)), None) =
                                (iter.next(), iter.next(), iter.next())
                            {
                                if r.mutability.is_some()
                                    && primitive(&arg.ty).as_deref() == Some("u8")
                                {
                                    self.writes
                                        .entry(name.clone())
                                        .or_insert_with(|| m.sig.ident.to_string());
                                }
                            }
                        }
                    }
                }
                Item::Impl(i) => {
                    let ty = type_name(&i.self_ty);
                    if let Some((_, tr, _)) = &i.trait_ {
                        let Some(segment) = tr.segments.last() else {
                            continue;
                        };
                        let name = segment.ident.to_string();
                        if let Type::Reference(r) = &*i.self_ty {
                            if r.mutability.is_some() && matches!(r.elem.as_ref(), Type::Slice(_)) {
                                self.slices
                                    .entry(name.clone())
                                    .or_default()
                                    .insert(r.elem.to_token_stream().to_string());
                            }
                        }
                        if let Some(t) = ty {
                            self.traits
                                .entry((t, name))
                                .or_default()
                                .insert(segment.to_token_stream().to_string());
                        }
                    } else if let Some(t) = ty {
                        for m in &i.items {
                            if let syn::ImplItem::Fn(m) = m {
                                if public(&m.vis) && m.sig.receiver().is_some() {
                                    self.methods.insert(
                                        (t.clone(), m.sig.ident.to_string()),
                                        (
                                            m.sig.inputs.len(),
                                            format!("{file}:{}", m.span().start().line),
                                        ),
                                    );
                                }
                            }
                        }
                    }
                }
                _ => {}
            }
        }
    }

    fn paths(&self) -> Map<String, String> {
        let mut result = Map::new();
        for (module, from, to) in &self.exports {
            let mut prefix = String::new();
            if module.split("::").filter(|s| !s.is_empty()).all(|name| {
                prefix.push_str(name);
                prefix.push_str("::");
                self.modules.contains(&prefix)
            }) {
                result.insert(format!("api::{module}{to}"), from.clone());
            }
        }
        result
    }
}

pub(super) fn candidates(inputs: &[Files; 2]) -> (Vec<Probe>, Vec<String>) {
    let old = Index::read(&inputs[0]);
    let new = Index::read(&inputs[1]);
    let mut proposals = vec![];
    let mut seen = Set::new();
    let updated = new.paths();
    let mut add = |rule: &str,
                   symbol: &str,
                   body: String,
                   before: Option<&String>,
                   after: Option<&String>| {
        if proposals.len() > 256
            || !seen.insert(body.clone())
            || crate::model::parse_body(&body).is_err()
        {
            return;
        }
        proposals.push(Probe {
            id: format!("s{:03}-{rule}", proposals.len()),
            when: "true".into(),
            body,
            origin: Some(Origin {
                rule: rule.to_owned(),
                symbol: symbol.to_owned(),
                before: before.cloned(),
                after: after.cloned(),
            }),
        });
    };
    for (path, name) in old.paths() {
        if !updated.contains_key(&path) {
            add(
                "export-removed",
                &path,
                format!("use {path} as _;"),
                None,
                None,
            );
            continue;
        }
        if let (Some((a, loc)), Some((b, other))) =
            (old.functions.get(&name), new.functions.get(&name))
        {
            if a != b {
                add(
                    "function-signature",
                    &path,
                    format!("let _: {a} = {path};"),
                    Some(loc),
                    Some(other),
                );
            }
        }
        if let (Some(lhs), Some(rhs), Some(method)) = (
            old.slices.get(&name),
            new.slices.get(&name),
            old.writes.get(&name),
        ) {
            if lhs.len() == 1 && rhs.len() > 1 {
                add("slice-impl-inference",&path,format!("use {path};\nlet mut buf = &mut [Default::default(); 8][..];\nbuf.{method}(1);"),None,None);
            }
        }
        let Some((params, loc)) = old.definitions.get(&name) else {
            continue;
        };
        let ty = format!("{path}{params}");
        let after = new.definitions.get(&name).map(|p| &p.1);
        let n = |index: &Index, tr: &str| {
            index
                .traits
                .get(&(name.clone(), tr.into()))
                .map_or(0, Set::len)
        };
        for (t, expr) in [
            ("AsRef", "value.as_ref()"),
            ("AsMut", "value.as_mut()"),
            ("Borrow", "core::borrow::Borrow::borrow(&value)"),
            (
                "BorrowMut",
                "core::borrow::BorrowMut::borrow_mut(&mut value)",
            ),
            ("Into", "value.into()"),
        ] {
            if n(&new, t) > n(&old, t) {
                let mutable = if t.ends_with("Mut") { "mut " } else { "" };
                add(
                    "inference",
                    &path,
                    format!("let _ = |{mutable}value: {ty}| {{ let _ = {expr}; }};"),
                    Some(loc),
                    after,
                );
            }
        }
        if n(&new, "Clone") > 0 && n(&old, "Clone") == 0 {
            add(
                "reference-clone",
                &path,
                format!("let _ = |value: &{ty}| {{ let _: &{ty} = value.clone(); }};"),
                Some(loc),
                after,
            );
        }
        if n(&new, "Copy") == 0 && n(&old, "Copy") > 0 {
            add(
                "copy-removed",
                &path,
                format!("let _ = |value: {ty}| {{ let _a = value; let _b = value; }};"),
                Some(loc),
                after,
            );
        }
        for ((owner, method), (arity, at)) in new
            .methods
            .range((name.clone(), String::new())..)
            .take_while(|((t, _), _)| t == &name)
        {
            if old.methods.contains_key(&(owner.clone(), method.clone())) {
                continue;
            }
            let (param, arg) = if *arity == 1 {
                (", _: u8", "1")
            } else {
                ("", "")
            };
            add("inherent-shadow",&format!("{path}::{method}"),format!("trait Extension {{ fn {method}(&self{param}); }}\nimpl Extension for {ty} {{ fn {method}(&self{param}) {{}} }}\nlet _ = |v: &{ty}| v.{method}({arg});"),Some(loc),Some(at));
        }
        for (key, at) in old
            .variants
            .range((name.clone(), String::new())..)
            .take_while(|((t, _), _)| t == &name)
        {
            if !new.variants.contains_key(key) {
                add(
                    "unit-variant",
                    &format!("{path}::{}", key.1),
                    format!("let _: {ty} = {path}::{};", key.1),
                    Some(at),
                    after,
                );
            }
        }
    }
    let mut missed = old.missed;
    missed.extend(new.missed);
    missed.sort();
    missed.dedup();
    (proposals, missed)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tree(src: &str) -> Files {
        Files::from([("src/lib.rs".into(), src.as_bytes().into())])
    }

    #[test]
    fn renamed_export_is_probed_with_its_public_spelling() {
        let before =
            "mod internals {pub struct Token<const N: usize>;} pub use internals::Token as Handle;";
        let after = format!(
            "{before} impl<const N: usize> internals::Token<N> {{pub fn read(&self) {{}}}}"
        );
        let (p, missing) = candidates(&[tree(before), tree(&after)]);
        assert!(missing.is_empty());
        assert_eq!(p.len(), 1);
        assert!(p[0].body.contains("api::Handle<16>"));
        assert!(p[0].body.contains("v.read(1)"));
    }

    #[test]
    fn unsupported_source_retains_a_coverage_gap() {
        let (_, missing) = candidates(&[tree("pub struct Old;"), tree("unclosed {")]);
        assert_eq!(missing, ["src/lib.rs"]);
    }
}
