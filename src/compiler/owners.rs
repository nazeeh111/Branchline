//! Select exactly the normal client library for a project trace. The generated
//! check root is empty. Never substitute the driver for a build script,
//! procedural macro, the proposed dependency or an ordinary witness replay.
use super::graph::key_ok as hash;
use crate::Result;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    collections::BTreeMap,
    env, fs,
    path::{Path, PathBuf},
    process::Command,
};

pub(crate) const REQUEST: &str = "BRANCHLINE_PROJECT_REQUEST";
const MAX_OWNERS: usize = 8192;

#[derive(Debug, Deserialize, Serialize)]
pub(crate) struct Library {
    name: String,
    source: PathBuf,
    api: String,
}

pub(crate) fn library(package: &Value, dependency: &Value) -> Option<Library> {
    let mut targets = package["targets"]
        .as_array()?
        .iter()
        .filter(|target| matches!(target["kind"][0].as_str(), Some("lib" | "rlib")));
    let target = targets.next()?;
    if targets.next().is_some() {
        return None;
    }
    Some(Library {
        name: target["name"].as_str()?.to_owned(),
        source: PathBuf::from(target["src_path"].as_str()?)
            .canonicalize()
            .ok()?,
        api: dependency["name"].as_str()?.to_owned(),
    })
}

#[derive(Serialize, Deserialize)]
pub(super) struct Request {
    pub unit: Library,
    pub manifest: PathBuf,
    pub destination: PathBuf,
    pub cache: PathBuf,
    pub driver: PathBuf,
    pub profile: Option<PathBuf>,
}

#[derive(Serialize, Deserialize)]
struct Invocation {
    features: Vec<String>,
    dependency: PathBuf,
    name: String,
}

impl Request {
    pub(super) fn install(&self, cmd: &mut Command, target: PathBuf) -> Result<()> {
        let path = self.destination.join("project-request.json");
        fs::create_dir_all(&self.cache)?;
        if let Some(p) = &self.profile {
            fs::create_dir_all(p)?;
            fs::write(self.destination.join("owner-profile"), b"1")?;
        }
        fs::write(self.destination.join("project-owners"), b"1")?;
        fs::write(self.destination.join("trace-queries"), b"1")?;
        fs::write(&path, serde_json::to_vec(self)?)?;
        cmd.env(REQUEST, path)
            .env("RUSTC_WRAPPER", env::current_exe()?)
            .env("CARGO_TARGET_DIR", &target)
            .env("CARGO_BUILD_BUILD_DIR", target)
            .env("CARGO_INCREMENTAL", "0");
        Ok(())
    }

    fn command(&self) -> Result<Command> {
        let mut argv = env::args_os().skip(1);
        let rustc = argv.next().ok_or("Cargo did not supply rustc")?;
        let args = argv.collect::<Vec<_>>();
        let matches = env::var_os("CARGO_MANIFEST_DIR").as_deref()
            == Some(self.manifest.as_os_str())
            && args
                .windows(2)
                .any(|v| v[0] == "--crate-name" && v[1].to_str() == Some(&self.unit.name))
            && args
                .windows(2)
                .any(|v| v[0] == "--crate-type" && (v[1] == "lib" || v[1] == "rlib"))
            && args.iter().any(|a| {
                Path::new(a).extension().is_some_and(|e| e == "rs")
                    && Path::new(a).canonicalize().ok().as_ref() == Some(&self.unit.source)
            });
        if !matches {
            let mut cmd = Command::new(rustc);
            cmd.args(args);
            return Ok(cmd);
        }
        let mut command = Command::new(&self.driver);
        let mut identity = false;
        let mut metadata_only = false;
        let mut features = Vec::new();
        let mut dependency = None;
        let api = format!("{}=", self.unit.api);
        for (i, a) in args.iter().enumerate() {
            let text = a.to_str().ok_or("non-Unicode compiler arguments")?;
            let before = i.checked_sub(1).and_then(|k| args[k].to_str());
            if text.starts_with('@')
                || text.starts_with("--sysroot")
                || text.starts_with("-Cincremental=")
                || (before == Some("-C") && text.starts_with("incremental="))
                || text.starts_with("-Z")
                || text == "-o"
                || text == "--emit"
                || (text.starts_with("--emit=") && text != "--emit=dep-info,metadata")
            {
                return Err("unsupported project compiler arguments".into());
            }
            metadata_only |= text == "--emit=dep-info,metadata";
            if before == Some("--cfg") {
                if let Some(f) = text.strip_prefix("feature=") {
                    features.push(serde_json::from_str::<String>(f)?);
                }
            }
            if before == Some("--extern") {
                if let Some(path) = text.strip_prefix(&api) {
                    if dependency
                        .replace(Path::new(path).canonicalize()?)
                        .is_some()
                    {
                        return Err("ambiguous API on the client command line".into());
                    }
                }
            }
            if before == Some("-C") && text.starts_with("metadata=") {
                if identity {
                    return Err("multiple client identifiers".into());
                }
                identity = true;
                command.arg("metadata=branchline_observed_client");
            } else {
                command.arg(a);
            }
        }
        if !identity || !metadata_only {
            return Err("expected a Cargo metadata-only library".into());
        }
        features.sort();
        let receipt = Invocation {
            features,
            dependency: dependency.ok_or("client has no extern for proposed package")?,
            name: self.unit.name.clone(),
        };
        let stream = fs::File::create_new(self.destination.join("project-call.json"))?;
        serde_json::to_writer(stream, &receipt)?;
        command
            .env("BRANCHLINE_QUERY_DIR", &self.destination)
            .arg("-C")
            .arg(format!("incremental={}", self.cache.display()));
        if let Some(profile) = &self.profile {
            command
                .arg(format!("-Zself-profile={}", profile.display()))
                .arg("-Zself-profile-events=query-provider,query-keys,incr-cache-load");
        }
        Ok(command)
    }
}

