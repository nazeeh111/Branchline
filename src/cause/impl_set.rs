//! Some added conversions are redundant explanations of the same inference
//! error. Others have dependants that stop the library itself from compiling
//! after a single deletion. Propose a bounded set and check its members again.
//! Syntax proposes edits. Only ordinary compiler outcomes establish evidence.
use super::{Cause, Edits, Entry, Kind};
use serde::Serialize;
use std::{collections::BTreeMap, ops::Range, path::PathBuf};

#[derive(Debug, Serialize)]
pub struct Site {
    pub key: String,
    pub first: usize,
    pub last: usize,
    pub range: Range<usize>,
    // A matching diagnostic with this site left intact and all others removed.
    // Absence makes no claim about this member on its own.
    pub retained: Option<usize>,
}

#[derive(Debug, Serialize)]
pub struct ImplSet {
    pub sites: Vec<Site>,
}

impl ImplSet {
    pub(super) fn remove(&self, original: &str, keep: Option<usize>) -> Option<String> {
        let mut text = original.to_owned();
        let mut limit = text.len();
        for (i, site) in self.sites.iter().enumerate().rev() {
            let span = site.range.clone();
            if span.start >= span.end || span.end > limit || original.get(span.clone()).is_none() {
                return None;
            }
            limit = span.start;
            if keep != Some(i) {
                text.replace_range(span, "");
            }
        }
        syn::parse_file(&text).ok()?;
        Some(text)
    }
}

// Keep the search local to one source file. Match the nominal receiver and
// the changed trait. A companion is considered only for the corresponding
// trait argument and full receiver (BorrowMut: Borrow, PartialOrd: PartialEq).
pub(super) fn propose(
    new: &BTreeMap<PathBuf, String>,
    left: &[Entry],
    right: &[Entry],
    hint: (&str, &str),
    scope: &'static str,
) -> Option<(Cause, Edits)> {
    let (name, receiver) = hint;
    let companion = match name {
        "Borrow" => Some("BorrowMut"),
        "PartialEq" => Some("PartialOrd"),
        _ => None,
    };
    let mut added = Vec::new();
    for e in right {
        if !(name == e.name || companion == Some(e.name.as_str()))
            || !matches!(&e.kind, Kind::Impl { receiver:Some(ty) } if ty==receiver)
            || left
                .iter()
                .any(|old| old.key == e.key && old.file == e.file)
        {
            continue;
        }
        added.push(e);
        if added.len() > 16 {
            return None;
        }
    }
    let expected: Vec<_> = added
        .iter()
        .filter(|e| e.name == name)
        .filter_map(|e| e.key.split_once(name).map(|(_, tail)| tail))
        .collect();
    added.retain(|e| {
        e.name == name
            || e.key
                .split_once(&e.name)
                .is_some_and(|(_, tail)| expected.contains(&tail))
    });
    if !(2..=8).contains(&added.len()) || expected.is_empty() {
        return None;
    }
    added.sort_by_key(|e| e.range.start);
    let first = added[0];
    if !added.iter().all(|e| e.file == first.file) {
        return None;
    }
    let sites: Vec<_> = added
        .iter()
        .map(|e| Site {
            key: e.key.clone(),
            first: e.first,
            last: e.last,
            range: e.range.clone(),
            retained: None,
        })
        .collect();
    let label = format!("remove impl set for {receiver} ({} additions)", sites.len());
    let group = ImplSet { sites };
    let edited = group.remove(new.get(&first.file)?, None)?;
    Some((
        Cause {
            file: first.file.to_string_lossy().into_owned(),
            first: first.first,
            last: first.last,
            edit: label,
            candidate_range: first.range.clone(),
            baseline_range: None,
            scope,
            control: 0,
            intervention: None,
            restored: None,
            verified: false,
            rename: None,
            linked: None,
            impl_set: Some(group),
        },
        Edits::from([(first.file.clone(), edited)]),
    ))
}
