//! Order experiments, never infer outcomes. A matching Rust name may
//! select the next intervention but cannot certify a single build.
use super::{region::Region, Cell, Trees};
use crate::compiler::Status;
use std::collections::BTreeSet;

fn words(text: &str) -> impl Iterator<Item = &str> {
    text.split(|c: char| !c.is_alphanumeric() && c != '_')
        .filter(|s| s.len() <= 256 && s.chars().next().is_some_and(char::is_alphabetic))
}

fn normalized(s: &str) -> String {
    s.replace('_', "").to_lowercase()
}

fn names(caller: &str) -> BTreeSet<String> {
    words(caller)
        .filter(|w| {
            !matches!(
                *w,
                "let"
                    | "mut"
                    | "ref"
                    | "use"
                    | "api"
                    | "as"
                    | "const"
                    | "self"
                    | "true"
                    | "false"
                    | "dyn"
                    | "move"
                    | "pub"
                    | "fn"
                    | "impl"
                    | "for"
                    | "in"
                    | "type"
                    | "struct"
                    | "where"
            )
        })
        .filter(|w| w.len() > 2 || w.chars().next().is_some_and(char::is_uppercase))
        .take(512)
        .map(normalized)
        .collect()
}

fn score(text: &str, terms: &BTreeSet<String>) -> usize {
    let mut found = BTreeSet::new();
    let mut declaration = false;
    for token in words(text) {
        if matches!(
            token,
            "impl" | "trait" | "type" | "struct" | "enum" | "fn" | "use" | "pub" | "derive"
        ) {
            declaration = true;
        }
        let name = normalized(token);
        if let Some(t) = terms.get(&name) {
            found.insert(t);
        }
    }
    if found.is_empty() {
        0
    } else {
        found.len() * 4 + usize::from(declaration)
    }
}

pub(super) fn priorities(trees: &Trees, caller: &str) -> Vec<usize> {
    let terms = names(caller);
    let mut scores = vec![];
    for (i, e) in trees.edits.iter().enumerate() {
        let header = e.declaration.as_deref().map_or(0, |s| score(s, &terms));
        let changed = trees
            .fragments(i)
            .into_iter()
            .filter_map(|s| std::str::from_utf8(s).ok())
            .map(|s| score(s, &terms))
            .max()
            .unwrap_or(0);
        let path = score(&e.path, &terms);
        if header + changed + path > 0 {
            // Pure insertions can directly change method resolution, trait
            // selection and inference. Prefer a matching added declaration
            // before a broad rewrite of its surrounding code.
            let added = e.before_bytes.is_none() || e.hunk.is_some_and(|h| h.before.count == 0);
            scores.push((std::cmp::Reverse((header, added, changed, path)), i));
        }
    }
    scores.sort_unstable();
    scores.into_iter().map(|(_, i)| i).collect()
}

fn covers(cells: &[Cell], n: usize, choice: &[usize]) -> bool {
    let point = Region::point(n, choice);
    cells.iter().any(|c| c.guard.intersects(&point))
}

// Given comparable passing and failing representatives, any valid midpoint
// leaves a smaller such interval. No monotonicity is needed. A broken
// intermediate library cannot decide which half to discard.
fn bisect(cells: &[Cell], n: usize) -> Option<Vec<usize>> {
    let mut best = None;
    let mut distance = usize::MAX;
    for f in cells.iter().filter(|c| c.status == Status::Fail) {
        for p in cells.iter().filter(|c| c.status == Status::Pass) {
            let size = f.selected.len().saturating_sub(p.selected.len());
            if size == 0
                || size >= distance
                || !p
                    .selected
                    .iter()
                    .all(|i| f.selected.binary_search(i).is_ok())
            {
                continue;
            }
            if size == 1 {
                // Try the pivot on the complete candidate if it has only
                // been tested with some of the other changes absent.
                let pivot = f
                    .selected
                    .iter()
                    .find(|k| p.selected.binary_search(k).is_err())?;
                let rollback: Vec<_> = (0..n).filter(|i| i != pivot).collect();
                return (!covers(cells, n, &rollback)).then_some(rollback);
            }
            best = Some((&p.selected, &f.selected));
            distance = size;
        }
    }
    let (pass, fail) = best?;
    let diff: Vec<_> = fail
        .iter()
        .filter(|k| pass.binary_search(k).is_err())
        .copied()
        .collect();
    // Try both halves, then quarter positions when the middle is blocked.
    for width in [
        distance / 2,
        distance.div_ceil(2),
        distance / 4,
        distance - distance / 4,
    ] {
        if width == 0 || width == distance {
            continue;
        }
        for group in [&diff[..width], &diff[distance - width..]] {
            let mut selected = pass.clone();
            selected.extend_from_slice(group);
            selected.sort_unstable();
            if !covers(cells, n, &selected) {
                return Some(selected);
            }
        }
    }
    None
}

