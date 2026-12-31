//! Preserve declaration boundaries even when a line diff shares closing
//! braces between a new impl and its neighbor. Rust syntax supplies hints
//! only. Reconstruct both byte strings and test hybrids with Cargo.
use super::hunks::{apply, Hunk, Lines};
use crate::Result;
use quote::ToTokens;
use std::collections::BTreeMap;
use syn::{spanned::Spanned, Item};

#[derive(Debug)]
struct Decl {
    key: String,
    label: String,
    start: usize,
    end: usize,
    children: Vec<Decl>,
}

struct Source<'a> {
    bytes: &'a [u8],
    offsets: Vec<usize>,
    items: Vec<Decl>,
}

fn signature(item: &Item) -> Option<String> {
    Some(match item {
        Item::Const(i) => format!("const {}", i.ident),
        Item::Enum(i) => format!("enum {}", i.ident),
        Item::Fn(i) => format!("fn {}", i.sig.ident),
        Item::Static(i) => format!("static {}", i.ident),
        Item::Struct(i) => format!("struct {}", i.ident),
        Item::Trait(i) => format!("trait {}", i.ident),
        Item::Type(i) => format!("type {}", i.ident),
        Item::Union(i) => format!("union {}", i.ident),
        Item::Impl(i) => {
            let ty = i.self_ty.to_token_stream();
            match &i.trait_ {
                Some((_, tr, _)) => format!("impl {} for {ty}", tr.to_token_stream()),
                None => format!("impl {ty}"),
            }
        }
        Item::Mod(i) => format!("mod {}", i.ident),
        Item::Macro(i) => format!("macro {}", i.ident.as_ref()?),
        _ => return None,
    })
}

impl<'a> Source<'a> {
    fn new(bytes: &'a [u8]) -> Option<Self> {
        let source = std::str::from_utf8(bytes).ok()?;
        let syntax = syn::parse_file(source).ok()?;
        let mut parsed = Self {
            bytes,
            offsets: super::hunks::positions(bytes),
            items: vec![],
        };
        parsed.collect(&syntax.items, "");
        Some(parsed)
    }

    fn collect(&mut self, items: &[Item], prefix: &str) {
        for item in items {
            if let Item::Mod(module) = item {
                if let Some((_, inner)) = &module.content {
                    self.collect(inner, &format!("{prefix}{}::", module.ident));
                    continue;
                }
            }
            let Some(label) = signature(item) else {
                continue;
            };
            let Some((start, end)) = self.bounds(item, self.items.last()) else {
                continue;
            };
            let mut children = vec![];
            // Members of a matched inherent impl can vary separately. A new
            // impl, a removed impl or a trait implementation stays intact.
            if let Item::Impl(block) = item {
                if block.trait_.is_none() {
                    for member in &block.items {
                        let (kind, name) = match member {
                            syn::ImplItem::Fn(m) => ("fn", &m.sig.ident),
                            syn::ImplItem::Const(m) => ("const", &m.ident),
                            syn::ImplItem::Type(m) => ("type", &m.ident),
                            _ => continue,
                        };
                        let Some((lo, hi)) = self.bounds(member, children.last()) else {
                            continue;
                        };
                        if lo <= start || hi >= end {
                            continue;
                        }
                        children.push(Decl {
                            key: format!("{kind} {name}"),
                            label: format!("{kind} {}::{name}", block.self_ty.to_token_stream()),
                            start: lo,
                            end: hi,
                            children: vec![],
                        });
                    }
                }
            }
            self.items.push(Decl {
                key: format!("{prefix}{label}"),
                label,
                start,
                end,
                children,
            });
        }
    }