pub(super) fn wrapper(file: PathBuf) -> Result<Option<i32>> {
    let mut cmd = serde_json::from_slice::<Request>(&fs::read(file)?)?.command()?;
    cmd.env_remove(REQUEST).env_remove(super::REQUEST);
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        Err(cmd.exec().into())
    }
    #[cfg(not(unix))]
    {
        Ok(Some(cmd.status()?.code().unwrap_or(2)))
    }
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq, Default)]
#[serde(deny_unknown_fields)]
pub struct Summary {
    pub functions: usize,
    pub expanded: usize,
    pub other_bodies: usize,
    pub truncated: usize,
    pub computed: usize,
    pub loaded: usize,
    pub green_recomputed: usize,
    pub borrowck_computed: usize,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Unit {
    pub name: String,
    pub features: Vec<String>,
    pub dependency: String,
    pub lane: usize,
    pub summary: Option<Summary>,
}

#[derive(Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Function {
    pub kind: String,
    pub name: String,
    pub file: String,
    pub line: usize,
    pub column: usize,
    pub typeck: String,
    pub borrowck: String,
    pub color: String,
    pub loaded: bool,
    pub borrowck_color: String,
}

pub fn parse(text: &str) -> Result<(Summary, BTreeMap<String, Function>)> {
    let mut lines = text.lines();
    if lines.next() != Some("branchline-owners-v1") || !text.ends_with('\n') {
        return Err("incorrect or truncated function evidence".into());
    }
    let mut stats = Summary::default();
    let mut records = BTreeMap::new();
    let mut done = false;
    let valid = |color: &str| matches!(color, "red" | "green" | "unmarked");
    for line in lines {
        if done {
            return Err("trailing function evidence".into());
        }
        let c: Vec<_> = line.split('\t').collect();
        if c.len() == 5 && c[0] == "T" {
            stats.functions = c[1].parse()?;
            stats.expanded = c[2].parse()?;
            stats.other_bodies = c[3].parse()?;
            stats.truncated = c[4].parse()?;
            done = true;
            continue;
        }
        if c.len() != 15
            || c[0] != "O"
            || records.len() >= MAX_OWNERS
            || !hash(c[1])
            || !matches!(c[2], "fn" | "method")
            || c[3].is_empty()
            || c[3].len() > 4096
            || c[4].contains('/')
            || c[4].len() > 4096
            || !hash(c[7])
            || !hash(c[8])
            || !matches!((c[9], c[11]), ("0", "1") | ("1", "0"))
            || !valid(c[10])
            || (c[11] == "1" && c[10] != "green")
            || c[12] != "1"
            || !valid(c[13])
            || c[14] != "0"
        {
            return Err("inconsistent compiler owner evidence".into());
        }
        let f = Function {
            kind: c[2].into(),
            name: c[3].into(),
            file: c[4].into(),
            line: c[5].parse()?,
            column: c[6].parse()?,
            typeck: c[7].into(),
            borrowck: c[8].into(),
            color: c[10].into(),
            loaded: c[11] == "1",
            borrowck_color: c[13].into(),
        };
        stats.computed += usize::from(!f.loaded);
        stats.loaded += usize::from(f.loaded);
        stats.green_recomputed += usize::from(!f.loaded && f.color == "green");
        stats.borrowck_computed += 1;
        if f.line == 0 || f.column == 0 || records.insert(c[1].to_owned(), f).is_some() {
            return Err("invalid or repeated compiler owner".into());
        }
    }
    if !done
        || stats.functions != records.len()
        || (stats.truncated > 0 && records.len() != MAX_OWNERS)
    {
        return Err("incomplete function evidence".into());
    }
    Ok((stats, records))
}

