//! Run real workspace targets without checking out a commit or replacing Cargo.lock.
//! The two endpoint checks require exact resolution. Only mixed locks can be normalized,
//! and they must retain the complete proposed registry inventory.
mod manifest;
mod patch;
mod snapshot;
use super::{
    axes::{Graph, Space},
    build::{ErrorSite, Outcome},
    ensure,
    lock::{Lock, Package},
    search::Search,
    selection, Options, Result,
};
use crate::compiler::{
    cargo_command, execute_at, lock_config, path_string, version_at, Scratch, Status,
};
use crate::output::Lease;
use serde::Serialize;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fmt::Write,
    fs,
    path::{Path, PathBuf},
    process::Command,
};

const MAX_LOCK: usize = 16 * 1024 * 1024;

fn workspace_root(start: &Path) -> Result<PathBuf> {
    let dir = if start.is_dir() {
        start
    } else if start.file_name().is_some_and(|n| n == "Cargo.toml") {
        start.parent().ok_or("expected a workspace directory")?
    } else {
        return Err("expected a workspace directory or Cargo.toml".into());
    };
    let data = Command::new("cargo")
        .current_dir(dir)
        .args(["locate-project", "--workspace", "--message-format", "plain"])
        .output()?;
    ensure(
        data.status.success(),
        "cannot locate a Cargo workspace. Run inside one or pass --workspace DIR",
    )?;
    let manifest = PathBuf::from(String::from_utf8(data.stdout)?.trim_end_matches(['\r', '\n']));
    ensure(
        manifest.file_name().is_some_and(|n| n == "Cargo.toml"),
        "invalid workspace manifest path",
    )?;
    Ok(manifest
        .parent()
        .ok_or("missing workspace directory")?
        .canonicalize()?)
}

fn git(root: &Path, args: &[&str]) -> Result<Vec<u8>> {
    let out = Command::new("git").current_dir(root).args(args).output()?;
    ensure(out.status.success(),"could not read Cargo.lock at the selected Git revision. Fetch that commit or pass --base-lock FILE")?;
    Ok(out.stdout)
}

fn git_lock(root: &Path, revision: &str) -> Result<(String, Lock)> {
    ensure(
        !revision.starts_with('-')
            && !revision.contains(['\n', '\r', ':'])
            && revision.len() <= 512,
        "expected a Git commit, tag or branch",
    )?;
    let commit = String::from_utf8(git(
        root,
        &[
            "rev-parse",
            "--verify",
            "--end-of-options",
            &format!("{revision}^{{commit}}"),
        ],
    )?)?
    .trim()
    .to_owned();
    ensure(
        matches!(commit.len(), 40 | 64) && commit.bytes().all(|c| c.is_ascii_hexdigit()),
        "invalid Git object ID",
    )?;
    let file = format!("{commit}:./Cargo.lock");
    let size = String::from_utf8(git(root, &["cat-file", "-s", &file])?)?
        .trim()
        .parse::<usize>()?;
    ensure(size <= MAX_LOCK, "baseline Cargo.lock exceeds 16 MiB")?;
    let raw = git(root, &["cat-file", "blob", &file])?;
    ensure(size == raw.len(), "different Git lockfile size")?;
    Ok((
        commit,
        Lock::parse(String::from_utf8(raw)?.replace("\r\n", "\n"))?,
    ))
}

#[derive(Serialize, PartialEq, Eq, PartialOrd, Ord, Debug, Clone)]
struct Problem {
    package: String,
    version: String,
    target: String,
    target_kind: Vec<String>,
    registry: bool,
    #[serde(flatten)]
    site: ErrorSite,
}

#[derive(Clone, Serialize, PartialEq, Eq, Debug)]
struct Observation {
    status: Status,
    errors: Vec<Problem>,
    artifacts: Vec<String>,
    reason: Option<String>,
}

impl Observation {
    fn unresolved(message: impl ToString) -> Self {
        Self {
            status: Status::Unknown,
            errors: vec![],
            artifacts: vec![],
            reason: Outcome::unknown(message).reason,
        }
    }
}

#[derive(Serialize)]
struct Check {
    mask: u64,
    changed: Vec<String>,
    project: Option<String>,
    command: Option<String>,
    paired: bool,
    #[serde(flatten)]
    observation: Observation,
}

fn text<'a>(v: &'a Value, key: &str) -> Result<&'a str> {
    v[key]
        .as_str()
        .ok_or_else(|| format!("no {key} on Cargo record").into())
}

