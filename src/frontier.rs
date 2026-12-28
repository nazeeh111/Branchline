//! Compare arbitrary proposed revisions using the certified partitions.
//! One candidate can have a smaller regression set even when neither is clean.
//! An unknown outcome on either side must never give it an advantage.
use crate::{
    guard::{Bdd, Id, NO},
    model::Plan,
    report, Result,
};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;
use std::path::Path;

#[derive(Deserialize)]
struct Region {
    root: Id,
    count: u64,
}

#[derive(Deserialize)]
struct Input {
    candidate: String,
    client: String,
    target: String,
    support: Region,
    retained: Region,
    regressed: Region,
    unresolved: Region,
    repaired: Region,
    still_failing: Region,
}

#[derive(Clone, Copy)]
struct Bounds {
    retained: Id,
    certain: Id,
    possible: Id,
}

impl Input {
    fn bounds(&self, bdd: &mut Bdd, limit: usize) -> Result<Bounds> {
        if self.support.root >= limit
            || self.support.root == NO
            || bdd.count(self.support.root) != self.support.count
        {
            return Err("invalid candidate support".into());
        }
        let mut covered = NO;
        for region in [
            &self.retained,
            &self.regressed,
            &self.unresolved,
            &self.repaired,
            &self.still_failing,
        ] {
            if region.root >= limit
                || bdd.count(region.root) != region.count
                || bdd.and(covered, region.root) != NO
            {
                return Err("invalid or overlapping outcome regions".into());
            }
            covered = bdd.or(covered, region.root);
        }
        if covered != self.support.root {
            return Err("outcomes fail to cover support".into());
        }
        Ok(Bounds {
            retained: self.retained.root,
            certain: self.regressed.root,
            possible: bdd.or(self.regressed.root, self.unresolved.root),
        })
    }
}

// The projection of a completion onto the regression set may be anywhere
// between certain and possible. A strict claim must survive every completion.
fn improvement(bdd: &mut Bdd, left: Bounds, right: Bounds) -> Option<Id> {
    if bdd.minus(left.possible, right.certain) != NO {
        return None;
    }
    Some(bdd.and(right.certain, left.retained))
}

#[derive(Serialize)]
struct Example {
    client: String,
    target: String,
    features: Vec<String>,
}

#[derive(Serialize)]
struct Alternative {
    candidate: String,
    avoided: u64,
    example: Example,
}

#[derive(Serialize)]
struct Candidate {
    id: String,
    confirmed: u64,
    unresolved: u64,
    upper_bound: u64,
    strictly_better: Vec<Alternative>,
}

#[derive(Serialize)]
struct Frontier {
    schema: &'static str,
    baseline: String,
    supported_per_candidate: u64,
    comparisons_withheld: bool,
    candidates: Vec<Candidate>,
}

#[derive(Clone, Copy, Default)]
pub(crate) struct State {
    pub pass: Id,
    pub fail: Id,
}

pub(crate) struct Sequence {
    pub client: String,
    pub target: String,
    pub support: Id,
    pub states: Vec<State>,
    bounds: Vec<Bounds>,
}

pub(crate) fn sequences(v: &Value, plan: &Plan, bdd: &mut Bdd) -> Result<(Vec<Sequence>, u64)> {
    plan.validate()?;
    let limit = bdd.nodes.len() + 2;
    let inputs: Vec<Input> = serde_json::from_value(v["comparisons"].clone())?;
    let mut map = BTreeMap::new();
    for input in &inputs {
        let key = (&input.candidate, &input.client, &input.target);
        if map.insert(key, input).is_some() {
            return Err("duplicate comparison".into());
        }
    }
    let mut groups = Vec::new();
    let mut supported_per_candidate = 0u64;
    let global = bdd.parse(&plan.support)?;
    for client in &plan.consumers {
        let local = bdd.parse(&client.support)?;
        let support = bdd.and(global, local);
        for target in &plan.targets {
            supported_per_candidate = supported_per_candidate
                .checked_add(bdd.count(support))
                .ok_or("support count overflow")?;
            let mut bounds = Vec::new();
            let mut states = vec![State::default()];
            for revision in &plan.revisions[1..] {
                let row = map
                    .remove(&(&revision.id, &client.id, target))
                    .ok_or("missing candidate result")?;
                if row.support.root != support {
                    return Err("declared support differs across comparisons".into());
                }
                bounds.push(row.bounds(bdd, limit)?);
                let pass = bdd.or(row.retained.root, row.regressed.root);
                let fail = bdd.or(row.still_failing.root, row.repaired.root);
                states[0].pass = bdd.or(states[0].pass, pass);
                states[0].fail = bdd.or(states[0].fail, fail);
                states.push(State {
                    pass: bdd.or(row.retained.root, row.repaired.root),
                    fail: bdd.or(row.regressed.root, row.still_failing.root),
                });
            }
            if bdd.and(states[0].pass, states[0].fail) != NO {
                return Err("contradictory baseline outcomes".into());
            }
            groups.push(Sequence {
                client: client.id.clone(),
                target: target.clone(),
                support,
                states,
                bounds,
            });
        }
    }
    if !map.is_empty() || groups.is_empty() {
        return Err("missing consumers or unexpected comparison".into());
    }
    Ok((groups, supported_per_candidate))
}

