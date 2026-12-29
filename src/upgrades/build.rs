//! Isolate the chosen library as the only dependency of an empty Rust package.
//! Cargo may normalize the seed lock only within the selected package inventory.
use super::{
    axes::Graph,
    ensure,
    lock::{Lock, Package},
    Options, Result,
};
use crate::compiler::{cargo_command, execute, quoted, Scratch, Status};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    collections::BTreeSet,
    fs,
    path::{Path, PathBuf},
};

#[derive(Deserialize, Serialize, Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub struct ErrorSite {
    pub code: String,
    pub file: String,
    pub line: u64,
    pub column: u64,
    pub message: String,
}

#[derive(Serialize, Debug, Clone, PartialEq, Eq)]
pub struct Outcome {
    pub status: Status,
    pub errors: Vec<ErrorSite>,
    pub reason: Option<String>,
}

impl Outcome {
    pub fn unknown(reason: impl ToString) -> Self {
        Self {
            status: Status::Unknown,
            errors: vec![],
            reason: Some(reason.to_string().chars().take(550).collect()),
        }
    }
}

pub struct Builder<'a> {
    pub options: &'a Options,
    pub scratch: Scratch,
    pub manifest: String,
    pub client: Package,
}

fn text_field<'a>(item: &'a Value, key: &str) -> Result<&'a str> {
    item[key]
        .as_str()
        .ok_or_else(|| format!("missing Cargo field {key}").into())
}

fn short_error(path: &Path) -> String {
    fs::read_to_string(path.join("stderr"))
        .unwrap_or_default()
        .lines()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .take(4)
        .collect::<Vec<_>>()
        .join(" ")
        .replace(&path.to_string_lossy().to_string(), "<project>")
        .chars()
        .take(400)
        .collect()
}

fn check_events(log: &str, exit: i32, graph: &Graph, flags: &[String]) -> Result<Outcome> {
    let mut finished = None;
    let mut artifacts = 0;
    let mut roots = 0;
    let mut errors = BTreeSet::new();
    for line in log.lines() {
        let event: Value = serde_json::from_str(line)?;
        ensure(
            finished.is_none(),
            "unexpected message after build-finished",
        )?;
        let client = event["package_id"] == graph.client_id;
        let library = event["target"]["kind"]
            .as_array()
            .is_some_and(|k| k.iter().any(|s| s == "lib" || s == "rlib"));
        match text_field(&event, "reason")? {
            "build-finished" => {
                finished = Some(event["success"].as_bool().ok_or("invalid build-finished")?)
            }
            "compiler-artifact" if library && client => {
                let mut observed: Vec<String> = serde_json::from_value(event["features"].clone())?;
                observed.sort();
                ensure(
                    observed == flags,
                    "client artifact differs from the normal feature tree",
                )?;
                artifacts += 1;
            }
            "compiler-artifact" if library && event["package_id"] == graph.root_id => roots += 1,
            "compiler-message" if event["message"]["level"] == "error" => {
                ensure(
                    client && library,
                    "compilation error outside the selected client",
                )?;
                let msg = &event["message"];
                let Some(code) = msg["code"]["code"].as_str() else {
                    continue;
                };
                if code.len() != 5
                    || !code.starts_with('E')
                    || !code[1..].bytes().all(|b| b.is_ascii_digit())
                {
                    continue;
                }
                for span in msg["spans"].as_array().ok_or("missing diagnostic spans")? {
                    if span["is_primary"] != true {
                        continue;
                    }
                    let file = Path::new(text_field(span, "file_name")?);
                    let base = Path::new(text_field(&event, "manifest_path")?)
                        .parent()
                        .ok_or("missing package root")?;
                    let relative = if file.is_absolute() {
                        file.strip_prefix(base)
                            .map_err(|_| "diagnostic outside the client source")?
                    } else {
                        file
                    };
                    ensure(
                        relative
                            .components()
                            .all(|c| matches!(c, std::path::Component::Normal(_))),
                        "unexpected diagnostic location",
                    )?;
                    errors.insert(ErrorSite {
                        code: code.to_owned(),
                        file: relative.to_string_lossy().replace('\\', "/"),
                        line: span["line_start"].as_u64().ok_or("missing line")?,
                        column: span["column_start"].as_u64().ok_or("missing column")?,
                        message: text_field(msg, "message")?.chars().take(380).collect(),
                    });
                }
            }
            _ => {}
        }
    }
    let status = match (exit, finished, artifacts, roots, errors.is_empty()) {
        (0, Some(true), 1, 1, true) => Status::Pass,
        (101, Some(false), 0, 0, false) => Status::Fail,
        _ => {
            return Err("no complete Cargo result or no coded error in the selected library".into())
        }
    };
    Ok(Outcome {
        status,
        errors: errors.into_iter().collect(),
        reason: None,
    })
}