// rustc gives direct compile_error! invocations a primary source span
// but no numeric error code. Do not confuse them with process failures.
fn explicit_error(pos: &Value) -> bool {
    let Some(line) = pos["text"].get(0) else {
        return false;
    };
    let Some(source) = line["text"].as_str() else {
        return false;
    };
    let Some(start) = line["highlight_start"]
        .as_u64()
        .and_then(|v| v.checked_sub(1))
    else {
        return false;
    };
    let highlighted: String = source
        .chars()
        .skip(start as usize)
        .filter(|c| !c.is_whitespace())
        .take(48)
        .collect();
    let path = highlighted.trim_start_matches("::");
    [
        "compile_error!",
        "core::compile_error!",
        "std::compile_error!",
    ]
    .iter()
    .any(|name| path.starts_with(name))
}

fn events(log: &str, exit: i32, data: &Value, root: &Path) -> Result<Observation> {
    let mut done = None;
    let mut failures = BTreeSet::new();
    let mut outputs = BTreeSet::new();
    let mut members = BTreeSet::new();
    let packages = data["packages"]
        .as_array()
        .ok_or("missing package graph")?
        .iter()
        .map(|p| Ok((text(p, "id")?, p)))
        .collect::<Result<BTreeMap<_, _>>>()?;
    let expected = data["workspace_members"]
        .as_array()
        .ok_or("missing workspace members")?
        .iter()
        .map(|x| x.as_str().ok_or("invalid member"))
        .collect::<std::result::Result<BTreeSet<_>, _>>()?;
    for line in log.lines() {
        ensure(done.is_none(), "messages after build-finished")?;
        let ev: Value = serde_json::from_str(line)?;
        let reason = text(&ev, "reason")?;
        if reason == "build-finished" {
            done = Some(
                ev["success"]
                    .as_bool()
                    .ok_or("invalid Cargo finish event")?,
            );
            continue;
        }
        if reason != "compiler-artifact" && reason != "compiler-message" {
            continue;
        }
        let id = text(&ev, "package_id")?;
        let Some(p) = packages.get(id) else {
            return Err("unexpected package during compilation".into());
        };
        let name = text(p, "name")?;
        let ver = text(p, "version")?;
        let target = text(&ev["target"], "name")?;
        let kind: Vec<String> = serde_json::from_value(ev["target"]["kind"].clone())?;
        if reason == "compiler-artifact" {
            if expected.contains(id) && !kind.iter().any(|k| k == "custom-build") {
                members.insert(id.to_string());
                let mut active: Vec<String> = serde_json::from_value(ev["features"].clone())?;
                active.sort();
                outputs.insert(format!(
                    "{name}@{ver} / {target} ({}) [{}]",
                    kind.join(","),
                    active.join(",")
                ));
            }
            continue;
        }
        if ev["message"]["level"] != "error" {
            continue;
        }
        let msg = &ev["message"];
        let code = msg["code"]["code"].as_str().filter(|code| {
            code.len() == 5
                && code.starts_with('E')
                && code[1..].bytes().all(|c| c.is_ascii_digit())
        });
        ensure(
            !kind.iter().any(|k| k == "custom-build"),
            "build-script compilation failed",
        )?;
        let registry = !p["source"].is_null();
        let manifest = Path::new(text(p, "manifest_path")?);
        let pkg = manifest.parent().ok_or("no manifest directory")?;
        for pos in msg["spans"].as_array().ok_or("invalid diagnostic")? {
            if pos["is_primary"] != true {
                continue;
            }
            let code = match code {
                Some(code) => code,
                None if msg["code"].is_null() && explicit_error(pos) => "compile_error!",
                None => continue,
            };
            let site = Path::new(text(pos, "file_name")?);
            let file = if site.is_absolute() {
                site.strip_prefix(pkg)
                    .or_else(|_| site.strip_prefix(root))
                    .map_err(|_| "diagnostic path outside package")?
            } else {
                site
            };
            let location = ErrorSite {
                code: code.into(),
                file: file.to_string_lossy().replace('\\', "/"),
                line: pos["line_start"].as_u64().ok_or("missing line")?,
                column: pos["column_start"].as_u64().ok_or("missing column")?,
                message: text(msg, "message")?.to_owned(),
            };
            failures.insert(Problem {
                package: name.into(),
                version: ver.into(),
                registry,
                target: target.into(),
                target_kind: kind.clone(),
                site: location,
            });
        }
    }
    let status = match (exit, done, failures.is_empty()) {
        (0, Some(true), true) if !members.is_empty() => Status::Pass,
        (101, Some(false), false) => Status::Fail,
        _ => return Err("expected a compiled workspace or a coded Rust diagnostic".into()),
    };
    Ok(Observation {
        status,
        errors: failures.into_iter().collect(),
        artifacts: outputs.into_iter().collect(),
        reason: None,
    })
}

