//! A Cargo workspace wrapper. It selects one rustc item per distinct live body.
//! Probes such as rustc -vV are passed through without instrumentation.
mod depinfo;
mod dispatch;
pub mod graph;
pub mod native;
pub mod owners;
mod refine;
use crate::{model::Family, Result};
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeMap,
    env, fs,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

const SUBJECT: &str = "branchline_subject";
const REQUEST: &str = "BRANCHLINE_COMPILER_REQUEST";

#[derive(Serialize, Deserialize)]
struct Request {
    #[serde(default)]
    inputs: bool,
    selected: Vec<usize>,
    family_cache: bool,
    driver: Option<PathBuf>,
    profile: Option<PathBuf>,
    lane: Option<PathBuf>,
    package: PathBuf,
    receipt: PathBuf,
    source: PathBuf,
}

pub fn wrapper() -> Result<Option<i32>> {
    if let Some(path) = env::var_os(owners::REQUEST) {
        return owners::wrapper(path.into());
    }
    let Some(path) = env::var_os(REQUEST) else {
        return Ok(None);
    };
    let mut args = env::args_os().skip(1);
    let compiler = args.next().ok_or("wrapper missing compiler")?;
    let args = args.collect::<Vec<_>>();
    let req: Request = serde_json::from_slice(&fs::read(path)?)?;
    let subject = args
        .windows(2)
        .any(|a| a[0] == "--crate-name" && a[1] == SUBJECT)
        && env::var_os("CARGO_MANIFEST_DIR").as_deref().map(Path::new)
            == req.source.parent().and_then(Path::parent);
    let mut cmd = match (&req.driver, subject) {
        (Some(driver), true) => {
            let mut driver = Command::new(driver);
            driver.env(
                "BRANCHLINE_QUERY_DIR",
                req.receipt.parent().ok_or("no query directory")?,
            );
            driver
        }
        _ => Command::new(compiler),
    };
    cmd.env_remove(REQUEST);
    // A leaf may adopt a stable logical identity only in this private, check-only
    // target tree. No ordinary Cargo build, artifact consumer or dependency graph
    // with a second external crate ever sees the rewritten metadata.
    let leaf = env::var_os("CARGO_MANIFEST_DIR").as_deref().map(Path::new)
        == Some(req.package.as_path())
        && args
            .windows(2)
            .any(|a| a[0] == "--crate-type" && (a[1] == "lib" || a[1] == "rlib"))
        && !args
            .iter()
            .any(|a| a.to_string_lossy().starts_with("--extern"))
        && args.iter().any(|a| a == "--emit=dep-info,metadata");
    if leaf && req.inputs && !subject {
        let driver = req
            .driver
            .as_ref()
            .ok_or("missing input observation driver")?;
        let log = req.receipt.with_file_name("source-inputs.tsv");
        cmd = Command::new(driver);
        cmd.env_remove(REQUEST)
            .env_remove("BRANCHLINE_QUERY_DIR")
            .env("BRANCHLINE_INPUT_ROOT", &req.package)
            .env("BRANCHLINE_INPUT_LOG", log);
    }
    let mut rewrote = false;
    for (i, arg) in args.iter().enumerate() {
        let input = arg.to_string_lossy();
        let value = if subject {
            "branchline_query_root"
        } else {
            "branchline_leaf"
        };
        if req.lane.is_some()
            && (leaf || subject)
            && i > 0
            && args[i - 1] == "-C"
            && input.starts_with("metadata=")
        {
            cmd.arg(format!("metadata={value}"));
            rewrote = true;
        } else if req.lane.is_some() && (leaf || subject) && input.starts_with("-Cmetadata=") {
            cmd.arg(format!("-Cmetadata={value}"));
            rewrote = true;
        } else {
            cmd.arg(arg);
        }
    }
    if leaf && rewrote {
        if let Some(profile) = &req.profile {
            fs::write(
                profile.join("leaf.json"),
                br#"{"identity":"branchline_leaf"}"#,
            )?;
        }
    }
    if subject {
        // A wrapper must only change the compiler call for the generated root.
        if !args.iter().any(|a| {
            let p = Path::new(a);
            p.extension().is_some_and(|e| e == "rs")
                && p.canonicalize().ok().as_ref() == Some(&req.source)
        }) {
            return Err("compiler root does not match the query carrier".into());
        }
        if req.profile.is_none() && req.lane.is_none() && req.driver.is_none() {
            if let Some(call) = refine::Invocation::capture(&cmd, &args) {
                fs::write(
                    req.receipt.with_file_name("compiler.json"),
                    serde_json::to_vec(&call)?,
                )?;
            }
        }
        cmd.args(["--check-cfg", "cfg(branchline_query, values(any()))"]);
        if !req.family_cache {
            for id in &req.selected {
                cmd.arg("--cfg").arg(format!("branchline_query=\"q{id}\""));
            }
        } else if req.lane.is_none() {
            return Err("family cache requires a private compiler directory".into());
        }
        if let Some(lane) = &req.lane {
            // rustc tracks the working directory. Give the generated root
            // a persistent location while leaving Cargo's output paths alone.
            let input = lane.join("src/lib.rs");
            let bytes = fs::read(&req.source)?;
            if input.exists() {
                if fs::read(&input)? != bytes {
                    if !req.family_cache {
                        return Err("carrier changed within a lane".into());
                    }
                    // The coordinator serializes compiler processes in this
                    // private directory. Publish a complete new source file
                    // and let rustc revalidate the changed owner set.
                    let next = lane.join("src/next.rs");
                    fs::write(&next, bytes)?;
                    fs::rename(next, &input)?;
                }
            } else {
                fs::create_dir_all(lane.join("src"))?;
                fs::write(&input, bytes)?;
            }
            cmd.current_dir(lane)
                .env("PWD", lane)
                .arg("-C")
                .arg(format!("incremental={}", lane.join("cache").display()));
        }
        if let Some(profile) = &req.profile {
            let interesting: Vec<_> = args
                .iter()
                .map(|s| s.to_string_lossy())
                .filter(|s| {
                    s.starts_with("metadata=")
                        || s.starts_with("extra-filename=")
                        || s.starts_with("incremental=")
                        || s.starts_with("api=")
                })
                .map(|s| s.into_owned())
                .collect();
            fs::write(
                profile.join("inputs.json"),
                serde_json::to_vec_pretty(
                    &serde_json::json!({"cargo":interesting,"normalized":rewrote}),
                )?,
            )?;
            cmd.arg(format!("-Zself-profile={}", profile.display()))
                .arg(
                "-Zself-profile-events=query-provider,query-keys,incr-cache-load,query-cache-hit",
            );
        }
        let file = fs::OpenOptions::new()
            .create_new(true)
            .write(true)
            .open(req.receipt)?;
        serde_json::to_writer(file, &req.selected)?;
    }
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

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    Pass,
    Fail,
    Unknown,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct Diagnostic {
    pub code: String,
    pub message: String,
    pub label: String,
    pub file: String,
    /// A primary span inside a downstream package, relative to its root.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source_path: Option<String>,
    pub line: usize,
    pub column: usize,
    pub query: Option<usize>,
    /// Sorted trait names from concrete rustc ambiguity notes, when available.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub trait_candidates: Vec<String>,
}
impl Diagnostic {
    pub fn matches(&self, other: &Diagnostic) -> bool {
        self.code == other.code
            && self.message == other.message
            && self.label == other.label
            && self.trait_candidates == other.trait_candidates
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct Run {
    pub id: usize,
    pub role: String,
    pub client: Option<usize>,
    pub revision: String,
    pub target: String,
    pub requested: Vec<String>,
    pub resolved: Vec<String>,
    pub local: Vec<String>,
    pub items: Vec<usize>,
    pub status: Status,
    pub dependency_edge: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub feature_closure: Option<crate::closure::Closure>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub project_features: Option<crate::feature_repair::Observation>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub feature_request: Option<crate::feature_repair::Request>,
    pub diagnostics: Vec<Diagnostic>,
    pub detail: Option<String>,
    pub wrapper: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub compiler_reads: Option<Vec<native::Read>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub query_graph: Option<graph::Summary>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub project_unit: Option<owners::Unit>,
    pub compiler_parent: Option<usize>,
    pub lane: Option<usize>,
    pub elapsed_ms: u128,
}

pub struct Scratch(pub PathBuf);
impl Scratch {
    pub fn new() -> Result<Self> {
        let nanos = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
        Self::reserve(&env::temp_dir(), nanos)
    }

    fn reserve(parent: &Path, nanos: u128) -> Result<Self> {
        use std::sync::atomic::{AtomicUsize, Ordering};
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let mut builder = fs::DirBuilder::new();
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            builder.mode(0o700);
        }
        // Concurrent calls can see the same clock tick. Only an exclusive
        // successful mkdir establishes ownership, even after PID reuse.
        for _ in 0..64 {
            let nonce = NEXT.fetch_add(1, Ordering::Relaxed);
            let dir = parent.join(format!("branchline-{}-{nanos}-{nonce}", std::process::id()));
            match builder.create(&dir) {
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
                other => other?,
            }
            let mut scratch = Self(dir);
            scratch.0 = scratch.0.canonicalize()?;
            fs::create_dir(scratch.0.join("target"))?;
            return Ok(scratch);
        }
        Err("unable to reserve an isolated compiler scratch directory".into())
    }
}
impl Drop for Scratch {
    fn drop(&mut self) {
        if let Err(e) = fs::remove_dir_all(&self.0) {
            eprintln!("branchline: scratch cleanup at {}: {e}", self.0.display());
        }
    }
}

#[derive(Debug, Clone)]
pub struct Settings {
    pub max_checks: usize,
    pub max_contexts: usize,
    pub max_direct: usize,
    pub max_reductions: usize,
    pub max_witnesses: usize,
    pub timeout: u64,
    pub query_profile: bool,
    pub trace_queries: bool,
    pub trace_projects: bool,
    pub locality: bool,
    pub observe_types: bool,
    pub driver: Option<PathBuf>,
    pub incremental: bool,
    pub family_cache: bool,
    pub online: bool,
    pub direct: bool,
    pub isolate: bool,
    pub share_features: bool,
    pub share_revisions: bool,
    pub audit: bool,
    pub attribute: bool,
    pub repair: bool,
    pub refine: bool,
}
impl Default for Settings {
    fn default() -> Self {
        Self {
            max_checks: 2000,
            max_contexts: 256,
            max_direct: 1024,
            max_reductions: 20,
            max_witnesses: 64,
            timeout: 600,
            query_profile: false,
            trace_queries: false,
            trace_projects: false,
            locality: false,
            observe_types: false,
            driver: None,
            incremental: false,
            family_cache: false,
            online: false,
            direct: false,
            isolate: false,
            share_features: false,
            share_revisions: false,
            audit: false,
            attribute: false,
            repair: false,
            refine: true,
        }
    }
}

#[derive(PartialOrd, Ord, PartialEq, Eq)]
enum Lane {
    Fixed(usize, Vec<String>, Vec<usize>),
    Family(usize),
    Project(usize, usize, Option<usize>),
}

#[derive(Clone, Debug, Serialize)]
pub(crate) struct CallerFeatures {
    pub declared: Vec<String>,
    pub active: Vec<String>,
}

pub struct Runner {
    pub(crate) fixed_caller: Option<CallerFeatures>,
    _lease: crate::output::Lease,
    scratch: Scratch,
    pub out: PathBuf,
    pub settings: Settings,
    pub rustc_version: String,
    pub(crate) pinned_cargo: Option<String>,
    pub(crate) host: String,
    pub runs: Vec<Run>,
    lanes: BTreeMap<Lane, usize>,
}

pub struct Build<'a> {
    pub revision: usize,
    pub target: usize,
    pub mask: u64,
    pub items: Vec<usize>,
    pub role: &'static str,
    pub client: Option<usize>,
    pub api_features: Option<Vec<String>>,
    pub demands: Vec<native::Demand>,
    pub source: Option<&'a Path>,
    pub replacement: Option<&'a str>,
    pub package: Option<&'a Path>,
    pub project: Option<&'a crate::model::Project>,
    pub save: Option<PathBuf>,
    pub(crate) request: Option<&'a crate::feature_repair::Request>,
    pub(crate) lock_from: Option<usize>,
    /// Reuse the exact lock observed by another runner in this process.
    pub(crate) frozen_lock: Option<&'a [u8]>,
}

impl<'a> Build<'a> {
    fn is_slice(&self) -> bool {
        self.items.is_empty() && self.replacement.is_some()
    }

    pub fn new(
        revision: usize,
        target: usize,
        mask: u64,
        items: Vec<usize>,
        role: &'static str,
    ) -> Self {
        Self {
            revision,
            target,
            mask,
            items,
            role,
            client: None,
            api_features: None,
            demands: vec![],
            source: None,
            replacement: None,
            package: None,
            project: None,
            save: None,
            request: None,
            lock_from: None,
            frozen_lock: None,
        }
    }
}

pub fn quoted(s: &str) -> String {
    serde_json::to_string(s).expect("strings always serialize")
}
pub fn path_string(p: &Path) -> Result<&str> {
    p.to_str()
        .ok_or_else(|| "Cargo input path must be UTF-8".into())
}

pub fn manifest(
    f: &Family,
    dep: &Path,
    source: &Path,
    requested: &[String],
    default_features: bool,
) -> Result<String> {
    manifest_for(
        f,
        dep,
        source,
        requested,
        default_features,
        &f.plan.features,
    )
}

fn manifest_for(
    f: &Family,
    dep: &Path,
    source: &Path,
    requested: &[String],
    default_features: bool,
    declared: &[String],
) -> Result<String> {
    let mut s = format!(
        "[workspace]\n\n[package]\nname = \"{SUBJECT}\"\nversion = \"0.0.0\"\nedition = \"2021\"\npublish = false\n\n[lib]\npath = {}\n\n[dependencies]\napi = {{ package = {}, path = {}, default-features = {}, features = {} }}\n\n[features]\n",
        quoted(path_string(source)?), quoted(&f.plan.package), quoted(path_string(dep)?),
        default_features,serde_json::to_string(requested)?);
    for feature in declared {
        s.push_str(&format!("{} = []\n", quoted(feature)));
    }
    Ok(s)
}

pub fn emit_item(id: usize, body: &str) -> String {
    format!("pub fn __bl_q{id}() {{\n{body}\n}}\n")
}

fn carrier(f: &Family, b: &Build<'_>, family_cache: bool) -> (String, BTreeMap<usize, usize>) {
    if b.is_slice() {
        return (
            emit_item(0, b.replacement.expect("synthetic statement")),
            BTreeMap::new(),
        );
    }
    let mut text = String::new();
    let mut lines = BTreeMap::new();
    let mut line = 1;
    for &id in &b.items {
        // Family mode emits exactly the demanded functions. Activation by
        // changing --cfg would invalidate rustc's session options on a split.
        // Stable item names let the compiler match unchanged functions.
        if b.role == "batch" && !family_cache {
            text.push_str(&format!("#[cfg(branchline_query = \"q{id}\")]\n"));
            line += 1;
        }
        let body = b.replacement.unwrap_or(&f.queries[id].body);
        let chunk = emit_item(id, body);
        for _ in chunk.lines() {
            lines.insert(line, id);
            line += 1;
        }
        text.push_str(&chunk);
    }
    (text, lines)
}

fn rustc() -> std::ffi::OsString {
    env::var_os("RUSTC")
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "rustc".into())
}

