//! Conditional, pre-adjustment method result comparisons. This analysis is
//! advisory. Only the declared downstream clients determine release status.
use crate::{
    compiler::{native::Method, Build, Diagnostic, Runner, Status},
    engine::{Study, World},
    evidence::{Comparison, Region},
    guard::{Id, NO},
    model::Family,
    Result,
};
use serde::Serialize;
use std::{collections::BTreeMap, fs};

#[derive(Debug, Serialize)]
pub struct Observation {
    pub paired: Region,
    pub without_pair: Region,
    pub changed: Region,
    pub differences: Vec<Difference>,
}

#[derive(Debug, Serialize)]
pub struct Difference {
    pub query: usize,
    pub old_run: usize,
    pub new_run: usize,
    pub site: Method,
    pub now: String,
    pub condition: Region,
    pub example: Option<Example>,
    pub note: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct Example {
    pub path: String,
    pub mask: u64,
    pub features: Vec<String>,
    pub body: String,
    pub before: usize,
    pub after: usize,
    pub diagnostic: Diagnostic,
}

type Calls<'a> = BTreeMap<(usize, Id, usize, usize, &'a str), (usize, &'a Method)>;

fn calls<'a>(runner: &'a Runner, world: &World) -> Result<Calls<'a>> {
    let mut calls = BTreeMap::new();
    for fact in &world.facts {
        let (Some(id), Some(q)) = (fact.run, fact.query) else {
            continue;
        };
        if fact.kind != "item" || fact.status != Status::Pass {
            continue;
        }
        let read = runner.runs[id]
            .compiler_reads
            .as_ref()
            .and_then(|all| {
                all.iter().find(|r| {
                    r.demand.query == q
                        && r.demand.client == world.client
                        && r.demand.guard == fact.guard
                })
            })
            .and_then(|r| r.methods.as_ref())
            .ok_or("missing guarded method observations")?;
        for site in read {
            if site.shape == "other" {
                continue;
            }
            let key = (q, fact.guard, site.start, site.end, site.name.as_str());
            if calls.insert(key, (id, site)).is_some() {
                return Err("ambiguous method receipt".into());
            }
        }
    }
    Ok(calls)
}

fn compare(
    f: &mut Family,
    runner: &Runner,
    old: &World,
    new: &World,
    retained: Id,
) -> Result<Observation> {
    let all = calls(runner, old)?;
    let (mut paired, mut changed) = (NO, NO);
    let mut differences = vec![];
    // Both worlds use the same upstream request partitions. A successful
    // receipt from another guard cannot fill a missing side of this join.
    for (key, (new_run, after)) in calls(runner, new)? {
        let Some(&(old_run, site)) = all.get(&key) else {
            continue;
        };
        let region = f.bdd.and(retained, key.1);
        if region == NO {
            continue;
        }
        paired = f.bdd.or(paired, region);
        if site.shape == after.shape {
            continue;
        }
        changed = f.bdd.or(changed, region);
        differences.push(Difference {
            query: key.0,
            old_run,
            new_run,
            site: site.clone(),
            now: after.shape.clone(),
            condition: Region::new(&f.bdd, region),
            example: None,
            note: None,
        });
    }
    let without = f.bdd.minus(retained, paired);
    Ok(Observation {
        paired: Region::new(&f.bdd, paired),
        without_pair: Region::new(&f.bdd, without),
        changed: Region::new(&f.bdd, changed),
        differences,
    })
}

fn constrain(source: &str, site: &Method) -> Option<String> {
    let ty = site.constraint()?;
    let original = source.get(site.start..site.end)?;
    let mut body = source.to_owned();
    body.replace_range(
        site.start..site.end,
        &format!("::core::convert::identity::<{ty}>({original})"),
    );
    Some(body)
}