struct Context<'a> {
    root: PathBuf,
    source: Vec<u8>,
    manifest: Vec<u8>,
    options: &'a Options,
    scratch: Scratch,
    args: Vec<String>,
    origin: Package,
}

// Trusted constant, also embedded verbatim in the offline viewer. Never
// interpolate a command or environment supplied by report JSON.
pub(crate) const REPLAY_ENV: &str = r#"env -u RUSTFLAGS -u CARGO_BUILD_TARGET -u BRANCHLINE_COMPILER_REQUEST -u BRANCHLINE_PROJECT_REQUEST RUSTC="${RUSTC:-rustc}" RUSTC_WRAPPER= RUSTC_WORKSPACE_WRAPPER= CARGO_ENCODED_RUSTFLAGS= CARGO_TERM_COLOR=never"#;

fn detail(dir: &Path) -> String {
    fs::read_to_string(dir.join("stderr"))
        .unwrap_or_default()
        .lines()
        .filter(|l| !l.trim().is_empty() && !l.trim_start().starts_with("Checking "))
        .take(5)
        .collect::<Vec<_>>()
        .join(" ")
        .replace(dir.to_string_lossy().as_ref(), "<case>")
        .chars()
        .take(500)
        .collect()
}

impl Context<'_> {
    fn unchanged(&self) -> Result<()> {
        ensure(
            fs::read(self.root.join("Cargo.lock"))? == self.source
                && fs::read(self.root.join("Cargo.toml"))? == self.manifest,
            "workspace manifest or lockfile changed during analysis",
        )
    }

    fn command(&self, dir: &Path, target: &Path) -> Result<Command> {
        cargo_command(self.options.online, target, dir)
    }

    fn check_override(&self) -> Result<()> {
        let dir = self.scratch.0.join("negative-control");
        fs::create_dir(&dir)?;
        let lock = dir.join("Cargo.lock");
        fs::write(&lock, b"version = [invalid-lockfile\n")?;
        let mut cmd = self.command(&dir, &dir.join("target"))?;
        cmd.args(["metadata", "--locked", "--offline", "--format-version", "1"]);
        let code = execute_at(&mut cmd, &self.root, &dir, self.options.timeout)?;
        let stderr = fs::read_to_string(dir.join("stderr"))?;
        self.unchanged()?;
        ensure(code==Some(101) && stderr.contains("negative-control") && stderr.contains("Cargo.lock"),
               "Cargo did not honor the isolated lockfile. Workspace mode needs Cargo 1.97 or later with resolver.lockfile-path support")
    }

    fn metadata(&self, dir: &Path, seed: &str, frozen: bool) -> Result<(Graph, Value)> {
        self.unchanged()?;
        fs::create_dir(dir)?;
        let file = dir.join("Cargo.lock");
        fs::write(&file, seed)?;
        let mut cmd = self.command(dir, &dir.join("metadata-target"))?;
        // A lock records optional dependencies even when a particular check
        // doesn't activate them. Inventory the complete lock here. Only
        // the separate check command determines the requested build scope.
        cmd.args(["metadata", "--format-version", "1", "--all-features"]);
        if frozen {
            cmd.arg("--locked");
        }
        // A mixed graph is the only operation allowed to adjust a lockfile.
        // It is confined to the verified override and a disposable directory.
        let exit = execute_at(&mut cmd, &self.root, dir, self.options.timeout)?;
        self.unchanged()?;
        if exit != Some(0) {
            return Err(format!("could not resolve this selection. {}", detail(dir)).into());
        }
        let data: Value = serde_json::from_slice(&fs::read(dir.join("stdout"))?)?;
        ensure(
            Path::new(text(&data, "workspace_root")?).canonicalize()? == self.root,
            "Cargo selected a different workspace",
        )?;
        let lock = Lock::read(&file)?;
        ensure(!frozen || lock.text == seed, "a locked endpoint changed")?;
        Ok((Graph::workspace(&data, lock, &self.origin)?, data))
    }

    fn build(
        &self,
        dir: &Path,
        data: &Value,
        target: &Path,
        original: &str,
    ) -> Result<Observation> {
        self.unchanged()?;
        let mut cmd = self.command(dir, target)?;
        cmd.args(&self.args);
        let exit = execute_at(&mut cmd, &self.root, dir, self.options.timeout)?
            .ok_or("Cargo check timed out")?;
        self.unchanged()?;
        ensure(
            Lock::read(&dir.join("Cargo.lock"))?.text == original,
            "selected lockfile changed",
        )?;
        let stderr = fs::read_to_string(dir.join("stderr"))?;
        ensure(
            !stderr.contains("internal compiler error")
                && !stderr.contains("signal:")
                && !stderr.contains("could not execute process")
                && !stderr.contains("failed to run custom build command"),
            "abnormal compiler or build script termination",
        )?;
        events(
            &fs::read_to_string(dir.join("stdout"))?,
            exit,
            data,
            &self.root,
        )
        .map_err(|e| format!("{e}. {}", detail(dir)).into())
    }

    fn save_case(&self, sub: &str, lock: &str) -> Result<String> {
        let folder = self.options.out.join(sub);
        fs::create_dir_all(&folder)?;
        let file = folder.join("Cargo.lock");
        fs::write(&file, lock)?;
        let destination = folder.canonicalize()?.join("target");
        let target = path_string(&destination)?.replace('\'', "'\\''");
        let arg = lock_config(&file.canonicalize()?)?.replace('\'', "'\\''");
        let flags = self
            .args
            .iter()
            .filter(|x| *x != "--message-format=json")
            .cloned()
            .collect::<Vec<_>>()
            .join(" ");
        let offline = !self.options.online;
        let command = format!("{REPLAY_ENV} CARGO_NET_OFFLINE={offline} CARGO_TARGET_DIR='{target}' CARGO_BUILD_BUILD_DIR='{target}' cargo --config '{arg}' {flags}");
        Ok(command)
    }

    fn run(&self, a: &Graph, b: &Graph, space: &Space, m: u64) -> Result<Check> {
        let (seed, want) = space.assemble(a, b, m);
        let sub = format!("cases/{m:04x}");
        let dir = self.scratch.0.join(format!("case-{m:04x}"));
        let (graph, data) = self.metadata(&dir, &seed, m == 0 || m == space.full())?;
        ensure(
            graph.lock.packages.keys().eq(want.iter()),
            "Cargo selected other package versions for this combination",
        )?;
        let first = self.build(
            &dir,
            &data,
            &self.scratch.0.join("target"),
            &graph.lock.text,
        )?;
        let paired =
            self.options.audit || first.status == Status::Fail || m == 0 || m == space.full();
        if paired {
            let clean = Scratch::new()?;
            let second = self.build(&dir, &data, &clean.0.join("target"), &graph.lock.text)?;
            ensure(first == second, "a fresh workspace build disagreed")?;
        }
        let command = self.save_case(&sub, &graph.lock.text)?;
        Ok(Check {
            mask: m,
            changed: selection(space, m),
            project: Some(sub),
            command: Some(command),
            paired,
            observation: first,
        })
    }
}

