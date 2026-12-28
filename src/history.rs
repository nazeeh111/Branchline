//! Adjacent changes in explicitly ordered revisions. First-failure bounds
//! are relative to assignments that were known to pass the original baseline.
use crate::{
    evidence::Region,
    frontier::{sequences, State},
    guard::{Bdd, Id, NO},
    model::Plan,
    report, Result,
};
use serde::Serialize;
use serde_json::json;
use std::path::Path;

#[derive(Serialize)]
struct Step {
    from: String,
    to: String,
    regressed: Region,
    repaired: Region,
    unresolved: Region,
    first_definite: Region,
    first_possible: Region,
}

#[derive(Serialize)]
struct Timeline {
    client: String,
    target: String,
    support: Region,
    baseline_passed: Region,
    baseline_failed: Region,
    baseline_unresolved: Region,
    steps: Vec<Step>,
}

struct History {
    last: State,
    // Prefix intersections. Unknown removes a configuration from all_pass
    // but leaves it in no_failure until the first known failing observation.
    all_pass: Id,
    no_failure: Id,
    support: Id,
}

impl History {
    fn new(base: State, support: Id) -> Self {
        Self {
            last: base,
            all_pass: base.pass,
            no_failure: base.pass,
            support,
        }
    }

    fn push(&mut self, bdd: &mut Bdd, current: State, from: String, to: String) -> Step {
        let regressed = bdd.and(self.last.pass, current.fail);
        let repaired = bdd.and(self.last.fail, current.pass);
        let a = bdd.or(self.last.pass, self.last.fail);
        let b = bdd.or(current.pass, current.fail);
        let resolved = bdd.and(a, b);
        let unresolved = bdd.minus(self.support, resolved);
        let definite = bdd.and(self.all_pass, current.fail);
        let possible = bdd.minus(self.no_failure, current.pass);
        self.all_pass = bdd.and(self.all_pass, current.pass);
        self.no_failure = bdd.minus(self.no_failure, current.fail);
        self.last = current;
        Step {
            from,
            to,
            regressed: Region::new(bdd, regressed),
            repaired: Region::new(bdd, repaired),
            unresolved: Region::new(bdd, unresolved),
            first_definite: Region::new(bdd, definite),
            first_possible: Region::new(bdd, possible),
        }
    }
}