pub(crate) fn lock_config(path: &Path) -> Result<String> {
    Ok(format!(
        "resolver.lockfile-path={}",
        quoted(path_string(path)?)
    ))
}

/// All Cargo resolution, updates and compilation use a private project lock.
/// A global resolver.lockfile-path may point at a completely unrelated checkout.
/// Pass this on the command line, above both file and environment configuration.
pub fn cargo_command(online: bool, target_dir: &Path, lock_root: &Path) -> Result<Command> {
    let mut cmd = Command::new("cargo");
    let path = lock_root.canonicalize()?.join("Cargo.lock");
    cmd.arg("--config").arg(lock_config(&path)?);
    cmd.env("RUSTC", rustc())
        .env("CARGO_TARGET_DIR", target_dir)
        .env("RUSTC_WORKSPACE_WRAPPER", "")
        .env("RUSTC_WRAPPER", "")
        .env_remove(REQUEST)
        .env_remove(owners::REQUEST)
        .env_remove("BRANCHLINE_INPUT_ROOT")
        .env_remove("BRANCHLINE_INPUT_LOG")
        .env("CARGO_TERM_COLOR", "never")
        .env("CARGO_NET_OFFLINE", if online { "false" } else { "true" })
        .env("CARGO_ENCODED_RUSTFLAGS", "")
        .env_remove("RUSTFLAGS")
        .env_remove("CARGO_BUILD_TARGET")
        .env("CARGO_BUILD_BUILD_DIR", target_dir)
        .env_remove("CARGO_RESOLVER_LOCKFILE_PATH");
    Ok(cmd)
}

