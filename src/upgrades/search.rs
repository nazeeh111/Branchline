//! An adaptive visit order with exact, three-way coverage. Visiting one subset
//! never licenses a verdict for any of its supersets or proper subsets.
use crate::{
    compiler::Status,
    guard::{Bdd, Id, Node, NO, YES},
};
use serde::Serialize;
use std::collections::BTreeMap;

#[derive(Serialize)]
pub struct Region {
    pub guard: Id,
    pub count: u64,
    pub condition: String,
}

#[derive(Serialize)]
pub struct Map {
    pub names: Vec<String>,
    pub nodes: Vec<Node>,
    pub passed: Region,
    pub failed: Region,
    pub unresolved: Region,
    pub minimal_failures: Vec<u64>,
    pub minimal_rollbacks: Vec<u64>,
    pub possible_failures: Vec<u64>,
    pub possible_rollbacks: Vec<u64>,
    pub next: Option<u64>,
}

impl Map {
    pub fn exit(&self, baseline_passed: bool) -> i32 {
        if baseline_passed && self.failed.count > 0 {
            1
        } else if !baseline_passed || self.unresolved.count > 0 {
            3
        } else {
            0
        }
    }
}

pub struct Search {
    bdd: Bdd,
    names: Vec<String>,
    full: u64,
    pending: Id,
    passed: Id,
    failed: Id,
    visits: BTreeMap<u64, Status>,
}

impl Search {
    pub fn new(names: Vec<String>) -> Self {
        Self {
            bdd: Bdd::new(&names),
            full: (1 << names.len()) - 1,
            names,
            pending: YES,
            passed: NO,
            failed: NO,
            visits: BTreeMap::new(),
        }
    }

    pub fn record(&mut self, mask: u64, outcome: Status) {
        assert!(mask <= self.full && self.visits.insert(mask, outcome).is_none());
        let point = self.bdd.point(mask);
        self.pending = self.bdd.minus(self.pending, point);
        match outcome {
            Status::Pass => self.passed = self.bdd.or(self.passed, point),
            Status::Fail => self.failed = self.bdd.or(self.failed, point),
            Status::Unknown => {}
        }
    }

    // Follow both directions of the lockfile change. Test large deletions in
    // the smallest observed failure, then try individual additions to repairs.
    // This prioritizes counterexamples even when exhaustive coverage is costly.
    pub fn next(&self) -> Option<u64> {
        if self.visits.is_empty() {
            return Some(0);
        }
        if !self.visits.contains_key(&self.full) {
            return Some(self.full);
        }
        if self.pending == NO {
            return None;
        }
        let available = |m: &u64| !self.visits.contains_key(m);
        if self.visits[&0] == Status::Pass && self.visits[&self.full] == Status::Fail {
            let failing = *self
                .visits
                .iter()
                .filter(|(_, s)| **s == Status::Fail)
                .map(|(m, _)| m)
                .min_by_key(|m| (m.count_ones(), **m))
                .unwrap();
            if failing.count_ones() > 2 {
                let bits: Vec<_> = (0..self.names.len())
                    .map(|i| 1 << i)
                    .filter(|i| failing & i != 0)
                    .collect();
                let mut width = bits.len().div_ceil(2);
                while width > 1 {
                    for part in bits.chunks(width) {
                        let remove = part.iter().fold(0, |x, y| x | y);
                        if let Some(v) = [failing ^ remove, remove].into_iter().find(available) {
                            return Some(v);
                        }
                    }
                    width = width.div_ceil(2);
                }
            }
            let cuts = (0..self.names.len())
                .map(|i| 1 << i)
                .filter(|i| failing & i != 0);
            for bit in cuts {
                if let Some(m) = [failing ^ bit, self.full ^ bit].into_iter().find(available) {
                    return Some(m);
                }
            }
        }
        // Alternate between low-cardinality causes and low-cardinality rollbacks.
        if self.visits.len() % 2 == 0 {
            self.bdd.minimum(self.pending)
        } else {
            self.bdd.closest(self.pending, self.full)
        }
    }

