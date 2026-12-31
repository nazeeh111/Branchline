//! Paired ordinary Cargo replays. All witnesses come from satisfiable guards.
//! A smaller source is kept only if the same diagnostic survives and the
//! baseline still checks. Source reduction never participates in projection.
use crate::{
    compiler::{Build, Diagnostic, Runner, Status},
    engine::Study,
    guard::{Bdd, Id, NO},
    model::{parse_body, Family},
    Result,
};
use serde::Serialize;
use std::{fs, path::PathBuf};
use syn::spanned::Spanned;

#[derive(Clone, Debug, Serialize)]
pub struct Region {
    pub root: Id,
    pub count: u64,
    pub when: String,
    pub minimum: Option<Vec<String>>,
}
impl Region {
    pub fn new(bdd: &Bdd, id: Id) -> Self {
        Self {
            root: id,
            count: bdd.count(id),
            when: bdd.expression(id),
            minimum: bdd.minimum(id).map(|m| bdd.features(m)),
        }
    }
}

#[derive(Debug, Serialize)]
pub struct Removal {
    /// UTF-8 bytes in the body immediately before this accepted deletion.
    pub range: std::ops::Range<usize>,
    pub after: usize,
    pub before: usize,
}

#[derive(Debug, Serialize)]
pub struct Witness {
    pub path: String,
    pub query: Option<usize>,
    pub condition: Region,
    pub mask: u64,
    pub features: Vec<String>,
    pub diagnostic: Diagnostic,
    pub before: usize,
    pub after: usize,
    pub statement_minimal: bool,
    pub reductions: usize,
    pub removals: Vec<Removal>,
    pub causes: Vec<crate::cause::Cause>,
    pub attribution_error: Option<String>,
    pub slice: Option<crate::slice::Slice>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub repair: Option<crate::repair::Repair>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub feature_repair: Option<crate::feature_repair::Repair>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub repair_note: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct Comparison {
    pub client: String,
    pub candidate: String,
    pub target: String,
    pub support: Region,
    pub retained: Region,
    pub regressed: Region,
    pub within_support: String,
    pub repaired: Region,
    pub still_failing: Region,
    pub unresolved: Region,
    pub witnesses: Vec<Witness>,
    pub unconfirmed: Region,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub observation: Option<crate::observe::Observation>,
}

struct Replay<'a> {
    client: usize,
    revision: usize,
    target: usize,
    mask: u64,
    query: Option<usize>,
    diagnostic: &'a Diagnostic,
}

fn check_source(
    f: &Family,
    runner: &mut Runner,
    spec: &Replay<'_>,
    candidate: bool,
    body: Option<&str>,
    save: Option<PathBuf>,
) -> Result<Option<usize>> {
    let revision = if candidate { spec.revision } else { 0 };
    let items = if let Some(q) = spec.query {
        vec![q]
    } else {
        f.active(spec.client, spec.mask)
    };
    let mut req = Build::new(
        revision,
        spec.target,
        spec.mask,
        items,
        if save.is_some() { "replay" } else { "reduce" },
    );
    req.client = Some(spec.client);
    req.replacement = body;
    req.source = f.clients[spec.client].source.as_deref();
    req.project = f.clients[spec.client].project.as_ref();
    req.save = save;
    runner.check(f, req)
}

fn same_failure(runner: &Runner, index: usize, d: &Diagnostic) -> bool {
    let run = &runner.runs[index];
    run.status == Status::Fail && run.diagnostics.iter().any(|e| d.matches(e))
}

type Candidate = (std::ops::Range<usize>, String);

pub(crate) fn deletions(body: &str) -> Result<Vec<Candidate>> {
    let mut proposals = vec![];
    for statement in parse_body(body)?.stmts {
        let range = statement.span().byte_range();
        let Some(start) = range.start.checked_sub(2) else {
            return Err("invalid statement span".into());
        };
        let end = range.end.checked_sub(2).ok_or("invalid statement span")?;
        if body.get(start..end).is_none() || start == end {
            return Err("invalid statement offsets".into());
        }
        let mut s = body.to_owned();
        s.replace_range(start..end, "");
        proposals.push((start..end, s.trim().to_string()));
    }
    Ok(proposals)
}