pub fn execute(cmd: &mut Command, dir: &Path, timeout: u64) -> Result<Option<i32>> {
    execute_at(cmd, dir, dir, timeout)
}

/// Run in a workspace while keeping even transient logs outside its checkout.
pub(crate) fn execute_at(
    cmd: &mut Command,
    cwd: &Path,
    dir: &Path,
    timeout: u64,
) -> Result<Option<i32>> {
    cmd.current_dir(cwd)
        .stdin(Stdio::null())
        .stdout(fs::File::create(dir.join("stdout"))?)
        .stderr(fs::File::create(dir.join("stderr"))?);
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        cmd.process_group(0);
    }
    let mut child = cmd.spawn()?;
    let start = Instant::now();
    loop {
        if let Some(status) = child.try_wait()? {
            return Ok(Some(status.code().unwrap_or(-1)));
        }
        if start.elapsed() >= Duration::from_secs(timeout) {
            #[cfg(unix)]
            {
                let _ = Command::new("/bin/kill")
                    .args(["-KILL", "--", &format!("-{}", child.id())])
                    .stderr(Stdio::null())
                    .status();
            }
            let _ = child.kill();
            child.wait()?;
            return Ok(None);
        }
        thread::sleep(Duration::from_millis(15));
    }
}

// A candidate receipt must come from a fresh two-library build. In
// particular, do not transfer through a build script, proc macro or an
// activated optional dependency, even if a plausible input trace exists.
fn leaf_artifacts(log: &str, root: &Path, status: Status) -> bool {
    let mut counts = [0, 0];
    for line in log.lines() {
        let Ok(v) = serde_json::from_str::<serde_json::Value>(line) else {
            return false;
        };
        match v["reason"].as_str() {
            Some("compiler-artifact") => {
                if v["fresh"] != false
                    || !matches!(v["target"]["kind"][0].as_str(), Some("lib" | "rlib"))
                {
                    return false;
                }
                counts[usize::from(same_manifest(&v, root))] += 1;
            }
            Some("build-finished" | "compiler-message") => {}
            _ => return false,
        }
    }
    match status {
        Status::Pass => counts == [1, 1],
        // Isolation can reuse a successful library compilation after a
        // failed consumer. The coordinator separately requires a primary
        // diagnostic in the caller and a matching stock Cargo replay.
        Status::Fail => counts == [1, 0],
        Status::Unknown => false,
    }
}

