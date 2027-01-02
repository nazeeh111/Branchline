//! The browser is a read-only consumer of the same decision table as the CLI.
//! Do not interpolate human or compiler text into HTML or executable JavaScript.
use crate::Result;
use serde_json::Value;
use std::{fs, io::Write, path::Path};

fn diagnosis(report: &Value) -> Result<String> {
    // JS numbers lose low-order bits above 2^53. Keep large masks and
    // cardinalities exact in the viewer without changing the JSON API.
    fn exact(v: &mut Value) {
        match v {
            Value::Number(n) if n.as_u64().is_some_and(|x| x > 9_007_199_254_740_991) => {
                *v = Value::String(n.to_string())
            }
            Value::Object(m) => m.values_mut().for_each(exact),
            Value::Array(vs) => vs.iter_mut().for_each(exact),
            _ => {}
        }
    }
    let mut data = report.clone();
    exact(&mut data);
    page(
        &data,
        include_str!("web/diagnose.html"),
        include_str!("web/diagnose.css"),
        &include_str!("web/diagnose.js").replace(
            "__REPLAY_ENV__",
            &serde_json::to_string(crate::upgrades::REPLAY_ENV)?,
        ),
    )
}

pub fn render(report: &Value) -> Result<String> {
    if report["schema"] == "branchline-dispatch/1" {
        return page(
            report,
            include_str!("web/dispatch.html"),
            concat!(
                include_str!("web/preflight.css"),
                include_str!("web/dispatch.css")
            ),
            include_str!("web/dispatch.js"),
        );
    }
    if report["schema"] == "branchline-preflight/1" {
        return page(
            report,
            include_str!("web/preflight.html"),
            include_str!("web/preflight.css"),
            include_str!("web/preflight.js"),
        );
    }
    if report["schema"] == "branchline-isolate/1" {
        return page(
            report,
            include_str!("web/isolate.html"),
            include_str!("web/isolate.css"),
            include_str!("web/isolate.js"),
        );
    }
    if report["schema"] == "branchline-diagnose/1" {
        return diagnosis(report);
    }
    if report["schema"] != "branchline/1" {
        return Err("unsupported report format".into());
    }
    page(
        report,
        include_str!("web/report.html"),
        "",
        include_str!("web/report.js"),
    )
}

fn page(report: &Value, template: &str, styles: &str, script: &str) -> Result<String> {
    let data = serde_json::to_string(report)?
        .replace('<', "\\u003c")
        .replace('>', "\\u003e")
        .replace('&', "\\u0026");
    // Insert data last so report text cannot be interpreted as a template token.
    Ok(template
        .replace("__STYLES__", include_str!("web/report.css"))
        .replace("__EXTRA_CSS__", styles)
        .replace("__FONT__", include_str!("web/dm-sans.woff.b64").trim())
        .replace("__LICENSE__", include_str!("web/OFL.txt"))
        .replace("__SCRIPT__", script)
        .replace("__REPORT__", &data))
}

pub fn from_saved(path: &Path, out: &Path) -> Result<()> {
    let file = if path.is_dir() {
        let primary = path.join("report.json");
        if !primary.exists() && path.join("dispatch.json").is_file() {
            path.join("dispatch.json")
        } else if !primary.exists() && path.join("preflight.json").is_file() {
            path.join("preflight.json")
        } else if !primary.exists() && path.join("diagnosis.json").is_file() {
            path.join("diagnosis.json")
        } else {
            primary
        }
    } else {
        path.to_path_buf()
    };
    let data: Value = serde_json::from_slice(&fs::read(file)?)?;
    save(&render(&data)?, out)
}

fn trace_page(data: &Value) -> Result<String> {
    page(
        data,
        include_str!("web/trace.html"),
        include_str!("web/trace.css"),
        include_str!("web/trace.js"),
    )
}

pub fn trace(data: &Value, out: &Path) -> Result<()> {
    save(&trace_page(data)?, out)
}

pub fn owners(data: &Value, out: &Path) -> Result<()> {
    if data["schema"] != "branchline-owners/1" {
        return Err("expected complete project observations".into());
    }
    let html = page(
        data,
        include_str!("web/owners.html"),
        include_str!("web/owners.css"),
        include_str!("web/owners.js"),
    )?;
    save(&html, out)
}

pub(crate) fn reproductions(data: &Value, out: &Path) -> Result<()> {
    save(
        &page(
            data,
            include_str!("web/reproductions.html"),
            include_str!("web/reproductions.css"),
            include_str!("web/reproductions.js"),
        )?,
        out,
    )
}

fn save(html: &str, out: &Path) -> Result<()> {
    let mut output = fs::OpenOptions::new()
        .create_new(true)
        .write(true)
        .open(out)?;
    output.write_all(html.as_bytes())?;
    println!("{}", out.display());
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn inert_json_with_markup_and_placeholder_tokens() {
        let data = serde_json::json!({"schema":"branchline/1","detail":"</script><b>&__FONT__"});
        let mut edit = data.clone();
        edit["schema"] = "branchline-isolate/1".into();
        for (page, expected) in [
            (render(&data).unwrap(), &data),
            (trace_page(&data).unwrap(), &data),
            (render(&edit).unwrap(), &edit),
        ] {
            let encoded = page
                .split("id=\"data\">")
                .nth(1)
                .unwrap()
                .split("</script>")
                .next()
                .unwrap();
            assert!(!encoded.contains('<'));
            assert_eq!(serde_json::from_str::<Value>(encoded).unwrap(), *expected);
            assert_eq!(page.matches("</script>").count(), 2);
            assert!(!page.contains(".innerHTML"));
        }
    }
}
