use super::{matches, region::Region, trees, Profile, Trees};
use crate::{
    compiler::{Build, Runner, Status},
    model::Family,
    Result,
};
use serde_json::{json, Value};
use std::{fmt::Write as _, fs, path::Path};

/// Export only the dependency files needed to reproduce the observed
/// result, plus its Cargo manifest. The ordinary compiler must agree on
/// both snapshots before either is advertised as a reproducer.
pub(super) fn export(
    trees: &Trees,
    family: &Family,
    profiles: &[Profile],
    runner: &mut Runner,
    opt: &super::options::Options,
) -> Result<Vec<Value>> {
    let mut result = vec![];
    if !opt.projects {
        return Ok(result);
    }
    let mut left = 96 * 1024 * 1024usize;
    for (pi, p) in profiles.iter().enumerate() {
        if p.disagreement.is_some() || p.baseline != Status::Pass {
            continue;
        }
        // Prefer baseline witnesses. If an invalid proper subset blocks
        // absolute minimality, keep a checked one-edit contrast instead.
        let mut pairs: Vec<_> = p
            .minimal_failures
            .iter()
            .enumerate()
            .map(|(fi, f)| (Some(fi), None, &[][..], f.paths.as_slice()))
            .collect();
        if pairs.is_empty() {
            if let Some((i, s)) = p.switches.as_ref().and_then(|v| {
                v.iter()
                    .enumerate()
                    .filter(|(_, s)| s.pass_check.is_some() && s.fail_check.is_some())
                    .min_by_key(|(_, s)| !s.breaks)
            }) {
                pairs.push((None, Some(i), s.passing.as_slice(), s.failing.as_slice()));
            }
        }
        for (seq, (failure, switch, before, after)) in pairs.into_iter().enumerate() {
            if runner.left() < 2 || result.len() == 24 {
                return Ok(result);
            }
            let dir = format!("cases/p{}-{}", pi + 1, seq + 1);
            let mut attempts = vec![];
            let mut matched = true;
            for (name, point) in [("before", before), ("break", after)] {
                let key = Region::point(trees.width(), point);
                let Some(cell) = p.cells.iter().find(|c| c.guard.intersects(&key)) else {
                    return Err("missing project evidence".into());
                };
                let mut files = trees.materialize(point);
                files.retain(|k, _| {
                    k == "Cargo.toml"
                        || trees.targets.contains(k)
                        || (!k.contains('/')
                            && (k.starts_with("LICENSE") || k.starts_with("COPYING")))
                        || cell.inputs.as_ref().map_or_else(
                            || k.starts_with("src/"),
                            |reads| {
                                reads.text.contains(k)
                                    || reads.binary.contains(k)
                                    || reads.present.contains(k)
                                    || reads.dependencies.contains(k)
                            },
                        )
                });
                let size = files.values().map(|v| v.len()).sum::<usize>();
                if size > left {
                    matched = false;
                    break;
                }
                left -= size;
                let root = runner.out.join(&dir).join(name);
                fs::create_dir_all(&root)?;
                let dep = root.join("api");
                trees::write(&dep, &files)?;
                let target = family
                    .plan
                    .targets
                    .iter()
                    .position(|t| t == &p.target)
                    .ok_or("missing target")?;
                let mask = (0..1u64 << family.plan.features.len())
                    .find(|m| family.dependency_features(*m) == p.features)
                    .ok_or("missing request")?;
                let mut b = Build::new(0, target, mask, vec![0], "isolate-project");
                b.package = Some(&dep);
                b.client = Some(0);
                b.lock_from = Some(cell.run);
                b.save = Some(root.join("client"));
                let id = runner.check(family, b)?.ok_or("project budget changed")?;
                runner.runs[id].revision = "overlay".into();
                if let Some(w) = &opt.witness {
                    w.restrict(&mut runner.runs[id]);
                }
                runner.discard_private_target(id)?;
                if opt.allow_script && crate::conditional::isolation_snapshot(&dep, true)? != files
                {
                    return Err("build changed the exported library source snapshot".into());
                }
                matched &= matches(runner, cell.run, id);
                attempts.push(json!({"side":name,"run":id,"files":files.keys().collect::<Vec<_>>(),"bytes":size}));
            }
            result.push(json!({"profile":pi,"failure":failure,"switch":switch,"directory":dir,"confirmed":matched,"attempts":attempts}));
        }
    }
    Ok(result)
}

fn label(edit: &Value) -> String {
    let path = edit["path"].as_str().unwrap().replace('`', "'");
    let path = if let Some(name) = edit["declaration"].as_str() {
        format!("{} · {path}", name.replace('`', "'"))
    } else {
        path
    };
    let h = &edit["hunk"]["after"];
    match (h["line"].as_u64(), h["count"].as_u64()) {
        (Some(i), Some(0)) => format!("`{path}` at deletion before line {i}"),
        (Some(i), Some(n)) => format!("`{path}` lines {i}–{}", i + n - 1),
        _ => format!("`{path}`"),
    }
}

