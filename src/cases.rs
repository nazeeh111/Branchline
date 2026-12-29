//! Small, self-contained Cargo witness exports from the pinned registry studies.
//! No compiler invocation, checkout, network access or third-party code at export.
use crate::{model::valid_name, output::Lease, Result};
use serde::{Deserialize, Serialize};
use std::{fmt::Write as _, fs, path::Path};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Catalog {
    schema: String,
    cases: Vec<Case>,
    blocks: Vec<String>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Case {
    id: String,
    client: String,
    version: String,
    compiler: String,
    target: String,
    kind: String,
    releases: Vec<String>,
    projects: Vec<Project>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Project {
    name: String,
    #[serde(skip_serializing)]
    manifest: String,
    #[serde(skip_serializing)]
    lock: Vec<usize>,
    diagnostic: Option<Location>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Location {
    code: String,
    file: String,
    line: usize,
    column: usize,
}

fn library() -> Result<Catalog> {
    let lib: Catalog = serde_json::from_str(include_str!("cases.json"))?;
    if lib.schema != "branchline-examples/1" {
        return Err("unsupported built-in case catalog".into());
    }
    Ok(lib)
}

impl Case {
    fn commands(&self) -> Result<String> {
        let mut text=format!("# {} {}\n\nThese projects use only published crates. The Rust source in each is empty. The original checks used Rust {} on x86-64 Linux. Cargo can download packages and execute their build scripts. Review the inputs first.\n\n",self.client,self.version,self.compiler);
        match self.kind.as_str() {
            "interaction"=> writeln!(text,"The first position selects `serde_with` 3.6.0 or 3.6.1. The second selects `url` 2.5.7 or 2.5.8. Only the joint update failed. All four use the same manifest and 126 other locked packages.\n")?,
            "control"=>writeln!(text,"This is the February 2024 control. Both sides compiled because `url` still supplied the derive feature. Compare the January 2026 `bombay` case.\n")?,
            "publication"=>writeln!(text,"The two lockfiles use the original registry trees immediately before and after publication. The manifest is identical on both sides. An explicit feature request restores compilation for this example.\n")?,
            "indexed"=>writeln!(text,"This pair uses the study's later locked dependencies. It tests compatibility of the selected versions. It does not establish what Cargo selected on release day.\n")?,
            _=>return Err("unknown case category".into()),
        }
        if let Some(p) = self.projects.iter().find(|p| p.name == "successor") {
            let version = p
                .manifest
                .lines()
                .find_map(|s| s.strip_prefix(&format!("{}=", self.client)))
                .ok_or("missing upgraded client")?
                .trim_matches('"')
                .trim_start_matches('=');
            writeln!(text,"The `successor` project adopts {} {} with the upgraded dependency. It checks the published migration.\n",self.client,version)?;
        } else if let Some(p) = self.projects.iter().find(|p| p.name == "restored") {
            let request = p
                .manifest
                .lines()
                .find(|s| s.contains("features") && s.contains('='))
                .ok_or("missing feature request")?;
            writeln!(text,"The `restored` project adds the following request. Each `without-` project omits one necessary feature.\n\n```toml\n{request}\n```\n")?;
        }
        writeln!(
            text,
            "Compared {}.\n",
            self.releases
                .iter()
                .map(|s| format!("`{s}`"))
                .collect::<Vec<_>>()
                .join(", ")
        )?;
        writeln!(text,"Run each command separately from this folder. Once the packages are cached, add `--offline`.\n\n```sh\nrustup toolchain install {} --profile minimal",self.compiler)?;
        for p in &self.projects {
            if let Some(d) = &p.diagnostic {
                writeln!(
                    text,
                    "# Expected failure with {} at {} line {}, column {}",
                    d.code, d.file, d.line, d.column
                )?;
            } else {
                writeln!(text, "# Expected to compile")?;
            }
            let target = if self.target == "host" {
                String::new()
            } else {
                format!(" --target {}", self.target)
            };
            writeln!(
                text,
                "cargo +{} check --locked --lib --manifest-path {}/Cargo.toml{target}",
                self.compiler, p.name
            )?;
        }
        writeln!(text,"```\n\nThe checks cover the library on the supplied inputs. Linking, tests and runtime behavior are outside the experiment.")?;
        Ok(text)
    }

    fn export(&self, blocks: &[String], out: &Path) -> Result<()> {
        let _lease = Lease::acquire(out)?;
        let guide = self.commands()?;
        for p in &self.projects {
            if !valid_name(&p.name) || p.lock.is_empty() {
                return Err("invalid built-in project".into());
            }
            let lock = p
                .lock
                .iter()
                .map(|&id| {
                    blocks
                        .get(id)
                        .map(String::as_str)
                        .ok_or("missing locked package")
                })
                .collect::<std::result::Result<Vec<_>, _>>()?
                .join("[[package]]");
            let dir = out.join(&p.name);
            fs::create_dir(&dir)?;
            fs::create_dir(dir.join("src"))?;
            fs::write(dir.join("src/lib.rs"), "")?;
            fs::write(dir.join("Cargo.toml"), &p.manifest)?;
            fs::write(dir.join("Cargo.lock"), lock)?;
        }
        fs::write(out.join("case.json"), serde_json::to_vec_pretty(self)?)?;
        fs::write(out.join("README.md"), guide)?;
        Ok(())
    }
}

pub fn run(args: &[String]) -> Result<i32> {
    let catalog = library()?;
    match args {
        [] => {
            println!("Case                           Rust     Observed releases");
            for case in &catalog.cases {
                println!(
                    "{:<30} {:<8} {}",
                    case.id,
                    case.compiler,
                    case.releases.join(", ")
                );
            }
            println!("Export a case with `branchline reproduce CASE --out DIR`.");
        }
        [arg] if arg == "--json" => println!("{}", serde_json::to_string_pretty(&catalog.cases)?),
        [flag, path] if flag == "--html" => {
            let mut catalog_data = serde_json::to_value(&catalog.cases)?;
            for (case, record) in catalog.cases.iter().zip(
                catalog_data
                    .as_array_mut()
                    .ok_or("missing built-in cases")?,
            ) {
                let projects = record["projects"]
                    .as_array_mut()
                    .ok_or("missing projects")?;
                for (p, entry) in case.projects.iter().zip(projects) {
                    entry["manifest"] = serde_json::Value::String(p.manifest.clone());
                }
            }
            crate::web::reproductions(&catalog_data, Path::new(path))?;
        }
        [id, flag, dir] if flag == "--out" => {
            let example =
                catalog.cases.iter().find(|c| c.id == *id).ok_or(
                    "unknown case. Run `branchline reproduce` to list the built-in examples",
                )?;
            let out = Path::new(dir);
            example.export(&catalog.blocks, out)?;
            println!(
                "Exported {} Cargo projects. See {}",
                example.projects.len(),
                out.join("README.md").display()
            );
        }
        _ => {
            return Err(
                "expected `reproduce [--json | --html FILE]` or `reproduce CASE --out DIR`".into(),
            )
        }
    }
    Ok(0)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn minimal_root_and_rejected_overwrite() {
        let scratch = crate::compiler::Scratch::new().unwrap();
        let data = library().unwrap();
        assert_eq!(data.cases.len(), 13);
        let mut projects = 0;
        for c in &data.cases {
            let dir = scratch.0.join(&c.id);
            c.export(&data.blocks, &dir).unwrap();
            assert!(c.export(&data.blocks, &dir).is_err());
            let mut common = None;
            for p in &c.projects {
                let folder = dir.join(&p.name);
                let manifest = fs::read_to_string(folder.join("Cargo.toml")).unwrap();
                assert!(
                    !manifest.contains("[patch")
                        && !manifest.contains("path")
                        && !manifest.contains("git =")
                );
                assert_eq!(fs::metadata(folder.join("src/lib.rs")).unwrap().len(), 0);
                if p.name.starts_with("before") || p.name.starts_with("after") {
                    assert_eq!(common.get_or_insert(manifest.clone()), &manifest);
                }
                projects += 1;
            }
        }
        assert_eq!(projects, 43)
    }
}
