//! Test the actual source of a derived implementation. A failed type check
//! inside the library never counts as a successful intervention.
use super::{Collect, Kind};
use proc_macro2::Span;
use syn::{punctuated::Punctuated, spanned::Spanned, Attribute, Ident, Path, Token};

type Names = Punctuated<Path, Token![,]>;

// Preserve every other derive and any outer attributes. Remove a neighboring
// delimiter only when there are items to its left or right.
fn deletion(attr: &Attribute, items: &Names, first: usize, last: usize) -> Option<Span> {
    if first == 0 && last + 1 == items.len() {
        return Some(attr.span());
    }
    let comma = |i| Some(items.pairs().nth(i)?.punct()?.span());
    if last + 1 < items.len() || items.trailing_punct() {
        items[first].span().join(comma(last)?)
    } else {
        comma(first.checked_sub(1)?)?.join(items[last].span())
    }
}

impl Collect<'_> {
    pub(super) fn derive(&mut self, owner: &Ident, attrs: &[Attribute]) {
        for attr in attrs.iter().filter(|a| a.path().is_ident("derive")) {
            let Ok(items) = attr.parse_args_with(Names::parse_terminated) else {
                continue;
            };
            let Some(i) = items.iter().position(|p| p.is_ident("Clone")) else {
                continue;
            };
            let mut record = |first, last, names| {
                let Some(span) = deletion(attr, &items, first, last) else {
                    return;
                };
                // Leave comments and complex attributes untouched. The offline
                // replayer can independently check these exact token forms.
                if let Some(text) = self.src.get(span.byte_range()) {
                    if text.contains('/') {
                        return;
                    }
                }
                self.add(
                    span,
                    format!("derived {names} for {owner}"),
                    owner.to_string(),
                    Kind::Derived,
                );
            };
            record(i, i, "Clone");
            // Copy requires Clone. If the single deletion breaks the upstream
            // crate, test a separately labeled *joint* intervention. Only
            // adjacent traits can be removed with one contiguous edit.
            if let Some(j) = items.iter().position(|p| p.is_ident("Copy")) {
                if i.abs_diff(j) == 1 {
                    record(i.min(j), i.max(j), "Clone and Copy");
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cause::index;

    fn edits(text: &str) -> Vec<(String, String)> {
        let entries = index(&[(std::path::PathBuf::from("src/lib.rs"), text.to_owned())].into());
        entries
            .into_iter()
            .filter(|e| matches!(e.kind, Kind::Derived))
            .map(|e| {
                let mut s = text.to_owned();
                s.replace_range(e.range, "");
                syn::parse_file(&s).unwrap();
                (e.key, s)
            })
            .collect()
    }

    #[test]
    fn removal_preserves_neighboring_attributes_and_names() {
        for (before, after) in [
            ("#[derive(Clone)]", ""),
            ("#[derive(Debug, Clone)]", "#[derive(Debug)]"),
            ("#[derive(Clone, Debug)]", "#[derive( Debug)]"),
            ("#[derive(Debug,Clone,Eq)]", "#[derive(Debug,Eq)]"),
            ("#[derive(Debug,Clone,)]", "#[derive(Debug,)]"),
        ] {
            let start = "// λ\n#[repr(C)]\n";
            let end = "\npub struct Item(u32);";
            assert_eq!(
                edits(&format!("{start}{before}{end}")),
                vec![(
                    "derived Clone for Item".into(),
                    format!("{start}{after}{end}")
                )]
            );
        }
        assert!(edits("#[derive(local::Clone)] struct A;").is_empty());
        assert!(edits("#[derive(Clone /* explanation */, Debug)] enum A {}").is_empty());
    }

    #[test]
    fn joint_edits_are_separate_and_never_remove_another_trait() {
        let e = edits("#[derive(Debug,Copy,Clone)] pub enum E {A}");
        assert_eq!(e.len(), 2);
        assert_eq!(e[0].1, "#[derive(Debug,Copy)] pub enum E {A}");
        assert_eq!(e[1].0, "derived Clone and Copy for E");
        assert_eq!(e[1].1, "#[derive(Debug)] pub enum E {A}");
        assert_eq!(edits("#[derive(Copy, Debug, Clone)] struct T;").len(), 1);
    }
}