pub(super) fn next(cells: &[Cell], n: usize, priority: &[usize]) -> Option<Vec<usize>> {
    if !(2..=48).contains(&cells.len()) {
        return None;
    }
    let singleton = |i: &usize, rollback| {
        let point = if rollback {
            (0..n).filter(|j| j != i).collect()
        } else {
            vec![*i]
        };
        (!covers(cells, n, &point)).then_some(point)
    };
    priority
        .iter()
        .take(4)
        .find_map(|i| singleton(i, true))
        .or_else(|| bisect(cells, n))
        .or_else(|| {
            priority
                .iter()
                .take(16)
                .find_map(|i| singleton(i, true).or_else(|| singleton(i, false)))
        })
}

#[cfg(test)]
mod tests {
    use super::*;
    use Status::*;
    fn point(n: usize, v: Vec<usize>, status: Status) -> Cell {
        Cell {
            guard: Region::point(n, &v),
            selected: v,
            status,
            run: 0,
            inputs: None,
            observer: None,
        }
    }

    #[test]
    fn method_name_and_trait_name_can_guide_the_same_check() {
        let hints = names("let x: api::MyType = a.as_ref();");
        assert!(
            score("impl AsRef<Path> for MyType", &hints) > score("impl Debug for MyType", &hints)
        );
        assert_eq!(score("pub fn unrelated() {}", &hints), 0);
    }

    #[test]
    fn unknown_midpoint_never_eliminates_a_side() {
        let mut cells = vec![point(8, vec![], Pass), point(8, (0..8).collect(), Fail)];
        assert_eq!(next(&cells, 8, &[6]), Some(vec![0, 1, 2, 3, 4, 5, 7]));
        assert_eq!(next(&cells, 8, &[]), Some(vec![0, 1, 2, 3]));
        cells.push(point(8, vec![0, 1, 2, 3], Unknown));
        assert_eq!(next(&cells, 8, &[]), Some(vec![4, 5, 6, 7]));
        cells.push(point(8, vec![4, 5, 6, 7], Pass));
        assert_eq!(next(&cells, 8, &[]), Some(vec![0, 1, 4, 5, 6, 7]));
    }

    #[test]
    fn unhinted_nonmonotone_search_finds_an_edge_in_logarithmic_steps() {
        for n in [8usize, 31, 145, 512] {
            for pivot in [0, 1, 3, n / 2, n - 2, n - 1] {
                let mut cells = vec![point(n, vec![], Pass), point(n, (0..n).collect(), Fail)];
                for _ in 0..n.ilog2() + 2 {
                    let Some(s) = next(&cells, n, &[]) else { break };
                    let bad = s.contains(&pivot) ^ (s.len() == 2);
                    cells.push(point(n, s, if bad { Fail } else { Pass }));
                }
                assert!(cells.iter().any(|a| a.status == Pass
                    && cells.iter().any(|b| b.status == Fail
                        && b.selected.len() == a.selected.len() + 1
                        && a.selected.iter().all(|i| b.selected.contains(i)))));
            }
        }
    }
}
