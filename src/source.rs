//! Partition a single-file downstream library by the cfg predicates it reads.
//! Compile the actual original file once per nonempty cofactor. Unknown syntax
//! and other ways of observing cfg force individual builds instead.
use crate::guard::{Bdd, Id};
use proc_macro2::{Delimiter, TokenStream, TokenTree};
use serde::Serialize;
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::Path,
};
use syn::{punctuated::Punctuated, Expr, Lit, Meta, Token};

#[derive(Serialize, Debug)]
pub struct Partition {
    pub guards: BTreeMap<String, Id>,
    pub barrier: Option<String>,
    #[serde(skip)]
    bytes: Option<String>,
}

impl Partition {
    pub fn inspect(path: &Path, names: &[String], bdd: &mut Bdd) -> Self {
        let mut inspect = || -> Result<Self, &'static str> {
            if fs::metadata(path).map_err(|_| "source unavailable")?.len() > 2 * 1024 * 1024 {
                return Err("large source file");
            }
            let bytes = fs::read_to_string(path).map_err(|_| "non-UTF8 or unreadable source")?;
            let file = syn::parse_file(&bytes).map_err(|_| "unknown Rust syntax")?;
            if file.shebang.is_some() {
                return Err("source shebang");
            }
            let tokens = bytes
                .parse::<TokenStream>()
                .map_err(|_| "unknown source tokens")?;
            let mut expressions = BTreeSet::new();
            scan(tokens, names, &mut expressions, 0)?;
            let mut guards = BTreeMap::new();
            for expr in expressions {
                guards.insert(
                    expr.clone(),
                    bdd.parse(&expr).map_err(|_| "unsupported cfg condition")?,
                );
            }
            Ok(Self {
                guards,
                barrier: None,
                bytes: Some(bytes),
            })
        };
        inspect().unwrap_or_else(|reason| Self {
            guards: BTreeMap::new(),
            barrier: Some(reason.to_owned()),
            bytes: None,
        })
    }

    pub fn class(&self, path: &Path, bdd: &mut Bdd, context: Id, mask: u64) -> Option<Id> {
        let original = self.bytes.as_ref()?;
        if &fs::read_to_string(path).ok()? != original {
            return None;
        }
        let mut region = context;
        for &guard in self.guards.values() {
            region = if bdd.holds(guard, mask) {
                bdd.and(region, guard)
            } else {
                bdd.minus(region, guard)
            };
        }
        Some(region)
    }
}

fn condition(meta: &Meta, names: &[String], depth: usize) -> Result<String, &'static str> {
    if depth > 64 {
        return Err("deep cfg");
    }
    if let Meta::NameValue(nv) = meta {
        if nv.path.is_ident("feature") {
            if let Expr::Lit(x) = &nv.value {
                if let Lit::Str(s) = &x.lit {
                    let name = s.value();
                    if x.attrs.is_empty() && names.contains(&name) && s.suffix().is_empty() {
                        return Ok(name);
                    }
                }
            }
        }
    }
    if let Meta::List(list) = meta {
        let args = list
            .parse_args_with(Punctuated::<Meta, Token![,]>::parse_terminated)
            .map_err(|_| "unknown cfg operands")?;
        let parts = args
            .iter()
            .map(|m| condition(m, names, depth + 1))
            .collect::<Result<Vec<_>, _>>()?;
        if list.path.is_ident("not") && parts.len() == 1 {
            return Ok(format!("!({})", parts[0]));
        }
        if list.path.is_ident("all") {
            return Ok(if parts.is_empty() {
                "true".to_owned()
            } else {
                format!("({})", parts.join(" && "))
            });
        }
        if list.path.is_ident("any") {
            return Ok(if parts.is_empty() {
                "false".to_owned()
            } else {
                format!("({})", parts.join(" || "))
            });
        }
    }
    Err("cfg is not a declared local feature expression")
}

fn scan(
    tokens: TokenStream,
    names: &[String],
    guards: &mut BTreeSet<String>,
    depth: usize,
) -> Result<(), &'static str> {
    if depth > 128 {
        return Err("deep token tree");
    }
    let mut iter = tokens.into_iter().peekable();
    while let Some(token) = iter.next() {
        match token {
            TokenTree::Ident(name)
                if matches!(name.to_string().as_str(), "mod" | "macro" | "macro_rules") =>
            {
                return Err("module or macro declaration")
            }
            TokenTree::Punct(p) if p.as_char() == '!' => {
                return Err("macro or other opaque tokens")
            }
            TokenTree::Punct(p) if p.as_char() == '#' => {
                if matches!(iter.peek(), Some(TokenTree::Punct(p)) if p.as_char()=='!') {
                    iter.next();
                }
                let Some(TokenTree::Group(g)) = iter.next() else {
                    return Err("unknown attribute");
                };
                if g.delimiter() != Delimiter::Bracket {
                    return Err("unknown attribute");
                }
                match syn::parse2::<Meta>(g.stream()).map_err(|_| "opaque attribute")? {
                    Meta::List(m) if m.path.is_ident("cfg") => {
                        let pred = m
                            .parse_args_with(Punctuated::<Meta, Token![,]>::parse_terminated)
                            .map_err(|_| "invalid cfg")?;
                        if pred.len() != 1 {
                            return Err("invalid cfg arity");
                        }
                        guards.insert(condition(&pred[0], names, 0)?);
                    }
                    Meta::NameValue(m)
                        if m.path.is_ident("doc")
                            && matches!(&m.value, Expr::Lit(x) if x.attrs.is_empty() && matches!(x.lit,Lit::Str(_))) =>
                        {}
                    _ => return Err("attribute other than cfg or literal documentation"),
                }
            }
            TokenTree::Group(g) => scan(g.stream(), names, guards, depth + 1)?,
            _ => {}
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn fails_closed_at_other_cfg_observers() {
        let names = vec!["a".to_owned()];
        for source in [
            "mod hidden;",
            "let _ = cfg!(feature=\"a\");",
            "#[cfg_attr(feature=\"a\",path=\"other.rs\")]",
            "#[derive(Clone)]",
            "#[cfg(unix)]",
            "const N: &str=env!(\"CARGO_FEATURE_A\");",
            "#[cfg(feature=\"missing\")]",
            "#[doc=include_str!(\"file\")]",
        ] {
            assert!(
                scan(source.parse().unwrap(), &names, &mut BTreeSet::new(), 0).is_err(),
                "{source}"
            );
        }
    }
}