fn reduce(
    f: &Family,
    runner: &mut Runner,
    spec: &Replay<'_>,
) -> Result<(Option<String>, bool, Vec<Removal>)> {
    let Some(id) = spec.query else {
        return Ok((None, false, vec![]));
    };
    let mut body = f.queries[id].body.clone();
    let mut changes = vec![];
    let mut attempts = 0;
    'sweep: loop {
        let choices = deletions(&body)?;
        // A single statement is already deletion-minimal. Its empty replacement
        // contains no user span capable of reproducing this primary diagnostic.
        if choices.len() <= 1 {
            return Ok((Some(body), true, changes));
        }
        for (range, next) in choices {
            if attempts >= runner.settings.max_reductions || runner.left() < 4 {
                return Ok((Some(body), false, changes));
            }
            attempts += 1;
            // Two slots are reserved above for final, ordinary replays.
            let after = check_source(f, runner, spec, true, Some(&next), None)?.unwrap();
            if runner.runs[after].status == Status::Unknown {
                return Ok((Some(body), false, changes));
            }
            if same_failure(runner, after, spec.diagnostic) {
                let before = check_source(f, runner, spec, false, Some(&next), None)?.unwrap();
                match runner.runs[before].status {
                    Status::Pass => {
                        body = next;
                        changes.push(Removal {
                            range,
                            after,
                            before,
                        });
                        continue 'sweep;
                    }
                    Status::Unknown => return Ok((Some(body), false, changes)),
                    Status::Fail => {}
                }
            }
        }
        return Ok((Some(body), true, changes));
    }
}