fn library(event: &serde_json::Value) -> bool {
    event["target"]["kind"].as_array().is_some_and(|kinds| {
        kinds
            .iter()
            .any(|v| matches!(v.as_str(), Some("lib" | "rlib" | "dylib" | "proc-macro")))
    })
}

fn same_manifest(event: &serde_json::Value, dir: &Path) -> bool {
    event["manifest_path"]
        .as_str()
        .is_some_and(|p| Path::new(p) == dir.join("Cargo.toml"))
}

// Use only unambiguous, plain trait notes. A new diagnostic format or a
// concrete impl candidate must not accidentally enable source synthesis.
fn ambiguity_traits(message: &serde_json::Value) -> Option<Vec<String>> {
    let mut names = Vec::new();
    for child in message["children"].as_array()? {
        let note = child["message"].as_str()?;
        if child["level"] != "note" || !note.starts_with("candidate #") {
            continue;
        }
        let (_, path) = note.split_once(" is defined in the trait `")?;
        let name = path.strip_suffix('`')?.rsplit("::").next()?;
        syn::parse_str::<syn::Ident>(name).ok()?;
        names.push(name.to_owned());
    }
    names.sort();
    (names.len() >= 2).then_some(names)
}

fn diagnostic(value: &serde_json::Value, lines: &BTreeMap<usize, usize>) -> Option<Diagnostic> {
    let m = value;
    if m["level"] != "error" {
        return None;
    }
    let code = m["code"]["code"].as_str()?;
    if code.len() != 5
        || !code.starts_with('E')
        || !code[1..].bytes().all(|c| c.is_ascii_digit())
        || matches!(
            code,
            "E0463" | "E0514" | "E0786" | "E0460" | "E0464" | "E0461" | "E0462"
        )
    {
        return None;
    }
    let span = m["spans"]
        .as_array()?
        .iter()
        .find(|s| s["is_primary"] == true)?;
    let file = span["file_name"].as_str()?;
    let line = span["line_start"].as_u64()? as usize;
    let query = if file == "src/lib.rs" || file == "src\\lib.rs" {
        lines.get(&line).copied()
    } else {
        None
    };
    Some(Diagnostic {
        code: code.into(),
        message: m["message"].as_str()?.into(),
        label: span["label"].as_str().unwrap_or("").into(),
        file: Path::new(file).file_name()?.to_string_lossy().into_owned(),
        source_path: None,
        line,
        column: span["column_start"].as_u64()? as usize,
        trait_candidates: if code == "E0034" {
            ambiguity_traits(m).unwrap_or_default()
        } else {
            vec![]
        },
        query,
    })
}

