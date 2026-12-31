//! Disjoint Boolean regions over file choices. A region selects the older
//! bytes (0), the proposed bytes (1), or either (*) independently per path.
//! Never assume that failures are upward closed.
use crate::compiler::Status;
use serde::{Serialize, Serializer};
use std::collections::BTreeSet;

#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub(super) struct Region(pub(super) Vec<u8>);

impl Serialize for Region {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(std::str::from_utf8(&self.0).expect("ASCII edit choices"))
    }
}

impl Region {
    pub(super) fn any(width: usize) -> Self {
        Self(vec![b'*'; width])
    }

    pub(super) fn point(width: usize, selected: &[usize]) -> Self {
        let mut v = vec![b'0'; width];
        for &i in selected {
            v[i] = b'1';
        }
        Self(v)
    }

    pub(super) fn fix(&mut self, i: usize, new: bool) {
        self.0[i] = if new { b'1' } else { b'0' };
    }

    pub(super) fn intersection(&self, other: &Self) -> Option<Self> {
        if !self.intersects(other) {
            return None;
        }
        Some(Self(
            self.0
                .iter()
                .zip(&other.0)
                .map(|(&a, &b)| if a == b'*' { b } else { a })
                .collect(),
        ))
    }

    pub(super) fn intersects(&self, other: &Self) -> bool {
        self.0
            .iter()
            .zip(&other.0)
            .all(|(&a, &b)| a == b || a == b'*' || b == b'*')
    }

    /// A \ B. Assign each excluded choice to its first disagreement
    /// with B. The resulting pieces cannot intersect one another.
    fn subtract(&self, other: &Self, out: &mut Vec<Self>) {
        if !self.intersects(other) {
            out.push(self.clone());
            return;
        }
        let mut partial = self.clone();
        for (i, &b) in other.0.iter().enumerate() {
            if partial.0[i] == b'*' && b != b'*' {
                partial.0[i] = if b == b'1' { b'0' } else { b'1' };
                out.push(partial.clone());
                partial.0[i] = b;
            }
        }
    }

    pub(super) fn remove(&self, pending: &[Self], limit: usize) -> Option<Vec<Self>> {
        let mut rest = Vec::new();
        for r in pending {
            r.subtract(self, &mut rest);
            if rest.len() > limit {
                return None;
            }
        }
        Some(rest)
    }

    fn free(&self) -> usize {
        self.0.iter().filter(|c| **c == b'*').count()
    }

    // For a rollback, "selected" denotes reverting the corresponding file.
    pub(super) fn corner(&self, rollback: bool) -> Vec<usize> {
        let chosen = if rollback { b'0' } else { b'1' };
        self.0
            .iter()
            .enumerate()
            .filter_map(|(i, &c)| (c == chosen).then_some(i))
            .collect()
    }
}

// Count sums of powers of two without saturating native integers, floating
// point, or number coercion when a report is opened in JavaScript.
pub(super) fn count<'a>(regions: impl Iterator<Item = &'a Region>) -> String {
    let mut by_power = vec![0u64];
    for r in regions {
        let k = r.free();
        if k >= by_power.len() {
            by_power.resize(k + 1, 0);
        }
        by_power[k] += 1;
    }
    let mut digits = vec![0u64];
    for mut carry in by_power.into_iter().rev() {
        for digit in &mut digits {
            let next = 2 * *digit + carry;
            *digit = next % 10;
            carry = next / 10;
        }
        while carry != 0 {
            digits.push(carry % 10);
            carry /= 10;
        }
    }
    digits
        .into_iter()
        .rev()
        .map(|x| char::from(b'0' + x as u8))
        .collect()
}

pub(super) fn complement(width: usize, v: &[usize]) -> Vec<usize> {
    (0..width).filter(|i| v.binary_search(i).is_err()).collect()
}

