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
    enabled: bool,
) -> Result<Vec<Value>> {
    let mut result = vec![];
    if !enabled {
        return Ok(result);
    }
    let mut left = 96 * 1024 * 1024usize;
    for (pi, p) in profiles.iter().enumerate() {
        if p.disagreement.is_some() || p.baseline != Status::Pass {
            continue;
        }
        for (fi, failure) in p.minimal_failures.iter().enumerate() {
            if runner.left() < 2 || result.len() == 24 {
                return Ok(result);
            }
            let dir = format!("cases/p{}-{}", pi + 1, fi + 1);
            let mut attempts = vec![];
            let mut matched = true;
            for (name, point) in [("before", &[][..]), ("break", failure.paths.as_slice())] {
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
                runner.discard_private_target(id)?;
                matched &= matches(runner, cell.run, id);
                attempts.push(json!({"side":name,"run":id,"files":files.keys().collect::<Vec<_>>(),"bytes":size}));
            }
            result.push(json!({"profile":pi,"failure":fi,"directory":dir,"confirmed":matched,"attempts":attempts}));
        }
    }
    Ok(result)
}

pub(super) fn save(out: &Path, data: &Value) -> Result<()> {
    let mut md=format!("# File combinations in {}\n\n{} changed files give {} possible selections per configuration.\n\n",
        data["package"].as_str().unwrap_or_default(),data["edits"].as_array().unwrap().len(),data["selections"].as_str().unwrap());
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
        for (key, title) in [
            ("minimal_failures", "Minimal failure"),
            ("minimal_rollbacks", "Minimal rollback"),
        ] {
            for item in p[key].as_array().unwrap() {
                let names = item["paths"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|i| {
                        let n = i.as_u64().unwrap() as usize;
                        format!(
                            "`{}`",
                            data["edits"][n]["path"].as_str().unwrap().replace('`', "'")
                        )
                    })
                    .collect::<Vec<_>>();
                writeln!(md, "- {title} with {}", names.join(" + "))?;
            }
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
        .filter(|a| a["confirmed"] == true)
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
        let target = p["actual_target"].as_str().unwrap();
        let target = if target == "host" {
            String::new()
        } else {
            format!(" --target {target}")
        };
        writeln!(md,"### Replay {path} from this directory\n\n```sh\ncargo check --locked --manifest-path {path}/before/client/Cargo.toml{target}\ncargo check --locked --manifest-path {path}/break/client/Cargo.toml{target}\n```\n")?;
    }
    md.push_str("Only complete files are switched. Minimal means no strict subset has the same effect. The conclusions apply to this probe, toolchain, target, environment and feature selection. Unobserved choices stay unresolved.\n");
    fs::write(out.join("summary.md"), &md)?;
    fs::write(out.join("index.html"), crate::web::render(data)?)?;
    println!("{md}\n{}", out.join("index.html").display());
    Ok(())
}