impl<'a> Builder<'a> {
    pub fn new(options: &'a Options, client: Package) -> Result<Self> {
        let manifest=format!(
            "[workspace]\n\n[package]\nname = \"branchline_isolate\"\nversion = \"0.0.0\"\nedition = \"2021\"\npublish = false\n\n[dependencies]\nclient = {{ package = {}, version = {}, default-features = {}, features = {} }}\n",
            quoted(&client.name),quoted(&format!("={}",client.version)),options.defaults,serde_json::to_string(&options.features)?);
        Ok(Self {
            options,
            client,
            manifest,
            scratch: Scratch::new()?,
        })
    }

    pub fn project(&self, dir: &Path, seed: &str) -> Result<()> {
        fs::create_dir_all(dir.join("src"))?;
        fs::write(dir.join("Cargo.toml"), &self.manifest)?;
        fs::write(dir.join("Cargo.lock"), seed)?;
        fs::write(dir.join("src/lib.rs"), b"")?;
        Ok(())
    }

    fn invoke(
        &self,
        dir: &Path,
        target: &Path,
        args: &[&str],
        platform: bool,
    ) -> Result<(i32, String)> {
        let mut command = cargo_command(self.options.online, target);
        command.args(args);
        if platform {
            if let Some(triple) = &self.options.target {
                command.args(["--target", triple]);
            }
        }
        let exit = execute(&mut command, dir, self.options.timeout)?.ok_or("Cargo timed out")?;
        let log = fs::read_to_string(dir.join("stdout"))?;
        if exit != 0 && (args[0] != "check" || exit != 101) {
            return Err(format!("cargo {} returned {exit}. {}", args[0], short_error(dir)).into());
        }
        Ok((exit, log))
    }

    pub fn graph(&self, label: &str, seed: &str, frozen: bool) -> Result<Graph> {
        let dir = self.scratch.0.join(label);
        self.project(&dir, seed)?;
        let mut args = vec!["metadata", "--format-version", "1"];
        if frozen {
            args.push("--locked");
        }
        let (_, json) = self.invoke(&dir, &dir.join("target"), &args, false)?;
        let data: Value = serde_json::from_str(&json)?;
        let lock = Lock::read(&dir.join("Cargo.lock"))?;
        Graph::read(&data, lock, &self.client)
    }

    pub fn project_endpoint(&self, label: &str, input: &Lock) -> Result<Graph> {
        let graph = self.graph(label, &input.text, false)?;
        ensure(
            graph
                .lock
                .packages
                .keys()
                .all(|p| input.packages.contains_key(p)),
            "projection selected a version or checksum absent from the source lockfile",
        )?;
        Ok(graph)
    }

    fn client_features(&self, dir: &Path) -> Result<Vec<String>> {
        let (_, tree) = self.invoke(
            dir,
            &dir.join("target"),
            &[
                "tree",
                "--locked",
                "--depth",
                "1",
                "--edges",
                "normal",
                "--prefix",
                "depth",
                "--format",
                "{p}\t{f}|",
            ],
            true,
        )?;
        let mut units = tree.lines().skip(1);
        let line = units.next().ok_or("no active client in cargo tree")?;
        let marker = format!("1{} v{}\t", self.client.name, self.client.version);
        let selected = line
            .strip_prefix(&marker)
            .and_then(|s| s.strip_suffix('|'))
            .ok_or("unexpected client in cargo tree")?;
        ensure(units.next().is_none(), "ambiguous client unit")?;
        let mut flags: Vec<_> = selected
            .split(',')
            .filter(|f| !f.is_empty())
            .map(str::to_string)
            .collect();
        flags.sort();
        ensure(
            self.options.features.iter().all(|f| flags.contains(f)),
            "requested client flag is absent",
        )?;
        Ok(flags)
    }

    pub fn check(
        &self,
        label: &str,
        seed: &str,
        expected: &BTreeSet<Package>,
        target: &Path,
        frozen: bool,
    ) -> Result<(Outcome, Lock, Vec<String>)> {
        let graph = self.graph(label, seed, frozen)?;
        ensure(
            graph.lock.packages.keys().eq(expected.iter()),
            "Cargo changed the proposed package inventory",
        )?;
        let dir = self.scratch.0.join(label);
        let flags = self.client_features(&dir)?;
        let (exit, log) = self.invoke(
            &dir,
            target,
            &["check", "--locked", "--lib", "--message-format=json"],
            true,
        )?;
        let errors = fs::read_to_string(dir.join("stderr"))?;
        ensure(
            !errors.contains("internal compiler error")
                && !errors.contains("signal:")
                && !errors.contains("could not execute process"),
            "abnormal compiler termination",
        )?;
        let result = check_events(&log, exit, &graph, &flags)
            .map_err(|e| format!("{e}. {}", short_error(&dir)))?;
        ensure(
            fs::read_to_string(dir.join("Cargo.toml"))? == self.manifest
                && fs::read(dir.join("src/lib.rs"))?.is_empty()
                && fs::read_to_string(dir.join("Cargo.lock"))? == graph.lock.text,
            "project changed during compilation",
        )?;
        Ok((result, graph.lock, flags))
    }

    pub fn target(&self) -> PathBuf {
        self.scratch.0.join("target")
    }
}
