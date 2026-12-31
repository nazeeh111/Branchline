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
        + combined["runs"].as_array().map_or(0, Vec::len);
    let mut md=format!("# {package} · {label}\n\n{} caller configurations, {} source investigations and {checks} Cargo checks. Any rustdoc work is separate.\n\n",total("comparisons"),total("traces"));
    if data["method"] == "syntax" {
        md.push_str("Discovery inspected unexpanded Rust source. It can miss macros, re-exports, configuration branches and generic cases. Only compiled callers have verdicts.\n\n");
    } else if data["method"] == "rustdoc" {
        md.push_str("Discovery inspected the expanded API with nightly rustdoc.\n\n");
    }
    if let Some(reason) = data["reason"].as_str() {
        writeln!(md, "{reason}\n")?;
    }
    if combined["file"] == "combined.patch" {
        let n = combined["goals"].as_array().unwrap().len();
        writeln!(md,"[Combined rollback](combined.patch) passed on {n} protected caller configurations. Reversal restored each original outcome. This can remove intended APIs. The combined patch is not claimed to be minimal.\n")?;
    } else if let Some(reason) = combined["reason"].as_str() {
        writeln!(md, "No combined patch was verified. {reason}\n")?;
    }
    if total("comparisons") > 0 {
        md.push_str("[Full comparison](check/report.html) · [Checked plan](plan.json)\n\n");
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
    md.push_str("\nOnly the listed callers and their recorded settings were checked. Discovery can miss clients. A partial search leaves untested selections unresolved. This directory contains private copies of both source packages.\n");
    fs::write(out.join("summary.md"), &md)?;
    fs::write(out.join("index.html"), crate::web::render(data)?)?;
    fs::write(out.join("preflight.json"), serde_json::to_vec_pretty(data)?)?;
    println!("\n{md}\n{}", out.join("index.html").display());
    Ok(())
}