    fn bounds(&self, item: &impl Spanned, previous: Option<&Decl>) -> Option<(usize, usize)> {
        let a = item.span().start();
        let b = item.span().end();
        let start = a.line.checked_sub(1)?;
        let mut end = b.line;
        if end <= start || end >= self.offsets.len() || previous.is_some_and(|d| d.end > start) {
            return None;
        }
        // A declaration sharing a line with other code stays in a gap.
        let row = |i: usize| {
            std::str::from_utf8(&self.bytes[self.offsets[i]..self.offsets[i + 1]])
                .expect("UTF-8 lines")
        };
        if !row(start).chars().take(a.column).all(char::is_whitespace)
            || !row(end - 1).chars().skip(b.column).all(char::is_whitespace)
        {
            return None;
        }
        while end + 1 < self.offsets.len() && row(end).trim().is_empty() {
            end += 1;
        }
        Some((start, end))
    }

    fn slice(&self, start: usize, end: usize) -> Lines {
        Lines {
            start: self.offsets[start],
            end: self.offsets[end],
            line: start + 1,
            count: end - start,
        }
    }
}

/// Prefer equal declarations, including configuration attributes, before
/// pairing the remaining occurrences by name. A new gated method can
/// precede an unchanged one with the very same name. Retain a monotone
/// subsequence so neither file's byte ranges can cross.
fn anchors(a: &[Decl], b: &[Decl], old: &Source<'_>, new: &Source<'_>) -> Vec<(usize, usize)> {
    fn source<'a>(input: &Source<'a>, item: &Decl) -> &'a [u8] {
        input.bytes[input.offsets[item.start]..input.offsets[item.end]].trim_ascii()
    }
    let mut exact = BTreeMap::<(&str, &[u8]), Vec<usize>>::new();
    for (j, d) in b.iter().enumerate().rev() {
        exact.entry((&d.key, source(new, d))).or_default().push(j);
    }
    let mut paired = vec![None; a.len()];
    let mut taken = vec![false; b.len()];
    for (i, d) in a.iter().enumerate() {
        if let Some(j) = exact
            .get_mut(&(d.key.as_str(), source(old, d)))
            .and_then(Vec::pop)
        {
            paired[i] = Some(j);
            taken[j] = true;
        }
    }
    let mut remaining = BTreeMap::<&str, Vec<usize>>::new();
    for (j, d) in b.iter().enumerate().rev() {
        if !taken[j] {
            remaining.entry(&d.key).or_default().push(j);
        }
    }
    let mut links = vec![];
    let mut top: Vec<(usize, usize)> = vec![];
    for (i, d) in a.iter().enumerate() {
        let Some(j) = paired[i].or_else(|| remaining.get_mut(d.key.as_str()).and_then(Vec::pop))
        else {
            continue;
        };
        let k = top.partition_point(|&(end, _)| end < j);
        let prev = k.checked_sub(1).map(|s| top[s].1);
        let current = (j, links.len());
        links.push((i, j, prev));
        if k == top.len() {
            top.push(current);
        } else {
            top[k] = current;
        }
    }
    let mut result = vec![];
    let mut next = top.last().map(|&(_, i)| i);
    while let Some(k) = next {
        let (i, j, prev) = links[k];
        result.push((i, j));
        next = prev;
    }
    result.reverse();
    result
}

pub(super) type Part = (Hunk, Option<String>);

fn display(name: &str) -> String {
    let short = name
        .chars()
        .take(160)
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect::<String>()
        .replace(" :: ", "::")
        .replace(" < ", "<")
        .replace(" >", ">")
        .replace(" ,", ",")
        .replace("& ", "&");
    if name.chars().nth(160).is_some() {
        format!("{short}…")
    } else {
        short
    }
}

struct Diff<'a> {
    a: &'a Source<'a>,
    b: &'a Source<'a>,
    x: usize,
    y: usize,
    parts: Vec<Part>,
}

