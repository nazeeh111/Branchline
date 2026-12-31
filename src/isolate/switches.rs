//! Contrast two otherwise identical selections. A broken library or an
//! untested neighbor is never evidence for a causal transition.
use super::{
    region::{count, Region},
    Cell,
};
use crate::compiler::Status;
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Serialize)]
pub(super) struct Switch {
    pub edit: usize,
    pub breaks: bool,
    pub contexts: String,
    pub when: Vec<Region>,
    pub passing: Vec<usize>,
    pub failing: Vec<usize>,
    pub pass_check: Option<usize>,
    pub fail_check: Option<usize>,
}

// Merge only actual siblings. The resulting union is exact and disjoint.
// The displayed expressions are not claimed to use the fewest terms.
fn compress(mut group: Vec<Region>, n: usize) -> Vec<Region> {
    if group.len() < 2 || n > 64 {
        return group;
    }
    let mut available: BTreeSet<_> = group.drain(..).collect();
    for i in (0..n).rev() {
        let mut next = BTreeSet::new();
        while let Some(mut term) = available.pop_first() {
            if term.0[i] == b'0' {
                let mut sibling = term.clone();
                sibling.fix(i, true);
                if available.remove(&sibling) {
                    term.0[i] = b'*';
                }
            }
            next.insert(term);
        }
        available = next;
    }
    available.into_iter().collect()
}

// Find exactly one pair of contradictory literals and intersect all the
// others. Two disjoint cubes can then differ on this choice alone.
fn contrast(pass: &Region, fail: &Region) -> Option<(usize, bool, Region)> {
    let mut pivot = None;
    for (i, (&a, &b)) in pass.0.iter().zip(&fail.0).enumerate() {
        if a != b && a != b'*' && b != b'*' && pivot.replace(i).is_some() {
            return None;
        }
    }
    let edit = pivot?;
    let mut when = pass.clone();
    for (a, &b) in when.0.iter_mut().zip(&fail.0) {
        if *a == b'*' {
            *a = b;
        }
    }
    when.0[edit] = b'*';
    Some((edit, fail.0[edit] == b'1', when))
}

pub(super) fn derive(
    cells: &[Cell],
    n: usize,
    controls: &BTreeMap<Vec<usize>, usize>,
) -> Option<Vec<Switch>> {
    let group = |status| {
        compress(
            cells
                .iter()
                .filter(|c| c.status == status)
                .map(|c| c.guard.clone())
                .collect(),
            n,
        )
    };
    let passing = group(Status::Pass);
    let failing = group(Status::Fail);
    if passing
        .len()
        .saturating_mul(failing.len())
        .saturating_mul(n)
        > 32_000_000
    {
        return None;
    }
    let mut groups = BTreeMap::<(usize, bool), Vec<Region>>::new();
    let mut terms = 0;
    for p in &passing {
        for f in &failing {
            if let Some((i, breaks, when)) = contrast(p, f) {
                terms += 1;
                if terms > 32768 {
                    return None;
                }
                groups.entry((i, breaks)).or_default().push(when);
            }
        }
    }
    let mut switches = vec![];
    for ((edit, breaks), group) in groups {
        let when = compress(group, n);
        let mut off = when
            .iter()
            .map(|r| r.corner(false))
            .min_by(|a, b| a.len().cmp(&b.len()).then_with(|| a.cmp(b)))?;
        let mut on = off.clone();
        on.insert(on.partition_point(|&j| j < edit), edit);
        // Prefer a pair with two ordinary controls over a representative
        // that exists only by projection. In particular retain a directly
        // tested rollback even if the other files can vary.
        if !(controls.contains_key(&off) && controls.contains_key(&on))
            && when.iter().any(|g| !g.0.contains(&b'0'))
        {
            let full: Vec<_> = (0..n).collect();
            let without: Vec<_> = (0..n).filter(|&i| i != edit).collect();
            if controls.contains_key(&full) && controls.contains_key(&without) {
                off = without;
                on = full;
            }
        }
        let (passing, failing) = if breaks { (off, on) } else { (on, off) };
        let contexts = count(
            when.iter()
                .cloned()
                .map(|mut r| {
                    r.fix(edit, false);
                    r
                })
                .collect::<Vec<_>>()
                .iter(),
        );
        switches.push(Switch {
            edit,
            breaks,
            contexts,
            when,
            pass_check: controls.get(&passing).copied(),
            fail_check: controls.get(&failing).copied(),
            passing,
            failing,
        });
    }
    Some(switches)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn region(s: &str) -> Region {
        Region(s.as_bytes().to_vec())
    }
    #[test]
    fn prerequisites_survive_sibling_compression() {
        let pass = region("***0**");
        let fail = region("1**1**");
        let (i, breaks, when) = contrast(&pass, &fail).unwrap();
        assert_eq!((i, breaks, when), (3, true, region("1*****")));
        assert!(contrast(&region("10"), &region("01")).is_none());
        assert!(contrast(&region("0*"), &region("*0")).is_none());
        assert_eq!(
            compress(vec![region("10*"), region("11*")], 3),
            vec![region("1**")]
        );
    }

    #[test]
    fn every_three_choice_truth_table() {
        use Status::*;
        for mut table in 0..3u32.pow(8) {
            let mut cells = vec![];
            for mask in 0..8 {
                let selected: Vec<_> = (0..3).filter(|i| mask & (1 << i) != 0).collect();
                cells.push(Cell {
                    guard: Region::point(3, &selected),
                    selected,
                    status: [Pass, Fail, Unknown][(table % 3) as usize],
                    run: mask,
                    inputs: None,
                    observer: None,
                });
                table /= 3;
            }
            let edges = derive(&cells, 3, &BTreeMap::new()).unwrap();
            for j in 0..3 {
                for mask in (0..8).filter(|m| m & (1 << j) == 0) {
                    let a = &cells[mask];
                    let b = &cells[mask | (1 << j)];
                    let signs: Vec<_> = edges
                        .iter()
                        .filter(|e| e.edit == j && e.when.iter().any(|r| r.intersects(&a.guard)))
                        .map(|e| e.breaks)
                        .collect();
                    match (a.status, b.status) {
                        (Pass, Fail) => assert_eq!(signs, [true]),
                        (Fail, Pass) => assert_eq!(signs, [false]),
                        _ => assert!(signs.is_empty()),
                    }
                }
            }
        }
    }
}