fn apply_command(root: &Path, patch: &Path) -> Result<String> {
    let quote = |s: &Path| -> Result<String> {
        Ok(format!("'{}'", path_string(s)?.replace('\'', "'\\''")))
    };
    let git_root = git(root, &["rev-parse", "--show-toplevel"])
        .ok()
        .and_then(|raw| String::from_utf8(raw).ok())
        .and_then(|s| {
            Path::new(s.trim_end_matches(['\r', '\n']))
                .canonicalize()
                .ok()
        })
        .filter(|top| root.starts_with(top))
        .unwrap_or_else(|| root.to_owned());
    let sub = root.strip_prefix(&git_root)?;
    let prefix = if sub.as_os_str().is_empty() {
        String::new()
    } else {
        format!(" --directory={}", quote(sub)?)
    };
    Ok(format!(
        "git -C {} apply --check{prefix} {}",
        quote(&git_root)?,
        quote(&patch.canonicalize()?)?
    ))
}

fn scope(options: &Options) -> Vec<String> {
    let mut args = [
        "check",
        "--workspace",
        "--locked",
        "--message-format=json",
        "--keep-going",
    ]
    .into_iter()
    .map(str::to_owned)
    .collect::<Vec<_>>();
    if options.all_targets {
        args.push("--all-targets".into());
    }
    if options.all_features {
        args.push("--all-features".into());
    }
    if !options.defaults {
        args.push("--no-default-features".into());
    }
    if !options.features.is_empty() {
        args.extend(["--features".into(), options.features.join(",")]);
    }
    if let Some(target) = &options.target {
        args.extend(["--target".into(), target.clone()]);
    }
    args
}