/// A failing region has a unique least set of edits. A passing region
/// has a unique least set of reversions. A candidate is certified exactly
/// when no other failure (or unknown) can be reached by a proper subset.
/// This also detects non-adjacent smaller explanations despite masking.
pub(super) fn frontier<'a>(
    regions: impl Iterator<Item = (&'a Region, Status)>,
    rollback: bool,
) -> Vec<Vec<usize>> {
    let (desired, opposite) = if rollback {
        (Status::Pass, Status::Fail)
    } else {
        (Status::Fail, Status::Pass)
    };
    let choices: Vec<_> = regions
        .filter(|(_, s)| *s != opposite)
        .map(|(r, s)| (r.corner(rollback), s))
        .collect();
    let mut answer = BTreeSet::new();
    for (v, status) in &choices {
        if *status != desired || v.is_empty() {
            continue;
        }
        if !choices
            .iter()
            .any(|(w, _)| w.len() < v.len() && w.iter().all(|i| v.binary_search(i).is_ok()))
        {
            answer.insert(v.clone());
        }
    }
    let mut out: Vec<_> = answer.into_iter().collect();
    out.sort_by_key(|v| v.len());
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_large_counts() {
        assert_eq!(
            count([Region::any(145)].iter()),
            "44601490397061246283071436545296723011960832"
        );
        assert_eq!(count([Region::any(4), Region::any(8)].iter()), "272");
        assert_eq!(count([].iter()), "0");
    }

    fn selections(n: usize) -> Vec<Vec<usize>> {
        (0..1 << n)
            .map(|mask| (0..n).filter(|i| mask & (1 << i) != 0).collect())
            .collect()
    }

    #[test]
    fn every_pair_of_four_file_regions() {
        let points: Vec<_> = selections(4).iter().map(|s| Region::point(4, s)).collect();
        let regions: Vec<_> = (0..81)
            .map(|mut i| {
                Region(
                    (0..4)
                        .map(|_| {
                            let c = b"01*"[i % 3];
                            i /= 3;
                            c
                        })
                        .collect(),
                )
            })
            .collect();
        for a in &regions {
            for b in &regions {
                let mut parts = vec![];
                a.subtract(b, &mut parts);
                for p in &points {
                    assert_eq!(
                        parts.iter().filter(|r| r.intersects(p)).count(),
                        usize::from(a.intersects(p) && !b.intersects(p))
                    );
                }
            }
        }
    }

    #[test]
    fn every_three_file_assignment_including_gaps() {
        let states = [Status::Pass, Status::Fail, Status::Unknown];
        let edits = selections(3);
        let points: Vec<_> = edits.iter().map(|v| Region::point(3, v)).collect();
        for mut n in 0..3usize.pow(8) {
            let values: Vec<_> = (0..8)
                .map(|_| {
                    let status = states[n % 3];
                    n /= 3;
                    status
                })
                .collect();
            for rollback in [false, true] {
                let got = frontier(points.iter().zip(values.iter().copied()), rollback);
                let at = |i: usize| values[if rollback { 7 - i } else { i }];
                let (good, bad) = if rollback {
                    (Status::Pass, Status::Fail)
                } else {
                    (Status::Fail, Status::Pass)
                };
                for (i, item) in edits.iter().enumerate().skip(1) {
                    let want =
                        at(i) == good && (0..i).filter(|j| j & i == *j).all(|j| at(j) == bad);
                    assert_eq!(got.contains(item), want);
                }
            }
        }
    }

    #[test]
    fn unfixed_choices_are_real_subsets() {
        let cells = [
            (Region(b"*0*".to_vec()), Status::Pass),
            (Region(b"01*".to_vec()), Status::Unknown),
            (Region(b"11*".to_vec()), Status::Fail),
        ];
        let pairs = || cells.iter().map(|(r, s)| (r, *s));
        assert!(frontier(pairs(), false).is_empty());
        assert_eq!(frontier(pairs(), true), vec![vec![1]]);
    }
}