fn calculate(v: &Value, bdd: &mut Bdd) -> Result<Frontier> {
    let plan: Plan = serde_json::from_value(v["family"]["plan"].clone())?;
    let (series, supported_per_candidate) = sequences(v, &plan, bdd)?;
    let groups: Vec<_> = series
        .iter()
        .map(|seq| (&seq.client, &seq.target, &seq.bounds))
        .collect();
    let comparisons_withheld =
        v["study"]["disagreements"] != 0 || v["study"]["skipped_audits"] != 0;
    let mut candidates = Vec::new();
    for (i, revision) in plan.revisions[1..].iter().enumerate() {
        let mut confirmed = 0;
        let mut upper_bound = 0;
        for (_, _, bounds) in &groups {
            confirmed += bdd.count(bounds[i].certain);
            upper_bound += bdd.count(bounds[i].possible);
        }
        let mut strictly_better = Vec::new();
        'alternatives: for (j, alternative) in plan.revisions[1..].iter().enumerate() {
            if i == j || comparisons_withheld || confirmed == 0 {
                continue;
            }
            let mut avoided = 0;
            let mut example = None;
            for (client, target, bounds) in &groups {
                let Some(retained) = improvement(bdd, bounds[j], bounds[i]) else {
                    continue 'alternatives;
                };
                avoided += bdd.count(retained);
                if example.is_none() {
                    if let Some(mask) = bdd.minimum(retained) {
                        example = Some(Example {
                            client: (*client).clone(),
                            target: (*target).clone(),
                            features: bdd.features(mask),
                        });
                    }
                }
            }
            if let Some(example) = example {
                strictly_better.push(Alternative {
                    candidate: alternative.id.clone(),
                    avoided,
                    example,
                });
            }
        }
        candidates.push(Candidate {
            id: revision.id.clone(),
            confirmed,
            unresolved: upper_bound - confirmed,
            upper_bound,
            strictly_better,
        });
    }
    Ok(Frontier {
        schema: "branchline/frontier/1",
        baseline: plan.revisions[0].id.clone(),
        supported_per_candidate,
        comparisons_withheld,
        candidates,
    })
}

pub fn run(path: &Path, json: bool) -> Result<()> {
    let (v, _, mut bdd) = report::load(path)?;
    let result = calculate(&v, &mut bdd)?;
    if json {
        println!("{}", serde_json::to_string_pretty(&result)?);
        return Ok(());
    }
    println!(
        "Baseline {} · {} supported builds per revision",
        result.baseline, result.supported_per_candidate
    );
    if result.comparisons_withheld {
        println!("Ordering withheld because the audit disagreed or skipped builds.");
    }
    for c in result.candidates {
        println!(
            "{} · {} confirmed breaks, {} unresolved",
            c.id, c.confirmed, c.unresolved
        );
        for other in c.strictly_better {
            let ex = other.example;
            let features = if ex.features.is_empty() {
                "no local features".to_owned()
            } else {
                ex.features.join(",")
            };
            println!(
                "  {} has a strictly smaller regression set and retains {} of these breaks.",
                other.candidate, other.avoided
            );
            println!("  Example: {} [{}], {}", ex.client, ex.target, features);
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn every_completion_respects_a_strict_improvement() {
        let mut b = Bdd::new(&["bit".into()]);
        // For each of two assignments choose pass, break, or unresolved.
        let mut worlds = Vec::new();
        for code in 0..9 {
            let mut masks = [0u8; 3];
            let mut roots = [NO; 3];
            for (i, state) in [code % 3, code / 3].into_iter().enumerate() {
                let p = b.point(i as u64);
                roots[state] = b.or(roots[state], p);
                masks[state] |= 1 << i;
            }
            let completions: Vec<u8> = (0..4)
                .filter(|&m| (m & masks[1]) == masks[1] && (m & masks[0]) == 0)
                .collect();
            let bounds = Bounds {
                retained: roots[0],
                certain: roots[1],
                possible: b.or(roots[1], roots[2]),
            };
            worlds.push((bounds, completions));
        }
        for (l, lc) in &worlds {
            for (r, rc) in &worlds {
                let expected = lc.iter().all(|a| rc.iter().all(|b| a != b && a & b == *a));
                let actual = improvement(&mut b, *l, *r).is_some_and(|i| i != NO);
                assert_eq!(actual, expected);
            }
        }
    }
}