pub fn run(path: &Path, machine: bool) -> Result<()> {
    let (v, features, mut bdd) = report::load(path)?;
    let plan: Plan = serde_json::from_value(v["family"]["plan"].clone())?;
    let (sequences, supported) = sequences(&v, &plan, &mut bdd)?;
    let order: Vec<_> = plan.revisions.into_iter().map(|r| r.id).collect();
    let mut rows = Vec::new();
    for seq in sequences {
        let baseline = seq.states[0];
        let mut history = History::new(baseline, seq.support);
        let known = bdd.or(baseline.pass, baseline.fail);
        let unknown = bdd.minus(seq.support, known);
        let steps = seq.states[1..]
            .iter()
            .zip(order.windows(2))
            .map(|(&state, pair)| history.push(&mut bdd, state, pair[0].clone(), pair[1].clone()))
            .collect();
        rows.push(Timeline {
            client: seq.client,
            target: seq.target,
            support: Region::new(&bdd, seq.support),
            baseline_passed: Region::new(&bdd, baseline.pass),
            baseline_failed: Region::new(&bdd, baseline.fail),
            baseline_unresolved: Region::new(&bdd, unknown),
            steps,
        });
    }
    let mismatches = v["study"]["disagreements"]
        .as_u64()
        .ok_or("missing audit count")?;
    let skipped = v["study"]["skipped_audits"]
        .as_u64()
        .ok_or("missing audit coverage")?;
    if machine {
        let output = json!({"schema":"branchline-history/1","order":order,"supported_per_revision":supported,
            "features":features,"decision_nodes":bdd.nodes,"timelines":rows,
            "audit_disagreements":mismatches,"skipped_audits":skipped});
        println!("{}", serde_json::to_string_pretty(&output)?);
        return Ok(());
    }
    println!("Plan order · {}", order.join(" → "));
    if mismatches != 0 || skipped != 0 {
        println!("Audit incomplete · {mismatches} disagreements, {skipped} skipped checks");
    }
    for row in rows {
        println!(
            "{} [{}] · {} supported · baseline {} passing, {} failing, {} unresolved",
            row.client,
            row.target,
            row.support.count,
            row.baseline_passed.count,
            row.baseline_failed.count,
            row.baseline_unresolved.count
        );
        let mut changed = false;
        for step in row.steps {
            let show = |name: &str, r: &Region| {
                println!(
                    "  {} → {} · {} {} · {}",
                    step.from, step.to, r.count, name, r.when
                );
            };
            if step.regressed.root != NO {
                let name = if step.regressed.root == step.first_definite.root {
                    if step.regressed.count == 1 {
                        "first failure"
                    } else {
                        "first failures"
                    }
                } else if step.regressed.count == 1 {
                    "new failure"
                } else {
                    "new failures"
                };
                show(name, &step.regressed);
                changed = true;
            }
            if step.repaired.root != NO {
                show("recovered", &step.repaired);
                changed = true;
            }
            if step.unresolved.root != NO {
                show("unresolved", &step.unresolved);
                changed = true;
            }
            if step.first_definite.root != NO && step.first_definite.root != step.regressed.root {
                show(
                    if step.first_definite.count == 1 {
                        "first failure"
                    } else {
                        "first failures"
                    },
                    &step.first_definite,
                );
            }
            if step.first_possible.root != step.first_definite.root {
                show(
                    if step.first_possible.count == 1 {
                        "possible first failure including gaps"
                    } else {
                        "possible first failures including gaps"
                    },
                    &step.first_possible,
                );
            }
        }
        if !changed {
            println!("  No adjacent changes");
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::guard::YES;

    #[test]
    fn every_three_valued_history_matches_all_concrete_completions() {
        // Fix the initially successful baseline. Enumerate every five-step
        // ternary report and every way of resolving its unknowns.
        let mut bdd = Bdd::new(&[]);
        for mut code in 0..3_u32.pow(5) {
            let mut choices = vec![0];
            for _ in 0..5 {
                choices.push(code % 3);
                code /= 3;
            }
            let outcomes: Vec<_> = (0..64)
                .filter(|bits| {
                    choices
                        .iter()
                        .enumerate()
                        .all(|(i, &c)| c == 2 || c == (bits >> i) & 1)
                })
                .collect();
            let mut tracker = History::new(
                State {
                    pass: YES,
                    fail: NO,
                },
                YES,
            );
            for (i, &choice) in choices.iter().enumerate().skip(1) {
                let state = State {
                    pass: usize::from(choice == 0),
                    fail: usize::from(choice == 1),
                };
                let step = tracker.push(&mut bdd, state, String::new(), String::new());
                let first = |bits: &u32| bits.trailing_zeros() as usize == i;
                let pair = |bits: &u32| (bits >> (i - 1)) & 3;
                assert_eq!(step.first_possible.root == YES, outcomes.iter().any(first));
                assert_eq!(step.first_definite.root == YES, outcomes.iter().all(first));
                assert_eq!(
                    step.regressed.root == YES,
                    outcomes.iter().all(|v| pair(v) == 2)
                );
                assert_eq!(
                    step.repaired.root == YES,
                    outcomes.iter().all(|v| pair(v) == 1)
                );
                assert_eq!(
                    step.unresolved.root == YES,
                    choice == 2 || choices[i - 1] == 2
                );
            }
        }
    }

    #[test]
    fn first_failure_excludes_a_rebreak_and_preexisting_failures() {
        let mut bdd = Bdd::new(&["old_failure".into()]);
        let broken = bdd.var(0);
        let passing = bdd.not(broken);
        let mut h = History::new(
            State {
                pass: passing,
                fail: broken,
            },
            YES,
        );
        let good = State {
            pass: YES,
            fail: NO,
        };
        let bad = State {
            pass: NO,
            fail: YES,
        };
        let mut step = |status| h.push(&mut bdd, status, String::new(), String::new());
        assert_eq!(step(good).repaired.count, 1);
        let first = step(bad);
        assert_eq!(first.regressed.count, 2);
        assert_eq!(first.first_definite.root, passing);
        assert_eq!(step(good).repaired.count, 2);
        let again = step(bad);
        assert_eq!(again.regressed.count, 2);
        assert_eq!(again.first_possible.root, NO);
    }
}