impl Diff<'_> {
    fn emit(&mut self, i: usize, j: usize, name: Option<&str>) {
        let before = self.a.slice(self.x, i);
        let after = self.b.slice(self.y, j);
        if self.a.bytes[before.start..before.end] != self.b.bytes[after.start..after.end] {
            self.parts.push((Hunk { before, after }, name.map(display)));
        }
        (self.x, self.y) = (i, j);
    }

    fn walk(&mut self, a: &[Decl], b: &[Decl], old_end: usize, new_end: usize) {
        let (mut left, mut right) = (0, 0);
        let mut ends = anchors(a, b, self.a, self.b);
        ends.push((a.len(), b.len()));
        let line = |s: &Source<'_>, end: usize| s.offsets[end - 1]..s.offsets[end];
        for (i, j) in ends {
            let x = a.get(i).map_or(old_end, |d| d.start);
            let y = b.get(j).map_or(new_end, |d| d.start);
            let (mut u, mut v) = (x, y);
            // When the last member of an impl or inline module is new,
            // the closing brace follows the insertion on both sides.
            // Never manufacture a delete/insert pair for a shared suffix.
            let lo = a[left..i].last().map_or(self.x, |d| d.end);
            let hi = b[right..j].last().map_or(self.y, |d| d.end);
            while u > lo && v > hi && self.a.bytes[line(self.a, u)] == self.b.bytes[line(self.b, v)]
            {
                u -= 1;
                v -= 1;
            }
            let old = |pos: usize| if pos < i { a[pos].start } else { u };
            let new = |pos: usize| if pos < j { b[pos].start } else { v };
            // Retain all source between declarations, including imports,
            // attributes, module borders, comments and macro invocations.
            self.emit(old(left), new(right), None);
            for (k, d) in a.iter().enumerate().take(i).skip(left) {
                self.emit(d.end, new(right), Some(&d.label));
                self.emit(old(k + 1), new(right), None);
            }
            for (k, d) in b.iter().enumerate().take(j).skip(right) {
                self.emit(old(i), d.end, Some(&d.label));
                self.emit(old(i), new(k + 1), None);
            }
            self.emit(x, y, None);
            if let (Some(l), Some(r)) = (a.get(i), b.get(j)) {
                if !l.children.is_empty() && !r.children.is_empty() {
                    self.walk(&l.children, &r.children, l.end, r.end);
                } else {
                    self.emit(l.end, r.end, Some(&r.label));
                }
            }
            (left, right) = (i + 1, j + 1);
        }
    }
}

fn difference(a: &Source<'_>, b: &Source<'_>) -> Vec<Part> {
    let mut diff = Diff {
        a,
        b,
        x: 0,
        y: 0,
        parts: vec![],
    };
    diff.walk(&a.items, &b.items, a.offsets.len() - 1, b.offsets.len() - 1);
    diff.parts
}

