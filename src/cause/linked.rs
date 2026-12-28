//! If one missing Clone blocks compilation of a containing type, try the
//! related derives in the same file. Test the related edits without the
//! primary change as a separate negative control before testing the group.
use super::{Cause, Edits, Entry, Kind};
use crate::compiler::{Runner, Status};
use serde::Serialize;
use std::{
    collections::{BTreeMap, BTreeSet},
    ops::Range,
};
use syn::visit::{self, Visit};

#[derive(Debug, Serialize)]
pub struct Site {
    owner: String,
    first: usize,
    last: usize,
    range: Range<usize>,
}

#[derive(Debug, Serialize)]
pub struct Linked {
    blocked: usize,
    pub control: usize,
    sites: Vec<Site>,
}

#[derive(Default)]
struct Dependencies(BTreeMap<String, BTreeSet<String>>);

#[derive(Default)]
struct Names(BTreeSet<String>);

impl<'ast> Visit<'ast> for Names {
    fn visit_type_path(&mut self, path: &'ast syn::TypePath) {
        if let Some(part) = path.path.segments.last() {
            self.0.insert(part.ident.to_string());
        }
        visit::visit_type_path(self, path);
    }
}

impl<'ast> Visit<'ast> for Dependencies {
    fn visit_item_struct(&mut self, item: &'ast syn::ItemStruct) {
        let mut names = Names::default();
        names.visit_fields(&item.fields);
        self.0.insert(item.ident.to_string(), names.0);
    }
    fn visit_item_enum(&mut self, item: &'ast syn::ItemEnum) {
        let mut names = Names::default();
        for variant in &item.variants {
            names.visit_fields(&variant.fields);
        }
        self.0.insert(item.ident.to_string(), names.0);
    }
}

fn cut(text: &str, sites: &[Site], primary: Option<Range<usize>>) -> Option<String> {
    let mut out = text.to_owned();
    let mut ranges: Vec<_> = sites
        .iter()
        .map(|s| s.range.clone())
        .chain(primary)
        .collect();
    ranges.sort_by_key(|r| r.start);
    let mut limit = text.len();
    for range in ranges.into_iter().rev() {
        if range.is_empty() || range.end > limit || text.get(range.clone()).is_none() {
            return None;
        }
        limit = range.start;
        out.replace_range(range, "");
    }
    syn::parse_file(&out).ok()?;
    Some(out)
}

pub(super) struct Experiment {
    pub proposal: Cause,
    pub changes: Edits,
    pub secondary: String,
}

pub(super) fn propose(
    runner: &Runner,
    tree: &Edits,
    entries: &[Entry],
    item: &Entry,
    failed: &Cause,
) -> Option<Experiment> {
    let blocked = failed.intervention?;
    let stop = &runner.runs[blocked];
    if !matches!(item.kind, Kind::Derived)
        || !item.key.starts_with("derived Clone for ")
        || stop.status != Status::Unknown
        || !stop.detail.as_deref()?.contains("Clone")
    {
        return None;
    }
    let text = &tree[&item.file];
    let mut graph = Dependencies::default();
    graph.visit_file(&syn::parse_file(text).ok()?);
    let mut available = BTreeMap::new();
    for candidate in entries.iter().filter(|e| {
        e.file == item.file
            && matches!(e.kind, Kind::Derived)
            && e.key.starts_with("derived Clone for ")
    }) {
        if available.insert(&candidate.name, candidate).is_some() {
            return None;
        }
    }
    let mut needed = BTreeSet::from([item.name.clone()]);
    let mut sites = Vec::new();
    loop {
        let before = sites.len();
        for entry in available.values() {
            if needed.contains(&entry.name)
                || graph
                    .0
                    .get(&entry.name)
                    .is_none_or(|set| set.is_disjoint(&needed))
            {
                continue;
            }
            needed.insert(entry.name.clone());
            sites.push(Site {
                owner: entry.name.clone(),
                first: entry.first,
                last: entry.last,
                range: entry.range.clone(),
            });
            if sites.len() > 16 {
                return None;
            }
        }
        if sites.len() == before {
            break;
        }
    }
    if sites.is_empty() {
        return None;
    }
    sites.sort_by_key(|s| s.range.start);
    let names = sites
        .iter()
        .map(|s| s.owner.as_str())
        .collect::<Vec<_>>()
        .join(", ");
    let secondary = cut(text, &sites, None)?;
    let combined = cut(text, &sites, Some(item.range.clone()))?;
    let proposal = Cause {
        edit: format!("{} together with {names}", failed.edit),
        file: failed.file.clone(),
        first: item.first,
        last: item.last,
        candidate_range: item.range.clone(),
        baseline_range: None,
        scope: failed.scope,
        control: 0,
        intervention: None,
        restored: None,
        verified: false,
        rename: None,
        impl_set: None,
        linked: Some(Linked {
            blocked,
            control: 0,
            sites,
        }),
    };
    Some(Experiment {
        proposal,
        secondary,
        changes: Edits::from([(item.file.clone(), combined)]),
    })
}