fn replay(
    f: &Family,
    runner: &mut Runner,
    spec: &Replay<'_>,
    region: Id,
    number: usize,
) -> Result<Option<Witness>> {
    if runner.left() < 2 || number >= runner.settings.max_witnesses {
        return Ok(None);
    }
    let (body, minimal, changes) = reduce(f, runner, spec)?;
    let path = format!("witnesses/{number:04}");
    let root = runner.out.join(&path);
    let before = check_source(
        f,
        runner,
        spec,
        false,
        body.as_deref(),
        Some(root.join("before")),
    )?
    .unwrap();
    let after = check_source(
        f,
        runner,
        spec,
        true,
        body.as_deref(),
        Some(root.join("after")),
    )?
    .unwrap();
    if runner.runs[before].status != Status::Pass || !same_failure(runner, after, spec.diagnostic) {
        fs::write(
            root.join("UNCONFIRMED"),
            "The ordinary Cargo replay diverged. See report.json.\n",
        )?;
        return Ok(None);
    }
    let diagnostic = runner.runs[after]
        .diagnostics
        .iter()
        .find(|e| spec.diagnostic.matches(e))
        .unwrap()
        .clone();
    let features = f.bdd.features(spec.mask);
    let mut flags = "--locked --offline --lib --no-default-features".to_string();
    if !features.is_empty() {
        flags.push_str(&format!(" --features {}", features.join(",")));
    }
    let target = &f.plan.targets[spec.target];
    if target != "host" {
        flags.push_str(&format!(" --target {target}"));
    }
    let readme=format!("# {} → {}\n\nFrom this directory, the first command should pass. The second should produce `{}`.\n\n```sh\ncargo check --manifest-path before/Cargo.toml {flags}\ncargo check --manifest-path after/Cargo.toml {flags}\n```\n\nThe manifests refer to the original checkout paths. Keep both source trees and the Cargo cache available.\n",
        f.plan.revisions[0].id, f.plan.revisions[spec.revision].id,diagnostic.code);
    fs::write(root.join("README.md"), readme)?;
    let mut causes = vec![];
    let mut attribution_error = None;
    let slice = crate::slice::minimize(
        f,
        runner,
        spec.client,
        spec.mask,
        &path,
        (spec.revision, spec.target),
        (&diagnostic, before, after),
    )?;
    let reduced = slice.as_ref().map(crate::slice::Slice::body);
    // A direct check can still identify the originating function. Its text
    // helps find edits, but interventions must rebuild every active item.
    let input = &f.clients[spec.client];
    let direct = diagnostic
        .query
        .filter(|id| {
            input.source.is_none()
                && input.project.is_none()
                && runner.runs[after].items.contains(id)
        })
        .map(|id| f.queries[id].body.as_str());
    if let (true, Some(source)) = (
        runner.settings.attribute,
        body.as_deref().or(reduced.as_deref()).or(direct),
    ) {
        let request = crate::cause::Request {
            client: spec.client,
            after,
            revision: spec.revision,
            target: spec.target,
            mask: spec.mask,
            query: spec.query,
            body: source,
            expected: &diagnostic,
        };
        match crate::cause::test(f, runner, request) {
            Ok(items) => causes = items,
            Err(e) => attribution_error = Some(e.to_string()),
        }
    }
    if slice.is_some() {
        use std::io::Write;
        let mut file = fs::OpenOptions::new()
            .append(true)
            .open(root.join("README.md"))?;
        writeln!(file,"\n## Single-statement reproduction\n\nThe same diagnostic survives in these two small libraries.\n\n```sh\ncargo check --manifest-path minimal/before/Cargo.toml {flags}\ncargo check --manifest-path minimal/after/Cargo.toml {flags}\n```")?;
    }
    let mut w = Witness {
        repair: None,
        feature_repair: None,
        repair_note: None,
        path,
        slice,
        causes,
        attribution_error,
        query: spec.query,
        condition: Region::new(&f.bdd, region),
        mask: spec.mask,
        features,
        diagnostic,
        before,
        after,
        statement_minimal: minimal,
        reductions: changes.len(),
        removals: changes,
    };
    if runner.settings.repair {
        match crate::repair::test(f, runner, &w, spec.client, spec.revision, spec.target) {
            Ok(Some(repair)) => {
                use std::io::Write;
                let mut readme = fs::OpenOptions::new()
                    .append(true)
                    .open(root.join("README.md"))?;
                writeln!(readme, "\n## Candidate downstream edit\n\nThe [patch](repair.patch) compiled on both releases for this witness. The original ambiguity returned after restoration. Review the intended method and behavior before applying. From the downstream package root, run `git apply --check /path/to/repair.patch`.")?;
                w.repair = Some(repair);
            }
            Ok(None) => match crate::feature_repair::test(
                f,runner,&w,spec.client,spec.revision,spec.target
            ) {
                Ok(Some(proof)) => {
                    use std::io::Write;
                    let mut readme = fs::OpenOptions::new()
                        .append(true)
                        .open(root.join("README.md"))?;
                    let r = &proof.request;
                    let labels=r.features.iter().map(|f|format!("`{}/{}`",r.package,f)).collect::<Vec<_>>().join(", ");
                    writeln!(readme, "\n## Verified feature request\n\nThe client lost {labels} on version `{}`. An explicit request in the harness compiled on both releases. Removing it reproduced the diagnostic. Review enabling these features directly in the client's existing dependency declaration. This test covers the witnessed configuration only.\n\n```sh\ncargo check --manifest-path feature-before/Cargo.toml {flags}\ncargo check --manifest-path feature-after/Cargo.toml {flags}\ncargo check --manifest-path after/Cargo.toml {flags}\n```",r.version)?;
                    if !proof.reactivated.is_empty() {
                        writeln!(readme,"\nOptional packages restored from the original baseline include {}.",proof.reactivated.join(", "))?;
                    }
                    if !proof.omissions.is_empty(){
                        writeln!(readme,"\nRemoving any single requested feature made the client fail. This establishes a one-deletion minimum for this request. The following checks should each fail.")?;
                        for (i,feature) in r.features.iter().enumerate(){
                            writeln!(readme,"\nWithout `{feature}`\n\n```sh\ncargo check --manifest-path feature-minus-{i}/Cargo.toml {flags}\n```")?;
                        }
                    }
                    w.feature_repair = Some(proof);
                }
                Ok(None) => w.repair_note = Some(
                    "No verified repair for this witness within the supported syntax and check budget."
                        .into(),
                ),
                Err(error) => w.repair_note = Some(error.to_string()),
            },
            Err(error) => w.repair_note = Some(error.to_string()),
        }
    }
    fs::write(root.join("replay.json"), serde_json::to_vec_pretty(&w)?)?;
    Ok(Some(w))
}

