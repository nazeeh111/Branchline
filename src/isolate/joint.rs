//! Intersect the actual selection regions over all requested build profiles.
//! Passing the whole release requires every profile to pass. A confirmed
//! failure in any one profile is sufficient to rule out the selection.
use super::{
    region::{count, frontier, Region},
    Profile,
};
use crate::compiler::Status;
use serde::Serialize;

#[derive(Serialize)]
pub(super) struct Joint {
    pub passed: String,
    pub failed: String,
    pub unresolved: String,
    pub minimal_rollbacks: Vec<Vec<usize>>,
    pub stopped: Option<&'static str>,
}

type Partition = Vec<(Region, Status)>;
const LIMIT: usize = 8192;

fn combine(a: Status, b: Status) -> Status {
    if a == Status::Fail || b == Status::Fail {
        Status::Fail
    } else if a == Status::Unknown || b == Status::Unknown {
        Status::Unknown
    } else {
        Status::Pass
    }
}

fn refine(
    previous: Partition,
    current: &[(&Region, Status)],
    comparisons: &mut usize,
) -> Option<Partition> {
    let mut joint = vec![];
    for (region, status) in previous {
        if status == Status::Fail {
            joint.push((region, status));
        } else {
            *comparisons = comparisons.checked_sub(current.len())?;
            for (input, verdict) in current {
                if let Some(both) = region.intersection(input) {
                    joint.push((both, combine(status, *verdict)));
                }
            }
        }
        if joint.len() > LIMIT {
            return None;
        }
    }
    Some(joint)
}

impl Joint {
    pub(super) fn for_profiles(width: usize, profiles: &[Profile]) -> Self {
        let unavailable = |why| Self {
            passed: "0".into(),
            failed: "0".into(),
            unresolved: count(std::iter::once(&Region::any(width))),
            minimal_rollbacks: vec![],
            stopped: Some(why),
        };
        let mut joint = vec![(Region::any(width), Status::Pass)];
        let mut comparisons = 2_000_000usize;
        for p in profiles {
            if p.disagreement.is_some() {
                return unavailable("a profile was quarantined");
            }
            let current: Vec<_> = p
                .cells
                .iter()
                .map(|c| (&c.guard, c.status))
                .chain(p.pending.iter().map(|r| (r, Status::Unknown)))
                .collect();
            let Some(next) = refine(joint, &current, &mut comparisons) else {
                return unavailable("combined partition limit reached");
            };
            joint = next;
        }
        let amount = |s| {
            count(
                joint
                    .iter()
                    .filter(|(_, status)| *status == s)
                    .map(|(r, _)| r),
            )
        };
        let minimal_rollbacks = if profiles.iter().all(|p| p.baseline == Status::Pass)
            && profiles.iter().any(|p| p.candidate == Status::Fail)
        {
            frontier(joint.iter().map(|(r, s)| (r, *s)), true)
        } else {
            vec![]
        };
        Self {
            passed: amount(Status::Pass),
            failed: amount(Status::Fail),
            unresolved: amount(Status::Unknown),
            minimal_rollbacks,
            stopped: None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn complementary_profiles_and_an_unknown_gap() {
        use Status::*;
        let split = |i| {
            let mut lo = Region::any(3);
            lo.fix(i, false);
            let mut hi = Region::any(3);
            hi.fix(i, true);
            (lo, hi)
        };
        let (x, y) = split(0);
        let (u, v) = split(1);
        let first = vec![(x, Pass), (y, Fail)];
        let joint = refine(first, &[(&u, Pass), (&v, Fail)], &mut 100).unwrap();
        let rollbacks = |v: &Partition| frontier(v.iter().map(|(r, s)| (r, *s)), true);
        assert_eq!(rollbacks(&joint), vec![vec![0, 1]]);
        let (a, b) = split(2);
        let with_gap = refine(joint, &[(&a, Pass), (&b, Unknown)], &mut 100).unwrap();
        assert!(rollbacks(&with_gap).is_empty());
        assert_eq!(
            count(with_gap.iter().filter(|(_, s)| *s == Fail).map(|(r, _)| r)),
            "6"
        );
    }
}