/// Cargo's exit code alone cannot distinguish an API regression from a missing
/// compiler, dependency, SDK, build script failure, ICE, or a resolution error.
fn classify(
    run: &mut Run,
    log: &Path,
    dir: &Path,
    dep: &Path,
    client: &Path,
    exit: Option<i32>,
    lines: &BTreeMap<usize, usize>,
) -> Result<()> {
    let stdout = fs::read_to_string(log.join("stdout"))?;
    let stderr = String::from_utf8_lossy(&fs::read(log.join("stderr"))?).into_owned();
    let mut finished = None;
    let mut api = false;
    let mut client_seen = dir == client;
    let mut subject = false;
    let mut conflicting_units = false;
    let mut compiler_bug = false;
    let mut first_error = None;
    for line in stdout.lines() {
        let Ok(v) = serde_json::from_str::<serde_json::Value>(line) else {
            continue;
        };
        if let Some(record) = &mut run.project_features {
            if v["reason"] == "compiler-artifact" && library(&v) {
                record.observe(&v);
            }
        }
        match v["reason"].as_str() {
            Some("compiler-artifact") if same_manifest(&v, dep) && library(&v) => {
                let mut features: Vec<String> = serde_json::from_value(v["features"].clone())?;
                features.sort();
                // Metadata can unify host and normal dependency features.
                // With different compiled units, a slice cannot safely guess.
                conflicting_units |= api && run.resolved != features;
                run.resolved = features;
                api = true;
            }
            Some("compiler-artifact") if same_manifest(&v, dir) && library(&v) => {
                subject = v["fresh"] == false;
            }
            Some("compiler-artifact") if same_manifest(&v, client) && library(&v) => {
                client_seen = true;
            }
            Some("compiler-message") => {
                let m = &v["message"];
                if m["level"] == "error" {
                    first_error.get_or_insert_with(|| {
                        m["message"]
                            .as_str()
                            .unwrap_or("compiler error")
                            .to_string()
                    });
                }
                compiler_bug |= m["level"] == "error: internal compiler error"
                    || m["level"] == "ice"
                    || m["message"]
                        .as_str()
                        .is_some_and(|m| m.contains("internal compiler error"));
                if same_manifest(&v, client) && library(&v) {
                    if let Some(mut d) = diagnostic(&v["message"], lines) {
                        if run.dependency_edge.is_some() {
                            d.source_path = m["spans"].as_array().and_then(|spans| {
                                let span = spans.iter().find(|s| s["is_primary"] == true)?;
                                let path = Path::new(span["file_name"].as_str()?);
                                let p = path.strip_prefix(client).ok()?;
                                p.components()
                                    .all(|c| matches!(c, std::path::Component::Normal(_)))
                                    .then(|| {
                                        p.to_string_lossy().replace(std::path::MAIN_SEPARATOR, "/")
                                    })
                            });
                        }
                        run.diagnostics.push(d);
                    }
                }
            }
            Some("build-finished") => {
                finished = v["success"].as_bool();
            }
            _ => {}
        }
    }
    if let Some(record) = &mut run.project_features {
        record.finish();
    }
    let observed = run.role != "batch" || run.wrapper;
    let ordinary = !conflicting_units
        && !compiler_bug
        && !stderr.contains("internal compiler error")
        && !stderr.contains("signal:");
    run.status = match (exit, finished) {
        (Some(0), Some(true))
            if observed
                && api
                && subject
                && client_seen
                && ordinary
                && run.diagnostics.is_empty() =>
        {
            Status::Pass
        }
        (Some(101), Some(false)) if observed && api && ordinary && !run.diagnostics.is_empty() => {
            Status::Fail
        }
        _ => Status::Unknown,
    };
    if run.status == Status::Unknown {
        let why = if exit.is_none() {
            "Cargo timeout".to_owned()
        } else if conflicting_units {
            "cannot distinguish multiple dependency units with different features".to_owned()
        } else if !ordinary {
            "compiler crash or signal".to_owned()
        } else if let Some(msg) = first_error {
            msg
        } else if !observed && api {
            "missing compiler wrapper receipt".to_owned()
        } else {
            let s = stderr
                .lines()
                .skip_while(|l| !l.trim_start().starts_with("error"))
                .take(8)
                .collect::<Vec<_>>()
                .join("\n");
            if s.is_empty() {
                format!("incomplete Cargo evidence (exit {exit:?}, dependency {api}, subject {subject})")
            } else {
                s
            }
        };
        run.detail = Some(why.chars().take(1300).collect());
    }
    Ok(())
}

impl Runner {
    pub(crate) fn caller_manifest(
        &self,
        f: &Family,
        dep: &Path,
        source: &Path,
        requested: &[String],
        defaults: bool,
    ) -> Result<String> {
        let names = self
            .fixed_caller
            .as_ref()
            .map_or(&f.plan.features, |c| &c.declared);
        manifest_for(f, dep, source, requested, defaults, names)
    }

    pub fn new(out: &Path, mut settings: Settings) -> Result<Self> {
        if settings.family_cache {
            if settings.direct {
                return Err("the family cache only applies to compiler batches".into());
            }
            settings.incremental = true;
        }
        let rustc_version = version("rustc")?;
        let host = rustc_version
            .lines()
            .find_map(|line| line.strip_prefix("host: "))
            .ok_or("rustc did not report a host triple")?
            .to_owned();
        let scratch = Scratch::new()?;
        let pinned_cargo = if settings.isolate || settings.share_revisions {
            let cargo = version("cargo")?;
            verify_tools(&rustc_version, &cargo, &scratch.0)?;
            Some(cargo)
        } else {
            None
        };
        let lease = crate::output::Lease::acquire(out)?;
        let out = out.canonicalize()?;
        Ok(Self {
            _lease: lease,
            fixed_caller: None,
            rustc_version,
            host,
            scratch,
            pinned_cargo,
            out,
            settings,
            runs: vec![],
            lanes: BTreeMap::new(),
        })
    }
    // Every feature probe uses a new private target. Retain the captured
    // messages, lock and inputs, without accumulating a full build per subset.
    pub(crate) fn discard_feature_artifacts(&self, id: usize) -> Result<()> {
        if !matches!(
            self.runs[id].role.as_str(),
            "feature-check" | "feature-withdraw"
        ) {
            return Err("expected an isolated feature control".into());
        }
        self.discard_private_target(id)
    }

    pub(crate) fn discard_private_target(&self, id: usize) -> Result<()> {
        fs::remove_dir_all(self.scratch.0.join(format!("unit{id}/controlled-target")))?;
        Ok(())
    }

    pub(crate) fn lock(&self, id: usize) -> Result<Vec<u8>> {
        Ok(fs::read(
            self.scratch.0.join(format!("unit{id}/Cargo.lock")),
        )?)
    }
    pub(crate) fn same_lock(&self, first: usize, second: usize) -> bool {
        let lock = |id| fs::read(self.scratch.0.join(format!("unit{id}/Cargo.lock")));
        matches!((lock(first), lock(second)), (Ok(a), Ok(b)) if a == b)
    }

    pub(crate) fn dispatch_receipt(&self, id: usize) -> Result<String> {
        if self.runs[id].role != "dispatch" || !self.runs[id].wrapper {
            return Err("expected a native client observation".into());
        }
        Ok(fs::read_to_string(
            self.scratch.0.join(format!("unit{id}/dispatch.tsv")),
        )?)
    }