    // A proper subchange of m fixes its zero bits. A proper subrollback
    // of m fixes its one bits. Check the *entire* open interval, including
    // nonadjacent configurations which one-deletion tests cannot see.
    fn strict(&mut self, mask: u64, rollback: bool) -> Id {
        let mut cube = YES;
        for i in (0..self.names.len()).rev() {
            if rollback && mask & (1 << i) != 0 {
                cube = self.bdd.mk(i, NO, cube);
            } else if !rollback && mask & (1 << i) == 0 {
                cube = self.bdd.mk(i, cube, NO);
            }
        }
        let point = self.bdd.point(mask);
        self.bdd.minus(cube, point)
    }

    fn region(&self, id: Id) -> Region {
        Region {
            guard: id,
            count: self.bdd.count(id),
            condition: self.bdd.expression(id),
        }
    }

    pub fn finish(mut self) -> Map {
        let next = self.next();
        let mut minimal_failures = vec![];
        let mut minimal_rollbacks = vec![];
        let mut possible_failures = vec![];
        let mut possible_rollbacks = vec![];
        let known = self.bdd.or(self.passed, self.failed);
        let unresolved = self.bdd.not(known);
        if self.visits.get(&0) == Some(&Status::Pass) {
            let regressions = self.visits.get(&self.full) == Some(&Status::Fail);
            for (m, s) in self.visits.clone() {
                if s == Status::Fail {
                    let smaller = self.strict(m, false);
                    if self.bdd.and(smaller, self.failed) == NO {
                        if self.bdd.and(smaller, unresolved) == NO {
                            minimal_failures.push(m);
                        } else {
                            possible_failures.push(m);
                        }
                    }
                } else if regressions && s == Status::Pass {
                    let nearer = self.strict(m, true);
                    if self.bdd.and(nearer, self.passed) == NO {
                        if self.bdd.and(nearer, unresolved) == NO {
                            minimal_rollbacks.push(m);
                        } else {
                            possible_rollbacks.push(m);
                        }
                    }
                }
            }
        }
        minimal_failures.sort_by_key(|x| (x.count_ones(), *x));
        minimal_rollbacks.sort_by_key(|x| ((self.full ^ x).count_ones(), *x));
        Map {
            passed: self.region(self.passed),
            failed: self.region(self.failed),
            unresolved: self.region(unresolved),
            names: self.names,
            nodes: self.bdd.nodes,
            minimal_failures,
            minimal_rollbacks,
            possible_failures,
            possible_rollbacks,
            next,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_three_release_truth_table_including_gaps() {
        for mut encoded in 0..3u32.pow(8) {
            let mut verdicts = [Status::Unknown; 8];
            for s in &mut verdicts {
                *s = [Status::Pass, Status::Fail, Status::Unknown][(encoded % 3) as usize];
                encoded /= 3;
            }
            let mut search = Search::new(vec!["a".into(), "b".into(), "c".into()]);
            while let Some(mask) = search.next() {
                search.record(mask, verdicts[mask as usize]);
            }
            let result = search.finish();
            assert_eq!(
                result.passed.count + result.failed.count + result.unresolved.count,
                8
            );
            assert_eq!(
                result.unresolved.count,
                verdicts.iter().filter(|s| **s == Status::Unknown).count() as u64
            );
            for n in 0..8 {
                let failing = verdicts[0] == Status::Pass
                    && verdicts[n] == Status::Fail
                    && (0..8)
                        .filter(|i| *i != n && i & n == *i)
                        .all(|i| verdicts[i] == Status::Pass);
                let rollback = verdicts[0] == Status::Pass
                    && verdicts[7] == Status::Fail
                    && verdicts[n] == Status::Pass
                    && (0..8)
                        .filter(|i| *i != n && i & n == n)
                        .all(|i| verdicts[i] == Status::Fail);
                assert_eq!(result.minimal_failures.contains(&(n as u64)), failing);
                assert_eq!(result.minimal_rollbacks.contains(&(n as u64)), rollback);
            }
        }
    }

    #[test]
    fn big_family_is_lazy_and_never_uses_unexecuted_combinations() {
        let mut search = Search::new((0..45).map(|i| format!("p{i}")).collect());
        for _ in 0..20 {
            let m = search.next().unwrap();
            search.record(
                m,
                if m & 3 == 3 {
                    Status::Fail
                } else {
                    Status::Pass
                },
            );
        }
        let result = search.finish();
        assert_eq!(result.unresolved.count, (1u64 << 45) - 20);
        assert!(result.next.is_some());
        assert_eq!(result.minimal_failures, [3]);
    }
}
