//! The browser is a read-only consumer of the same decision table as the CLI.
//! Do not interpolate human or compiler text into HTML or executable JavaScript.
use crate::Result;
use serde_json::Value;
use std::{fs, io::Write, path::Path};

pub fn render(report: &Value) -> Result<String> {
    if report["schema"] != "branchline/1" {
        return Err("unsupported report format".into());
    }
    let data = serde_json::to_string(report)?
        .replace('<', "\\u003c")
        .replace('>', "\\u003e")
        .replace('&', "\\u0026");
    // Insert data last so report text cannot be interpreted as a template token.
    Ok(include_str!("web/report.html")
        .replace("__STYLES__", include_str!("web/report.css"))
        .replace("__FONT__", include_str!("web/dm-sans.woff.b64").trim())
        .replace("__LICENSE__", include_str!("web/OFL.txt"))
        .replace("__SCRIPT__", include_str!("web/report.js"))
        .replace("__REPORT__", &data))
}

pub fn from_saved(path: &Path, out: &Path) -> Result<()> {
    let file = if path.is_dir() {
        path.join("report.json")
    } else {
        path.to_path_buf()
    };
    let data: Value = serde_json::from_slice(&fs::read(file)?)?;
    let html = render(&data)?;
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
        let page = render(&data).unwrap();
        let encoded = page
            .split("id=\"data\">")
            .nth(1)
            .unwrap()
            .split("</script>")
            .next()
            .unwrap();
        assert!(!encoded.contains('<'));
        assert_eq!(serde_json::from_str::<Value>(encoded).unwrap(), data);
        assert_eq!(page.matches("</script>").count(), 2);
        assert!(!page.contains(".innerHTML"));
    }
}