    pub(crate) fn library_errors(&self, id: usize, root: &Path) -> Result<Vec<serde_json::Value>> {
        let stdout = fs::read_to_string(self.scratch.0.join(format!("unit{id}/stdout")))?;
        let mut errors = vec![];
        for line in stdout.lines() {
            let Ok(mut event) = serde_json::from_str::<serde_json::Value>(line) else {
                continue;
            };
            if event["reason"] == "compiler-message"
                && library(&event)
                && same_manifest(&event, root)
                && event["message"]["level"] == "error"
            {
                errors.push(event["message"].take());
            }
        }
        Ok(errors)
    }

    /// Only the controlled dependency's own errors can propose follow-up
    /// edits. These observations never count as downstream failures.
    pub(crate) fn missing_calls(
        &self,
        id: usize,
        dep: &Path,
        method: &str,
    ) -> Result<Vec<(PathBuf, usize, usize)>> {
        let run = &self.runs[id];
        if run.role != "intervention" || run.status != Status::Unknown {
            return Ok(vec![]);
        }
        let prefix = format!("no method named `{method}`");
        let mut calls = vec![];
        for m in self.library_errors(id, dep)? {
            // Older rustc emits a final, uncoded error summarizing the failures.
            if m["code"].is_null()
                && m["spans"].as_array().is_some_and(Vec::is_empty)
                && m["message"]
                    .as_str()
                    .is_some_and(|text| text.starts_with("aborting due to "))
            {
                continue;
            }
            if m["code"]["code"] != "E0599"
                || !m["message"]
                    .as_str()
                    .is_some_and(|msg| msg.starts_with(&prefix))
            {
                return Ok(vec![]);
            }
            for span in m["spans"]
                .as_array()
                .into_iter()
                .flatten()
                .filter(|s| s["is_primary"] == true)
            {
                let path = Path::new(span["file_name"].as_str().ok_or("missing error filename")?);
                let file = if path.is_absolute() {
                    path.strip_prefix(dep)?
                } else {
                    path
                };
                calls.push((
                    file.to_path_buf(),
                    span["byte_start"]
                        .as_u64()
                        .ok_or("missing byte offset")?
                        .try_into()?,
                    span["byte_end"]
                        .as_u64()
                        .ok_or("missing end offset")?
                        .try_into()?,
                ));
            }
        }
        calls.sort();
        calls.dedup();
        Ok(calls)
    }