fn probe(
    f: &Family,
    runner: &mut Runner,
    world: &World,
    change: &mut Difference,
    serial: usize,
) -> Result<()> {
    let q = change.query;
    let Some(body) = constrain(&f.queries[q].body, &change.site) else {
        change.note = Some("No portable constraint for this result category".into());
        return Ok(());
    };
    let Some(mask) = f.bdd.minimum(change.condition.root) else {
        return Err("empty observation".into());
    };
    let path = format!("witnesses/observed-{serial:04}");
    let root = runner.out.join(&path);
    let check = |runner: &mut Runner, r, side: &str| -> Result<usize> {
        let mut b = Build::new(r, world.target, mask, vec![q], "type-probe");
        b.client = Some(world.client);
        b.replacement = Some(&body);
        b.save = Some(root.join(side));
        runner
            .check(f, b)?
            .ok_or_else(|| "type probe budget exhausted".into())
    };
    let before = check(runner, 0, "before")?;
    let after = check(runner, world.revision, "after")?;
    let unchanged = |a: usize, b: usize| {
        runner.runs[a].resolved == runner.runs[b].resolved
            && runner.runs[a].requested == runner.runs[b].requested
            && runner.same_lock(a, b)
    };
    let first = 2 + body[..change.site.start].matches('\n').count();
    let last = first
        + f.queries[q].body[change.site.start..change.site.end]
            .matches('\n')
            .count();
    let error = runner.runs[after]
        .diagnostics
        .iter()
        .find(|d| d.query == Some(q) && d.code == "E0308" && (first..=last).contains(&d.line));
    if runner.runs[before].status != Status::Pass
        || runner.runs[after].status != Status::Fail
        || !unchanged(before, change.old_run)
        || !unchanged(after, change.new_run)
        || error.is_none()
    {
        let reason = "The generated constraint did not yield a matching paired failure";
        change.note = Some(reason.into());
        fs::write(root.join("UNCONFIRMED"), reason)?;
        return Ok(());
    }
    let example = Example {
        path,
        mask,
        features: f.bdd.features(mask),
        body,
        before,
        after,
        diagnostic: error.expect("matched diagnostic").clone(),
    };
    let mut flags = "--locked --offline --lib --no-default-features".to_owned();
    if !example.features.is_empty() {
        flags.push_str(&format!(" --features {}", example.features.join(",")));
    }
    let target = &f.plan.targets[world.target];
    if target != "host" {
        flags.push_str(&format!(" --target {target}"));
    }
    fs::write(root.join("README.md"),format!(
        "# Generated type constraint\n\nBoth original builds passed. This extra program requires the earlier result category at one method call. The first command should pass and the second should produce `E0308`. Keep the original API checkouts available.\n\n```sh\ncargo check --manifest-path before/Cargo.toml {flags}\ncargo check --manifest-path after/Cargo.toml {flags}\n```\n"
    ))?;
    change.example = Some(example);
    Ok(())
}

/// Run after the ordinary verdicts and all requested replays. An extra
/// experiment never consumes their budget or changes their outcome.
pub fn analyze(
    f: &mut Family,
    runner: &mut Runner,
    study: &Study,
    rows: &mut [Comparison],
) -> Result<()> {
    let worlds: BTreeMap<_, _> = study
        .worlds
        .iter()
        .map(|w| ((w.client, w.target, w.revision), w))
        .collect();
    // An unconfirmed ordinary replay also consumed a witness attempt.
    let mut serial = runner.runs.iter().filter(|r| r.role == "replay").count() / 2;
    for (row, new) in rows
        .iter_mut()
        .zip(study.worlds.iter().filter(|w| w.revision != 0))
    {
        let old = worlds[&(new.client, new.target, 0)];
        let mut data = compare(f, runner, old, new, row.retained.root)?;
        for change in &mut data.differences {
            if serial >= runner.settings.max_witnesses || runner.left() < 2 {
                change.note = Some("No remaining witness or check budget".into());
                continue;
            }
            let count = runner.runs.len();
            probe(f, runner, new, change, serial)?;
            serial += usize::from(runner.runs.len() != count);
        }
        row.observation = Some(data);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn constraint_keeps_the_original_expression_and_never_guesses_a_nominal_type() {
        let mut site = Method {
            start: 8,
            end: 13,
            name: "a".into(),
            shape: "ref".into(),
        };
        assert_eq!(
            constrain("let _ = x.a().b();", &site).unwrap(),
            "let _ = ::core::convert::identity::<&_>(x.a()).b();"
        );
        site.shape = "adt".into();
        assert!(constrain("let _ = x.a().b();", &site).is_none());
    }
}
