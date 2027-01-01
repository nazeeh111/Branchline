use crate::Result;
use serde_json::Value;
use std::{fmt::Write, fs, path::Path};

fn title(data: &Value) -> String {
    let n = data["regressions"].as_u64().unwrap_or(0);
    match data["exit"].as_i64() {
        Some(4) => "Conflicting compiler evidence".into(),
        Some(3) => "Incomplete release comparison".into(),
        Some(0) => "No regression in the checked callers".into(),
        _ if n == 1 => "One caller configuration regressed".into(),
        _ => format!("{n} caller configurations regressed"),
    }
}

pub(super) fn save(out: &Path, data: &Value) -> Result<()> {
    let label = title(data);
    let package = data["package"].as_str().unwrap_or_default();
    let combined = &data["combined"];
    let total = |k: &str| data[k].as_array().map_or(0, Vec::len);
    let checks = data["checks"].as_u64().unwrap_or(0) as usize
        + data["traces"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|t| t["checks"].as_u64().unwrap_or(0) as usize)
            .sum::<usize>()
        + combined["runs"].as_array().map_or(0, Vec::len)
        + data["search"]["runs"].as_array().map_or(0, Vec::len)
        + data["migrations"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|m| m["runs"].as_array().map_or(0, Vec::len))
            .sum::<usize>();
    let n = total("comparisons");
    let mut md=format!("# {package} · {label}\n\nChecked {n} caller configurations with {checks} Cargo checks. Discovery costs are separate.\n\n");
    if data["method"] == "syntax" {
        md.push_str("Discovery inspected unexpanded Rust source. It can miss macros, re-exports, configuration branches and generic cases. Only compiled callers have verdicts.\n\n");
    } else if data["method"] == "rustdoc" {
        md.push_str("Discovery inspected the expanded API with nightly rustdoc.\n\n");
    }
    let search = &data["search"];
    if data["method"] == "projects" {
        md.push_str("Cargo checked complete downstream libraries. Feature requests apply to each client.\n\n");
    }
    if let Some(attempts) = search["attempts"].as_array() {
        let edits = search["basis"].as_array().unwrap().len();
        let unknown = attempts.iter().filter(|a| a["status"] == "unknown").count();
        writeln!(
            md,
            "{} rollback attempts across {edits} source edits. {unknown} inconclusive.\n",
            attempts.len()
        )?;
        let conflict = &search["conflict"];
        if let Some(clients) = conflict["clients"].as_array() {
            let summary = if conflict["minimal"] == true {
                "Each of these builds can be left out to satisfy the remaining group."
            } else {
                "The smallest conflict is unresolved."
            };
            writeln!(
                md,
                "No choice of these edits satisfies the following builds together. {summary}\n"
            )?;
            for id in clients {
                let row = &data["comparisons"][id.as_u64().unwrap() as usize];
                writeln!(md, "- `{}`", row["client"].as_str().unwrap())?;
            }
            md.push('\n');
        }
    }
    if let Some(reason) = data["reason"].as_str() {
        writeln!(md, "{reason}\n")?;
    }
    if combined["file"] == "combined.patch" {
        let n = combined["goals"].as_array().unwrap().len();
        let scope = if combined["minimal"] == true {
            "Every strict subset failed on a protected client. Other solutions can exist."
        } else {
            "Minimality is unresolved."
        };
        writeln!(md,"[Combined rollback](combined.patch) passed on {n} protected caller configurations. Reversal restored each original outcome. {scope} Review the diff for intended APIs.\n")?;
    } else if let Some(reason) = combined["reason"].as_str() {
        writeln!(md, "No combined patch was verified. {reason}\n")?;
    }
    for migration in data["migrations"].as_array().into_iter().flatten() {
        let index = migration["index"].as_u64().unwrap() as usize;
        let name = data["discovery"]["projects"][index]["package"]
            .as_str()
            .unwrap();
        if let Some(path) = migration["file"].as_str() {
            let n = migration["goals"].as_array().unwrap().len() / 2;
            writeln!(md,"[Client migration for {name}]({path}) passed on both releases for all {n} requested client settings. Reversing the diff restored the original results.\n")?;
            if migration["adapters"]
                .as_array()
                .is_some_and(|a| !a.is_empty())
            {
                md.push_str("The migration includes baseline code. Review behavior, attribution and license terms before use.\n\n");
            }
        } else if let Some(reason) = migration["reason"].as_str() {
            writeln!(md, "No migration verified for {name}. {reason}\n")?;
        }
    }
    if total("comparisons") > 0 {
        md.push_str("[Full comparison](check/report.html) · [Checked plan](plan.json)\n\n");
    }
    for row in data["comparisons"].as_array().into_iter().flatten() {
        let Some(obs) = row["observation"].as_object() else {
            continue;
        };
        let Some(path) = obs.get("witness").and_then(Value::as_str) else {
            continue;
        };
        let client = row["client"].as_str().unwrap_or_default();
        let flags = row["features"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .collect::<Vec<_>>();
        let mut counts = std::collections::BTreeMap::new();
        for code in obs
            .get("errors")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(|e| e["code"].as_str())
        {
            *counts.entry(code).or_insert(0usize) += 1;
        }
        let codes = counts
            .into_iter()
            .map(|(code, n)| {
                if n == 1 {
                    code.to_owned()
                } else {
                    format!("{code} × {n}")
                }
            })
            .collect::<Vec<_>>();
        writeln!(
            md,
            "- [{client} · {}](check/{path}/README.md) {}",
            codes.join(", "),
            flags.join(" + ")
        )?;
    }
    for t in data["traces"].as_array().into_iter().flatten() {
        let client = t["client"].as_str().unwrap_or_default();
        let code = t["diagnostic"]["code"].as_str().unwrap_or_default();
        if let Some(path) = t["report"].as_str() {
            writeln!(md, "- [{client} · {code}]({path}/index.html)")?;
        } else {
            writeln!(md, "- {client} · {code}")?;
        }
        if let Some(reason) = t["reason"].as_str() {
            writeln!(md, "  {reason}")?;
        }
    }
    md.push_str("\nOnly the listed callers and their recorded settings were checked. Discovery can miss clients. A partial search leaves untested selections unresolved. This directory contains private copies of the input packages.\n");
    fs::write(out.join("summary.md"), &md)?;
    fs::write(out.join("index.html"), crate::web::render(data)?)?;
    fs::write(out.join("preflight.json"), serde_json::to_vec_pretty(data)?)?;
    println!("\n{md}\n{}", out.join("index.html").display());
    Ok(())
}