    // A driver must agree with rustc's own dependency record. In particular
    // an env! or option_env! read can expose the observer, working directory
    // or output paths. The strict dep-info reader rejects every env record.
    pub(crate) fn observed_inputs(
        &self,
        id: usize,
        package: &Path,
    ) -> Option<crate::conditional::Reads> {
        let dir = self.scratch.0.join(format!("unit{id}"));
        let raw = fs::read_to_string(dir.join("source-inputs.tsv")).ok()?;
        let reads = crate::conditional::receipt(&raw)?;
        let deps = self.source_dependencies(id, package)?;
        let observed = reads
            .text
            .union(&reads.binary)
            .cloned()
            .collect::<std::collections::BTreeSet<_>>();
        if deps.dependencies != observed {
            return None;
        }
        Some(reads)
    }
    pub fn cargo_checks(&self) -> usize {
        self.runs
            .iter()
            .filter(|r| r.compiler_parent.is_none())
            .count()
    }
    pub fn left(&self) -> usize {
        self.settings.max_checks.saturating_sub(self.runs.len())
    }
    pub fn check(&mut self, f: &Family, b: Build<'_>) -> Result<Option<usize>> {
        if self.left() == 0 {
            return Ok(None);
        }
        let id = self.runs.len();
        let log = self.scratch.0.join(format!("unit{id}"));
        // Compile exported isolation projects in place with their relative
        // manifest and exact lock. Logs and artifacts stay in scratch space.
        let exported = b.role == "isolate-project";
        let dir = if exported {
            fs::create_dir(&log)?;
            b.save.clone().ok_or("missing replay project")?
        } else {
            log.clone()
        };
        fs::create_dir_all(dir.join("src"))?;
        let dep = b.package.unwrap_or(&f.paths[b.revision]);
        let defaults = b.api_features.is_none() && f.plan.default_features;
        let requested = b
            .api_features
            .clone()
            .unwrap_or_else(|| f.dependency_features(b.mask));
        let local = if let Some(caller) = &self.fixed_caller {
            caller.active.clone()
        } else if b.role == "batch" || self.settings.isolate {
            vec![]
        } else {
            f.bdd.features(b.mask)
        };
        let src = b.source.unwrap_or(Path::new("src/lib.rs"));
        let standalone = b.is_slice();
        let alias = |manifest: String| {
            if standalone {
                manifest.replacen(
                    "\napi = ",
                    &format!("\n{} = ", f.plan.package.replace('-', "_")),
                    1,
                )
            } else {
                manifest
            }
        };
        let toml = if let Some(project) = b.project {
            crate::project::manifest(f, dep, project, &local, None)?
        } else {
            let location = if exported {
                crate::project::relative(&dir, dep)
            } else {
                dep.to_owned()
            };
            alias(self.caller_manifest(f, &location, src, &requested, defaults)?)
        };
        let toml = if let Some(request) = b.request {
            request.augment(&toml)?
        } else {
            toml
        };
        fs::write(dir.join("Cargo.toml"), &toml)?;
        if let Some(bytes) = b.frozen_lock {
            if b.lock_from.is_some() || exported {
                return Err("ambiguous lock source".into());
            }
            fs::write(dir.join("Cargo.lock"), bytes)?;
        } else if let Some(input) = b.lock_from {
            let lock = self.lock(input)?;
            fs::write(dir.join("Cargo.lock"), &lock)?;
            if exported {
                fs::write(log.join("Cargo.lock"), &lock)?;
            }
        }
        let (source, lines) = carrier(f, &b, self.settings.family_cache);
        if b.source.is_none() {
            fs::write(dir.join(src), &source)?;
        }
        if let Some(refined) = self.refine(f, &b, &dir, &lines, &requested, &local)? {
            self.runs.push(refined);
            return Ok(Some(id));
        }
        let mut cmd = cargo_command(self.settings.online, &self.scratch.0.join("target"), &dir)?;
        // Reusing the same external source path can make Cargo return a fresh
        // artifact for its host instead of independently observing the check.
        if b.package.is_some() || b.source.is_some() {
            let target = log.join("controlled-target");
            fs::create_dir(&target)?;
            cmd.env("CARGO_TARGET_DIR", &target)
                .env("CARGO_BUILD_BUILD_DIR", target);
        }
        cmd.args([
            "check",
            "--lib",
            "--message-format=json",
            "--no-default-features",
        ]);
        let target = &f.plan.targets[b.target];
        if exported {
            verify_tools(
                &self.rustc_version,
                self.pinned_cargo
                    .as_deref()
                    .ok_or("missing replay toolchain")?,
                &dir,
            )?;
        }
        // Whole Cargo projects receive --locked after dependency selection.
        if b.project.is_none()
            && (exported
                || b.frozen_lock.is_some()
                || self.settings.isolate && b.lock_from.is_some())
        {
            cmd.arg("--locked");
        }
        if target != "host" || self.settings.isolate || self.settings.share_revisions {
            cmd.arg("--target")
                .arg(if target == "host" { &self.host } else { target });
        }
        if !local.is_empty() {
            cmd.arg("--features").arg(local.join(","));
        }
        let receipt = dir.join("receipt.json");
        let mut lane_id = None;
        if b.role == "batch" {
            let profile = if self.settings.query_profile {
                let dest = self.out.join("profiles").join(id.to_string());
                fs::create_dir_all(&dest)?;
                Some(dest)
            } else {
                None
            };
            // Reuse only rustc's own incremental state in a private lane.
            // rustc revalidates the dependency graph against each new input.
            let lane = if self.settings.incremental {
                let next = self.lanes.len();
                let key = if self.settings.family_cache {
                    Lane::Family(b.target)
                } else {
                    Lane::Fixed(b.target, requested.clone(), b.items.clone())
                };
                let slot = *self.lanes.entry(key).or_insert(next);
                lane_id = Some(slot);
                let dir = self.scratch.0.join(format!("lane{slot}"));
                fs::create_dir_all(&dir)?;
                Some(dir)
            } else {
                None
            };
            if self.settings.driver.is_some() {
                native::write(&dir, &b.demands)?;
                if self.settings.trace_queries {
                    fs::write(dir.join("trace-queries"), b"1")?;
                }
                if self.settings.observe_types {
                    fs::write(dir.join("observe-types"), b"1")?;
                }
            }
            let request = Request {
                inputs: self.settings.share_revisions && b.package.is_some(),
                selected: b.items.clone(),
                family_cache: self.settings.family_cache,
                driver: self.settings.driver.clone(),
                profile,
                lane,
                package: dep.to_owned(),
                receipt: receipt.clone(),
                source: dir.join(src),
            };
            let file = dir.join("request.json");
            fs::write(&file, serde_json::to_vec(&request)?)?;
            if request.inputs {
                // The tracked dependency and carrier both need the wrapper.
                // Never reuse Cargo outputs or incremental state for a trace.
                cmd.env("RUSTC_WRAPPER", env::current_exe()?)
                    .env("CARGO_INCREMENTAL", "0");
            } else if self.settings.incremental {
                let private = self.scratch.0.join("private-checks");
                fs::create_dir_all(&private)?;
                cmd.env("CARGO_TARGET_DIR", &private)
                    .env("CARGO_BUILD_BUILD_DIR", private)
                    .env("RUSTC_WRAPPER", env::current_exe()?);
            } else {
                cmd.env("RUSTC_WORKSPACE_WRAPPER", env::current_exe()?);
            }
            cmd.env(REQUEST, file);
        }
        let start = Instant::now();
        let mut edge = None;
        let mut feature_closure = None;
        let mut unavailable = None;
        let mut project_lane = None;
        let mut project_features = None;
        if let Some(project) = b.project {
            let selection = crate::project::Selection {
                dir: &dir,
                target_dir: &self.scratch.0.join("target"),
                flags: &local,
                target: if target == "host" { &self.host } else { target },
                online: self.settings.online,
                timeout: self.settings.timeout,
                record_features: self.settings.repair
                    && (b.role == "replay" || b.role.starts_with("feature-")),
            };
            match selection.verify(project, dep, &f.plan.package) {
                Ok(selected) => {
                    edge = Some(selected.edge);
                    project_features = selected.features;
                    if self.settings.trace_projects && matches!(b.role, "direct" | "dispatch") {
                        let client = b.client.ok_or("missing project client")?;
                        let key = Lane::Project(
                            client,
                            b.target,
                            (!self.settings.family_cache).then_some(id),
                        );
                        let next = self.lanes.len();
                        let slot = *self.lanes.entry(key).or_insert(next);
                        if let Some(unit) = selected.library {
                            let request = owners::Request {
                                unit,
                                manifest: project.path.clone(),
                                destination: dir.clone(),
                                cache: self.scratch.0.join(format!("project-cache-{slot}")),
                                driver: self
                                    .settings
                                    .driver
                                    .clone()
                                    .ok_or("missing compiler driver")?,
                                profile: self
                                    .settings
                                    .query_profile
                                    .then(|| self.out.join("profiles").join(id.to_string())),
                            };
                            // The experimental metadata is never visible to audits,
                            // interventions, witnesses or the user's own target tree.
                            let dest = if self.settings.share_features {
                                self.scratch
                                    .0
                                    .join(format!("project-target-{client}-{}", b.target))
                            } else {
                                dir.join("project-target")
                            };
                            if b.role == "dispatch" {
                                fs::write(dir.join("observe-dispatch"), b"1")?;
                            }
                            request.install(&mut cmd, dest)?;
                            project_lane = Some(slot);
                        } else {
                            unavailable =
                                Some("project tracing requires a single lib or rlib target".into());
                        }
                    }
                    if (self.settings.share_features || self.settings.trace_projects)
                        && matches!(b.role, "direct" | "dispatch")
                    {
                        feature_closure = selected.closure;
                    }
                    cmd.arg("--locked");
                }
                Err(e) => unavailable = Some(e.to_string()),
            }
        }
        let exit = if unavailable.is_none() {
            execute_at(&mut cmd, &dir, &log, self.settings.timeout)?
        } else {
            None
        };
        let wrapper = fs::read(&receipt)
            .ok()
            .and_then(|b| serde_json::from_slice::<Vec<usize>>(&b).ok())
            .as_ref()
            == Some(&b.items);
        let mut run = Run {
            id,
            role: b.role.into(),
            client: b.client,
            revision: f.plan.revisions[b.revision].id.clone(),
            target: target.clone(),
            requested,
            resolved: vec![],
            local,
            items: b.items,
            status: Status::Unknown,
            dependency_edge: edge,
            feature_closure,
            project_features,
            feature_request: b.request.cloned(),
            diagnostics: vec![],
            detail: unavailable,
            wrapper,
            compiler_reads: None,
            query_graph: None,
            project_unit: None,
            compiler_parent: None,
            lane: lane_id,
            elapsed_ms: start.elapsed().as_millis(),
        };
        if run.detail.is_none() {
            let client = b.project.map(|p| p.path.as_path()).unwrap_or(&dir);
            classify(&mut run, &log, &dir, dep, client, exit, &lines)?;
        }
        if let Some(slot) = project_lane.filter(|_| run.status != Status::Unknown) {
            match owners::capture(&dir, &self.out, dep, &run, slot) {
                Ok(unit) => {
                    run.wrapper = true;
                    run.project_unit = Some(unit);
                }
                Err(error) => {
                    run.status = Status::Unknown;
                    run.detail = Some(format!("project compiler evidence incomplete: {error}"));
                }
            }
        }
        if self.settings.driver.is_some() && b.role == "batch" && run.status == Status::Pass {
            let evidence =
                native::read(&dir, &b.demands, f, self.settings.observe_types).and_then(|reads| {
                    if self.settings.trace_queries {
                        run.query_graph = Some(graph::capture(&dir, &self.out, id, &b.demands)?);
                    }
                    Ok(reads)
                });
            match evidence {
                Ok(reads) => run.compiler_reads = Some(reads),
                Err(e) => {
                    run.status = Status::Unknown;
                    run.detail = Some(format!("native compiler evidence incomplete: {e}"));
                }
            }
        }
        if let Some(save) = b.save.filter(|_| !exported) {
            fs::create_dir_all(save.join("src"))?;
            let saved = if let Some(project) = b.project {
                crate::project::manifest(f, dep, project, &run.local, Some(&save))?
            } else {
                let dep = crate::project::relative(&save, dep);
                let source = crate::project::relative(&save, src);
                alias(self.caller_manifest(f, &dep, &source, &run.requested, defaults)?)
            };
            fs::write(save.join("Cargo.toml"), saved)?;
            if b.source.is_none() {
                fs::write(save.join(src), source)?;
            }
            if dir.join("Cargo.lock").exists() {
                fs::copy(dir.join("Cargo.lock"), save.join("Cargo.lock"))?;
            }
        }
        self.runs.push(run);
        Ok(Some(id))
    }
}