// A file outside the supported grammar stays a complete file choice.
// It cannot be dropped just because we could not align its syntax.
pub(super) fn split(old: &[u8], new: &[u8]) -> Result<Option<Vec<Part>>> {
    if old.len() + new.len() > 8 * 1024 * 1024 || old.contains(&0) || new.contains(&0) {
        return Ok(None);
    }
    let (Some(a), Some(b)) = (Source::new(old), Source::new(new)) else {
        return Ok(None);
    };
    let changes = difference(&a, &b);
    if changes.is_empty()
        || apply(old, new, changes.iter().map(|p| p.0)) != new
        || apply(
            new,
            old,
            changes.iter().map(|p| Hunk {
                before: p.0.after,
                after: p.0.before,
            }),
        ) != old
    {
        return Err("declaration alignment did not reconstruct both inputs".into());
    }
    Ok(Some(changes))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nested_impl_between_changed_neighbors() {
        let before = "mod a {\n    fn prev() { old() }\n    fn next() {}\n}\n";
        let after = "mod a {\n    fn prev() { new() }\n    #[cfg(feature=\"std\")]\n    impl Clone for Widget {\n        fn clone(&self) -> Self { todo!() }\n    }\n    fn next() { new() }\n}\n";
        let edits = split(before.as_bytes(), after.as_bytes()).unwrap().unwrap();
        assert_eq!(edits.len(), 3);
        assert_eq!(edits[1].1.as_deref(), Some("impl Clone for Widget"));
        assert_eq!(edits[1].0.before.count, 0);
        assert_eq!(edits[1].0.after.line, 3);
        let subset = apply(
            before.as_bytes(),
            after.as_bytes(),
            [edits[0].0, edits[2].0].into_iter(),
        );
        assert_eq!(
            String::from_utf8(subset).unwrap(),
            "mod a {\n    fn prev() { new() }\n    fn next() { new() }\n}\n"
        );
    }

    #[test]
    fn split_members_only_of_paired_inherent_impls() {
        let a = b"impl Key {\n    fn read(&self) { a() }\n}\n";
        let b = b"impl Key {\n    fn read(&self) { b() }\n    /// New accessor\n    pub fn show(&self) {}\n}\nimpl Display for Key {\n    fn fmt(&self) {}\n}\n";
        let edits = split(a, b).unwrap().unwrap();
        assert_eq!(
            edits
                .iter()
                .map(|(_, name)| name.as_deref())
                .collect::<Vec<_>>(),
            vec![
                Some("fn Key::read"),
                Some("fn Key::show"),
                Some("impl Display for Key")
            ]
        );
        assert_eq!(edits[1].0.before.count, 0);
        assert_eq!(edits[1].0.after.count, 2);
        let subset = apply(a, b, [edits[0].0, edits[2].0].into_iter());
        assert_eq!(std::str::from_utf8(&subset).unwrap(),"impl Key {\n    fn read(&self) { b() }\n}\nimpl Display for Key {\n    fn fmt(&self) {}\n}\n");
    }

    #[test]
    fn prepended_cfg_sibling_is_one_insertion() {
        let a = "impl T {\n    #[cfg(feature=\"compat\")]\n    fn read(&self) -> u8 { 0 }\n}\n";
        let added = "    #[cfg(not(feature=\"compat\"))]\n    fn read(&self) -> u16 { 0 }\n";
        let b = a.replacen("    #[", &format!("{added}    #["), 1);
        for (before, after) in [(a, b.as_str()), (b.as_str(), a)] {
            let entries = split(before.as_bytes(), after.as_bytes()).unwrap().unwrap();
            assert_eq!(entries.len(), 1);
            let (h, name) = &entries[0];
            assert_eq!(name.as_deref(), Some("fn T::read"));
            let old = &before[h.before.start..h.before.end];
            let new = &after[h.after.start..h.after.end];
            assert!((old.is_empty() && new == added) || (new.is_empty() && old == added));
        }
    }

    #[test]
    fn changed_gaps_moves_duplicate_names_and_unparsed_files() {
        let items = [
            "/// π\r\nfn a() {}\r\n",
            "pub type T = usize;\r\n",
            "fn b() {}\r\n",
            "#[cfg(test)]\r\nfn a() {}\r\n",
        ];
        for left in 0..16 {
            for right in 0..16 {
                let old = (0..4)
                    .filter(|k| left & (1 << k) != 0)
                    .map(|i| items[i])
                    .collect::<String>();
                let new = "use inner::*;\r\n".to_owned()
                    + &(0..4)
                        .rev()
                        .filter(|k| right & (1 << k) != 0)
                        .map(|i| items[i])
                        .collect::<String>();
                let changes = split(old.as_bytes(), new.as_bytes()).unwrap().unwrap();
                for mask in 0..(1 << changes.len()) {
                    let partial = apply(
                        old.as_bytes(),
                        new.as_bytes(),
                        changes
                            .iter()
                            .enumerate()
                            .filter_map(|(k, c)| (mask & (1 << k) != 0).then_some(c.0)),
                    );
                    let mut other = new.as_bytes().to_vec();
                    for (i, (h, _)) in changes.iter().enumerate().rev() {
                        if mask & (1 << i) == 0 {
                            other.splice(
                                h.after.start..h.after.end,
                                old.as_bytes()[h.before.start..h.before.end].iter().copied(),
                            );
                        }
                    }
                    assert_eq!(partial, other);
                }
            }
        }
        assert!(split(b"broken {", b"fn repaired() {}").unwrap().is_none());
        assert!(split(b"fn a() {}\0", b"").unwrap().is_none());
    }
}