pub(super) fn capture(
    dir: &Path,
    output: &Path,
    api: &Path,
    run: &super::Run,
    lane: usize,
) -> Result<Unit> {
    let call: Invocation = serde_json::from_slice(&fs::read(dir.join("project-call.json"))?)?;
    let selected = run
        .feature_closure
        .as_ref()
        .ok_or("missing declared client features")?;
    let mut resolved = selected.resolved.clone();
    resolved.sort();
    if call.features != resolved {
        return Err("actual rustc features differ from Cargo metadata".into());
    }
    let saw_api = fs::read_to_string(dir.join("stdout"))?.lines().any(|line| {
        let Ok(entry) = serde_json::from_str::<Value>(line) else {
            return false;
        };
        entry["reason"] == "compiler-artifact"
            && super::same_manifest(&entry, api)
            && super::library(&entry)
            && entry["filenames"].as_array().is_some_and(|files| {
                files.iter().any(|p| {
                    p.as_str()
                        .and_then(|s| Path::new(s).canonicalize().ok())
                        .as_ref()
                        == Some(&call.dependency)
                })
            })
    });
    if !saw_api {
        return Err("the extern file was not emitted for the proposed API".into());
    }
    let source = dir.join("owners.tsv");
    let summary = if run.status == super::Status::Pass {
        let raw = fs::read_to_string(source)?;
        let (stats, _) = parse(&raw)?;
        let folder = output.join("project-owners");
        fs::create_dir_all(&folder)?;
        std::io::Write::write_all(
            &mut fs::File::create_new(folder.join(format!("{}.tsv", run.id)))?,
            raw.as_bytes(),
        )?;
        if dir.join("owner-profile").is_file() {
            let profile = output.join("profiles").join(run.id.to_string());
            let map = fs::read_to_string(dir.join("owner-profile.tsv"))?;
            if map.len() > 32 * 1024 * 1024 || map.lines().count() != stats.functions {
                return Err("incomplete self-profile key index".into());
            }
            std::io::Write::write_all(
                &mut fs::File::create_new(profile.join("owner-keys.tsv"))?,
                map.as_bytes(),
            )?;
        }
        Some(stats)
    } else {
        if source.exists() {
            return Err("owner evidence supplied for a failed project".into());
        }
        None
    };
    Ok(Unit {
        name: call.name,
        features: call.features,
        dependency: call
            .dependency
            .file_name()
            .and_then(|f| f.to_str())
            .ok_or("missing dependency file")?
            .into(),
        lane,
        summary,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    const H: &str = "0000000000000000-1111111111111111";
    #[test]
    fn rejects_conflicting_loads_and_partial_function_tables() {
        let row = format!("O\t{H}\tfn\tread\tlib.rs\t3\t9\t{H}\t{H}\t0\tgreen\t1\t1\tred\t0");
        let data = format!("branchline-owners-v1\n{row}\nT\t1\t3\t4\t0\n");
        let (stats, values) = parse(&data).unwrap();
        assert_eq!(stats.loaded, 1);
        // rustc does not pad either hexadecimal half of a fingerprint.
        assert!(parse(&data.replace(H, "a-b")).is_ok());
        assert!(parse(&data.replace(H, "-b")).is_err());
        assert!(parse(&data.replace(H, "00000000000000000-b")).is_err());
        assert_eq!(values[H].name, "read");
        for bad in [
            data.replace("\tgreen\t", "\tred\t"),
            data.replace("\t0\tgreen\t", "\t1\tgreen\t"),
            data.replace("T\t1\t", "T\t2\t"),
            data.replace("T\t", &format!("{row}\nT\t")),
            data.trim_end().into(),
            data.replace("lib.rs", "/private/lib.rs"),
        ] {
            assert!(parse(&bad).is_err());
        }
    }
}