fn list(data: &Value, ids: &Value) -> String {
    ids.as_array()
        .unwrap()
        .iter()
        .map(|i| label(&data["edits"][i.as_u64().unwrap() as usize]))
        .collect::<Vec<_>>()
        .join(" + ")
}

fn condition(data: &Value, guard: &str) -> String {
    if guard.len() > 9 && guard.matches('*').count() == 1 {
        if !guard.contains('0') {
            return "all the other edits are applied".into();
        }
        if !guard.contains('1') {
            return "all the other edits are at baseline".into();
        }
    }
    let mut clauses = vec![];
    for (i, c) in guard.bytes().enumerate() {
        if c == b'*' {
            continue;
        }
        let action = if c == b'1' { "apply" } else { "omit" };
        clauses.push(format!("{action} {}", label(&data["edits"][i])));
    }
    if clauses.is_empty() {
        "no other edits required".into()
    } else {
        clauses.join(", ")
    }
}

pub(super) fn save(out: &Path, data: &Value, quiet: bool) -> Result<()> {
    let mut md = format!(
        "# File combinations in {}\n\n{} edits give {} possible selections per configuration.\n\n",
        data["package"].as_str().unwrap_or_default(),
        data["edits"].as_array().unwrap().len(),
        data["selections"].as_str().unwrap()
    );
    if let Some(reason) = data["caller_barrier"].as_str() {
        writeln!(
            md,
            "This caller requires individual Cargo builds because it contains a local {reason}.\n"
        )?;
    }
    if data["allow_build_script"] == true {
        md.push_str("Trusted build scripts enabled. Each check uses a fresh copy of the package files. Scripts must depend only on those files and the fixed build environment. Only replay code you trust.\n\n");
    }
    if data["units"] == "items" {
        md.push_str("Rust declarations are aligned by name and order. Changes between declarations and unsupported files also participate.\n\n");
    }
    if data["source_only"] == true {
        writeln!(md,"Source comparison with the baseline manifest and non-library files fixed. {} differing package files were held constant.\n",data["frozen"].as_array().unwrap().len())?;
    }
    if let Some(code) = data["witness"]["diagnostic"]["code"].as_str() {
        writeln!(md,"Tracking {code} from the supplied downstream witness. A different error stays unresolved.\n")?;
    }
    let joint = &data["joint"];
    writeln!(md,"## Across all requested configurations\n\n{} selections pass everywhere, {} fail somewhere and {} are unresolved.\n",
        joint["passed"].as_str().unwrap(),joint["failed"].as_str().unwrap(),joint["unresolved"].as_str().unwrap())?;
    if let Some(reason) = joint["stopped"].as_str() {
        writeln!(md, "Combined analysis unavailable. {reason}.\n")?;
    }
    for (i, ids) in joint["minimal_rollbacks"]
        .as_array()
        .unwrap()
        .iter()
        .take(12)
        .enumerate()
    {
        let point: Vec<_> = (0..data["edits"].as_array().unwrap().len())
            .filter(|i| {
                !ids.as_array()
                    .unwrap()
                    .iter()
                    .any(|x| x.as_u64() == Some(*i as u64))
            })
            .collect();
        let selection = serde_json::json!(point);
        let checked = data["profiles"].as_array().unwrap().iter().all(|p| {
            p["controls"]
                .as_array()
                .unwrap()
                .iter()
                .any(|r| r["selected"] == selection)
        });
        let origin = if checked {
            "Checked selection"
        } else {
            "Inferred selection"
        };
        writeln!(md, "- {origin} after reverting {}", list(data, ids))?;
        if let Some(patch) = data["patches"].get(i) {
            if let Some(name) = patch["file"].as_str() {
                writeln!(md,"  [Verified rollback]({name}) passed with the proposed manifest for every requested build. Reversing it restored the original results.")?;
            } else {
                writeln!(
                    md,
                    "  No verified diff. {}.",
                    patch["reason"].as_str().unwrap_or("Incomplete check")
                )?;
            }
        } else if data["patch_requested"] == true {
            writeln!(md, "  Patch verification budget reached.")?;
        }
    }
    if data["patch_requested"] == true
        && joint["minimal_rollbacks"]
            .as_array()
            .is_some_and(|v| !v.is_empty())
    {
        writeln!(md,"\nA rollback can remove an intended API. Review any exported diff before applying it.\n")?;
    }
    for p in data["profiles"].as_array().unwrap() {
        let target = p["target"].as_str().unwrap();
        let names = p["features"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_str().unwrap())
            .collect::<Vec<_>>()
            .join(", ");
        writeln!(md,"## {target} · {}\n\n{} pass, {} fail, {} unresolved. {} compiler regions and {} ordinary checks.\n",
            if names.is_empty() {"no explicit features"} else {&names},
            p["passed"].as_str().unwrap(),p["failed"].as_str().unwrap(),p["unresolved"].as_str().unwrap(),p["cells"].as_array().unwrap().len(),p["controls"].as_array().unwrap().len())?;
        if p["disagreement"].is_null() && p["unresolved"] != "0" {
            let inconclusive = p["cells"]
                .as_array()
                .unwrap()
                .iter()
                .filter(|c| c["status"] == "unknown")
                .count();
            writeln!(md, "{inconclusive} checked selections were inconclusive. The remaining unresolved selections have no covering result.\n")?;
        }
        for (key, title) in [
            ("minimal_failures", "Minimal failure"),
            ("minimal_rollbacks", "Minimal rollback"),
        ] {
            for item in p[key].as_array().unwrap() {
                let names = list(data, &item["paths"]);
                writeln!(md, "- {title} with {names}")?;
            }
        }
        if let Some(edges) = p["switches"].as_array() {
            for edge in edges.iter().take(12) {
                let edit = &data["edits"][edge["edit"].as_u64().unwrap() as usize];
                let action = if edge["breaks"] == true {
                    "breaks"
                } else {
                    "restores"
                };
                writeln!(
                    md,
                    "- Applying {} {action} this build in {} selections of the other edits.",
                    label(edit),
                    edge["contexts"].as_str().unwrap()
                )?;
                if edge["pass_check"].is_null() || edge["fail_check"].is_null() {
                    writeln!(
                        md,
                        "  - The example pair relies on at least one inferred result."
                    )?;
                } else {
                    writeln!(
                        md,
                        "  - Ordinary Cargo checked both sides of the example pair."
                    )?;
                }
                for g in edge["when"].as_array().unwrap().iter().take(4) {
                    writeln!(md, "  - {}", condition(data, g.as_str().unwrap()))?;
                }
            }
        } else if p["disagreement"].is_null() {
            writeln!(md,"- Single-edit contrast limit reached. The individual build results remain available.")?;
        }
        if data["witness"].is_object() && p["candidate"] != "fail" {
            writeln!(
                md,
                "- The full source change did not reproduce the requested failure."
            )?;
        }
        if p["baseline"] != "pass" {
            writeln!(md, "- A passing baseline was not established.")?;
        }
        if let Some(msg) = p["disagreement"].as_str() {
            writeln!(md, "- All projections withdrawn. {msg}.")?;
        }
        if let Some(msg) = p["stopped"].as_str() {
            writeln!(md, "- Search stopped. {msg}.")?;
        }
        if p["controls_missing"] != 0 {
            writeln!(md, "- Some minimal sets lack ordinary control builds.")?;
        }
        md.push('\n');
    }
    let found: usize = data["profiles"]
        .as_array()
        .unwrap()
        .iter()
        .map(|p| p["minimal_failures"].as_array().unwrap().len())
        .sum();
    let verified = data["projects"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|a| a["confirmed"] == true && a["failure"].is_number())
        .count();
    if found > 0 && data["export"] == true {
        writeln!(
            md,
            "Verified {verified} of {found} minimal failures in exported Cargo projects.\n"
        )?;
    }
    for case in data["projects"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|p| p["confirmed"] == true)
    {
        let path = case["directory"].as_str().unwrap();
        let p = &data["profiles"][case["profile"].as_u64().unwrap() as usize];
        if case["switch"].is_number() {
            writeln!(md,"\nThe two projects differ by one selected edit. This comparison establishes its effect in that context.")?;
        }
        let target = p["actual_target"].as_str().unwrap();
        let target = if target == "host" {
            String::new()
        } else {
            format!(" --target {target}")
        };
        let flags: Vec<_> = p["local"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|n| n.as_str())
            .collect();
        let target = if flags.is_empty() {
            target
        } else {
            format!("{target} --features {}", flags.join(","))
        };
        writeln!(md,"### Replay {path} from this directory\n\n```sh\ncargo check --locked --manifest-path {path}/before/client/Cargo.toml{target}\ncargo check --locked --manifest-path {path}/break/client/Cargo.toml{target}\n```\n")?;
    }
    md.push_str("Checked selections have direct Cargo controls for the listed configurations. Inferred selections rely on matching compiler inputs. Minimality can use inferred results.\n\n");
    md.push_str("Minimal means no strict subset of the listed edits has the same effect. The conclusions apply to this probe, toolchain, target, environment and feature selection. Unobserved choices stay unresolved.\n");
    fs::write(out.join("summary.md"), &md)?;
    fs::write(out.join("index.html"), crate::web::render(data)?)?;
    if !quiet {
        println!("{md}\n{}", out.join("index.html").display());
    }
    Ok(())
}