fn display(row: &Check) -> String {
    let mut s = if row.mask == 0 {
        "baseline".to_string()
    } else {
        row.changed.join(" + ")
    };
    if let Some(e) = row.observation.errors.first() {
        s.push_str(&format!(
            " · {}@{} {} at {}:{}",
            e.package, e.version, e.site.code, e.site.file, e.site.line
        ));
    }
    s
}

// Only call a reduced case a reproduction when the new diagnostic is still
// at the original source location in the very same locked registry client.
fn reduce(ctx: &Context<'_>, rows: &[Check], space: &Space) -> Result<Option<Value>> {
    if ctx.options.repair_budget == 0 {
        return Ok(None);
    }
    let Some(first) = rows
        .first()
        .filter(|r| r.observation.status == Status::Pass)
    else {
        return Ok(None);
    };
    let Some(last) = rows
        .iter()
        .find(|r| r.mask == space.full() && r.observation.status == Status::Fail)
    else {
        return Ok(None);
    };
    let Some(site) = last.observation.errors.iter().find(|e| {
        e.registry
            && e.site.code.starts_with('E')
            && e.target_kind
                .iter()
                .any(|kind| kind == "lib" || kind == "rlib")
            && space
                .fixed
                .iter()
                .any(|p| p.name == e.package && p.version == e.version)
    }) else {
        return Ok(None);
    };
    let name = format!("{}@{}", site.package, site.version);
    let mut options = ctx.options.clone();
    options.workspace = None;
    options.base_lock = None;
    options.from = None;
    options.client = Some(name.clone());
    options.features.clear();
    options.defaults = true;
    options.patch = false;
    options.all_targets = false;
    options.all_features = false;
    options.out = options.out.join("isolated");
    // The projection checks its own two endpoints. The workspace search has
    // already classified the interior. No need to repeat that whole search.
    options.budget = 2;
    let input = |r: &Check| {
        Lock::read(
            &ctx.options
                .out
                .join(r.project.as_ref().ok_or("missing checked lockfile")?)
                .join("Cargo.lock"),
        )
    };
    let result = super::isolate(options, input(first)?, input(last)?)?;
    let report: Value =
        serde_json::from_slice(&fs::read(ctx.options.out.join("isolated/diagnosis.json"))?)?;
    let same = result == 1
        && report["toolchain"]["cargo"] == version_at("cargo", &ctx.root)?
        && report["toolchain"]["rustc"] == version_at("rustc", &ctx.root)?
        && contains_site(&report["trials"][1]["errors"], &site.site);
    let repair = if same {
        report["investigation"]["repair"]["request"].clone()
    } else {
        Value::Null
    };
    Ok(Some(
        json!({"client":name,"matched":same,"report":"isolated/index.html","request":repair}),
    ))
}

fn contains_site(errors: &Value, site: &ErrorSite) -> bool {
    let expected = json!(site);
    errors.as_array().is_some_and(|a| a.contains(&expected))
}

fn save(out: &Path, data: &Value) -> Result<()> {
    fs::write(out.join("diagnosis.json"), serde_json::to_vec_pretty(data)?)?;
    fs::write(out.join("index.html"), crate::web::render(data)?)?;
    Ok(())
}

fn unresolved(ctx: &Context<'_>, mut doc: Value, reason: String) -> Result<i32> {
    doc["exit"] = json!(3);
    doc["trials"] = json!([]);
    doc["unresolved"] = json!(reason);
    save(&ctx.options.out, &doc)?;
    eprintln!(
        "Workspace comparison unresolved. {reason}\n{}",
        ctx.options.out.join("index.html").display()
    );
    Ok(3)
}