pub fn compare(f: &mut Family, runner: &mut Runner, study: &Study) -> Result<Vec<Comparison>> {
    let mut rows = Vec::new();
    let mut number = 0;
    for new in &study.worlds {
        if new.revision == 0 {
            continue;
        }
        let base = study
            .worlds
            .iter()
            .find(|w| w.client == new.client && w.target == new.target && w.revision == 0)
            .ok_or("missing baseline")?;
        let retained = f.bdd.and(base.passed, new.passed);
        let repaired = f.bdd.and(base.failed, new.passed);
        let still_failing = f.bdd.and(base.failed, new.failed);
        let raw = f.bdd.and(base.passed, new.failed);
        let mut confirmed = NO;
        let mut witnesses = vec![];
        for fact in &new.facts {
            if fact.status != Status::Fail {
                continue;
            }
            let region = f.bdd.and(raw, fact.guard);
            if region == NO {
                continue;
            }
            let Some(index) = fact.run else {
                continue;
            };
            let Some(diagnostic) = runner.runs[index]
                .diagnostics
                .iter()
                .find(|d| fact.query.is_none() || d.query == fact.query)
                .cloned()
            else {
                continue;
            };
            let spec = Replay {
                client: new.client,
                revision: new.revision,
                target: new.target,
                mask: f.bdd.minimum(region).unwrap(),
                query: fact.query,
                diagnostic: &diagnostic,
            };
            if let Some(w) = replay(f, runner, &spec, region, number)? {
                confirmed = f.bdd.or(confirmed, region);
                witnesses.push(w);
            }
            number += 1;
        }
        let unconfirmed = f.bdd.minus(raw, confirmed);
        let unknown = f.bdd.or(base.unresolved, new.unresolved);
        let unresolved = f.bdd.or(unknown, unconfirmed);
        let concise = f.bdd.within(confirmed, new.support);
        let b = &f.bdd;
        let stats = [retained, repaired, still_failing, confirmed, unresolved];
        if stats.iter().map(|&g| b.count(g)).sum::<u64>() != b.count(new.support) {
            return Err("internal error: comparison does not partition support".into());
        }
        rows.push(Comparison {
            client: f.clients[new.client].id.clone(),
            candidate: f.plan.revisions[new.revision].id.clone(),
            target: f.plan.targets[new.target].clone(),
            support: Region::new(b, new.support),
            retained: Region::new(b, retained),
            regressed: Region::new(b, confirmed),
            within_support: b.expression(concise),
            repaired: Region::new(b, repaired),
            still_failing: Region::new(b, still_failing),
            unresolved: Region::new(b, unresolved),
            unconfirmed: Region::new(b, unconfirmed),
            observation: None,
            witnesses,
        });
    }
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn deletion_respects_unicode_and_semicolons() {
        let d = deletions("let é = 2;\nlet _ = é;").unwrap();
        assert_eq!(
            d,
            vec![(0..11, "let _ = é;".into()), (12..23, "let é = 2;".into())]
        );
    }
}