fn verify_tools(rustc: &str, cargo: &str, dir: &Path) -> Result<()> {
    if version_at("rustc", dir)? != rustc || version_at("cargo", dir)? != cargo {
        return Err("Rust toolchain changes between the caller and the build directory. Set RUSTUP_TOOLCHAIN to a single installed toolchain and retry.".into());
    }
    Ok(())
}

pub fn version(command: &str) -> Result<String> {
    version_at(command, Path::new("."))
}

pub(crate) fn version_at(command: &str, cwd: &Path) -> Result<String> {
    let executable = if command == "rustc" {
        rustc()
    } else {
        command.into()
    };
    let out = Command::new(executable)
        .current_dir(cwd)
        .arg("-Vv")
        .output()?;
    if !out.status.success() {
        // The packaged driver checks the compiler ABI before loading rustc.
        // Preserve its actionable error when the wrong toolchain is active.
        let reason = String::from_utf8_lossy(&out.stderr)
            .lines()
            .find(|line| line.starts_with("branchline-driver: "))
            .map(|line| {
                line.chars()
                    .filter(|c| !c.is_control())
                    .take(320)
                    .collect::<String>()
            });
        return Err(reason
            .unwrap_or_else(|| format!("cannot run {command} -Vv"))
            .into());
    }
    Ok(String::from_utf8(out.stdout)?.trim().to_owned())
}

#[cfg(test)]
mod tests {
    use super::Scratch;
    use std::{collections::BTreeSet, thread};

    #[test]
    fn scratch_directories_do_not_alias_on_the_same_clock_tick() {
        let parent = Scratch::new().unwrap();
        let dirs = thread::scope(|scope| {
            let work: Vec<_> = (0..16)
                .map(|_| scope.spawn(|| Scratch::reserve(&parent.0, 42).unwrap()))
                .collect();
            work.into_iter()
                .map(|w| w.join().unwrap())
                .collect::<Vec<_>>()
        });
        let unique: BTreeSet<_> = dirs.iter().map(|d| d.0.clone()).collect();
        assert_eq!(unique.len(), 16);
        assert!(unique.iter().all(|p| p.join("target").is_dir()));
        drop(dirs);
        assert!(unique.iter().all(|p| !p.exists()));
    }
}