pub fn run(options: Options) -> Result<i32> {
    let root = workspace_root(options.workspace.as_ref().ok_or("missing workspace")?)?;
    let live = root.join("Cargo.lock");
    let selected = Lock::read(&live)
        .map_err(|e| format!("expected an existing Cargo.lock in {}. {e}", root.display()))?;
    let (baseline, old) = match &options.base_lock {
        Some(p) => ("supplied Cargo.lock".into(), Lock::read(p)?),
        None => git_lock(&root, options.from.as_deref().unwrap_or("HEAD"))?,
    };
    if options.client.is_some() {
        return super::isolate(options, old, selected);
    }
    let manifest = fs::read(root.join("Cargo.toml"))?;
    let source = fs::read(&live)?;
    ensure(
        String::from_utf8(source.clone())?.replace("\r\n", "\n") == selected.text,
        "working lockfile changed while reading",
    )?;
    let _lease = Lease::acquire(&options.out)?;
    let ctx = Context {
        options: &options,
        manifest,
        source,
        root,
        scratch: Scratch::new()?,
        args: scope(&options),
        origin: Package {
            name: "workspace".into(),
            version: String::new(),
            checksum: String::new(),
        },
    };
    let mut doc = json!({
        "schema":"branchline-diagnose/1","workspace":{"base":baseline,"args":ctx.args,"output":options.out.canonicalize()?,"offline":!options.online},
        "client":{"name":ctx.root.file_name().unwrap_or_default().to_string_lossy(),"version":""},
        "toolchain":{"cargo":version_at("cargo",&ctx.root)?,"rustc":version_at("rustc",&ctx.root)?},
        "budget":options.budget,"target":options.target,"audit":options.audit,
        "features":options.features,"defaults":options.defaults,
    });
    let setup = (|| -> Result<_> {
        ctx.check_override()?;
        let (a, _) = ctx.metadata(&ctx.scratch.0.join("original"), &old.text, true)?;
        let (b, _) = ctx.metadata(&ctx.scratch.0.join("updated"), &selected.text, true)?;
        let space = Space::infer(&a, &b, &ctx.origin)?;
        Ok((a, b, space))
    })();
    let (a, b, space) = match setup {
        Ok(x) => x,
        Err(e) => return unresolved(&ctx, doc, e.to_string()),
    };
    let names = space
        .axes
        .iter()
        .map(|a| a.name.clone())
        .collect::<Vec<_>>();
    println!(
        "Workspace · {} · {} combinations",
        ctx.root.display(),
        space.full() + 1
    );
    let mut search = Search::new(names);
    let mut rows = vec![];
    while rows.len() < options.budget {
        let Some(m) = search.next() else { break };
        let trial = ctx.run(&a, &b, &space, m).unwrap_or_else(|e| Check {
            mask: m,
            changed: selection(&space, m),
            project: None,
            command: None,
            paired: false,
            observation: Observation::unresolved(e),
        });
        ctx.unchanged()?;
        println!(
            "  {m:04x}  {:?}  {}",
            trial.observation.status,
            display(&trial)
        );
        if let Some(note) = &trial.observation.reason {
            eprintln!("  {note}");
        }
        search.record(m, trial.observation.status);
        rows.push(trial);
    }
    let coverage = search.finish();
    let baseline_ok = rows
        .first()
        .is_some_and(|r| r.observation.status == Status::Pass);
    let exit = coverage.exit(baseline_ok);
    let mut md=format!("# Workspace dependency update\n\nWorking sources and manifests are fixed. Baseline lockfile `{baseline}`. Each group moves as a unit. This report covers only these targets and toolchain. Commands use the original workspace root and the recorded report location.\n\n{} passing, {} failing, {} unresolved.\n",coverage.passed.count,coverage.failed.count,coverage.unresolved.count);
    let isolated = match reduce(&ctx, &rows, &space) {
        Ok(value) => value,
        Err(e) => {
            writeln!(md, "\nAn isolated reproduction could not be verified.")?;
            Some(json!({"matched":false,"reason":e.to_string()}))
        }
    };
    if let Some(proof) = &isolated {
        if proof["matched"] == true {
            println!(
                "Reduced to one published client · {}",
                proof["client"].as_str().unwrap_or_default()
            );
            writeln!(md,"\n[The same diagnostic occurs in an empty project](isolated/index.html). The isolated report checks its own dependency requests.")?;
        }
    }
    if options.patch {
        let patch = patch::investigate(&ctx, &rows, &space, isolated.as_ref())?;
        if patch["verified"] == true {
            let path = options.out.join("workspace.patch");
            let command = apply_command(&ctx.root, &path)?;
            let checked = &patch["validation"]["coverage"];
            let counts = format!(
                "{} passed · {} failed · {} unresolved",
                checked["passed"]["count"],
                checked["failed"]["count"],
                checked["unresolved"]["count"]
            );
            println!("Verified patch for the full update · {}\n  {command}\nWith edited manifests · {counts}",path.display());
            writeln!(md,"\n## Keep the updated versions\n\n[Review the workspace patch](workspace.patch). It passed a clean build after Git applied it in a private copy. Reversing it restored the recorded errors. The registry versions and checksums stayed fixed. The working files have not been edited.\n\nWith edited manifests · {counts}. Only the full update was tested by applying the entire diff. Other selections use the edited manifests with their own locks.\n\nCheck whether the diff still applies before reviewing it.\n\n```sh\n{command}\n```")?;
            writeln!(md,"\n## Keep the updated versions\n\n[Review the workspace patch](workspace.patch). It passed a clean build after Git applied it in a private copy. Reversing it restored the recorded errors. The registry versions and checksums stayed fixed. The working files have not been edited.")?;
        } else if let Some(reason) = patch["reason"].as_str() {
            println!("No verified workspace patch · {reason}");
            writeln!(md, "\nNo verified workspace patch. {reason}")?;
        }
        doc["patch"] = patch;
    }
    for mask in &coverage.minimal_failures {
        let line = format!(
            "Minimal failing update · {}",
            selection(&space, *mask).join(" + ")
        );
        println!("{line}");
        writeln!(md, "\n- {line}")?;
    }
    for mask in &coverage.minimal_rollbacks {
        let change = selection(&space, space.full() ^ mask).join(" + ");
        let case = rows
            .iter()
            .find(|r| r.mask == *mask)
            .ok_or("missing rollback case")?;
        let command = case.command.as_ref().ok_or("missing rollback command")?;
        println!("Verified rollback · {change} · cases/{mask:04x}/Cargo.lock");
        writeln!(md,"\n## Revert {change}\n\nRun this check from the workspace root without changing the current lockfile.\n\n```sh\n{command}\n```")?;
    }
    writeln!(md, "\n## Recorded checks\n")?;
    for t in &rows {
        writeln!(md, "- **{:?}** · {}", t.observation.status, display(t))?;
        if let Some(p) = &t.project {
            writeln!(md, "  [Cargo.lock]({p}/Cargo.lock)")?;
        }
    }
    ctx.unchanged()?;
    doc["groups"] = json!(space.axes);
    doc["fixed"] = json!(space.fixed);
    doc["conservative"] = json!(space.conservative);
    doc["trials"] = json!(rows);
    doc["coverage"] = json!(coverage);
    doc["isolated"] = json!(isolated);
    doc["exit"] = json!(exit);
    fs::write(options.out.join("README.md"), md)?;
    save(&options.out, &doc)?;
    println!(
        "Workspace · {} passed · {} failed · {} unresolved\n{}",
        coverage.passed.count,
        coverage.failed.count,
        coverage.unresolved.count,
        options.out.join("index.html").display()
    );
    Ok(exit)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reduction_keeps_exact_diagnostic_text_and_module() {
        let metadata = json!({
            "packages":[{"id":"reader","name":"reader","version":"1.0.0","source":"registry","manifest_path":"/registry/reader/Cargo.toml"}],
            "workspace_members":["application"]
        });
        let prefix = "x".repeat(420);
        let event = json!({"reason":"compiler-message","package_id":"reader","target":{"name":"reader","kind":["lib"]},
            "message":{"level":"error","message":format!("{prefix}A"),"code":{"code":"E0425"},
            "spans":[{"file_name":"/registry/reader/src/a/mod.rs","line_start":9,"column_start":7,"is_primary":true}]}});
        let log = format!(
            "{event}\n{}",
            json!({"reason":"build-finished","success":false})
        );
        let observed = events(&log, 101, &metadata, Path::new("/work")).unwrap();
        let site = &observed.errors[0].site;
        assert_eq!(site.message, format!("{prefix}A"));
        assert_eq!(site.file, "src/a/mod.rs");
        let mut errors = json!([site]);
        assert!(contains_site(&errors, site));
        errors[0]["file"] = json!("src/b/mod.rs");
        assert!(!contains_site(&errors, site));
        errors[0]["file"] = json!(site.file);
        errors[0]["message"] = json!(format!("{prefix}B"));
        assert!(!contains_site(&errors, site));
    }
}
