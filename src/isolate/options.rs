use super::trees;
use crate::{
    cli::check_driver,
    compiler::Scratch,
    conditional,
    model::{Family, Plan},
    Result,
};
use serde_json::json;
use std::{
    collections::BTreeMap,
    env,
    io::{BufRead, BufReader, Read, Write},
    path::{Component, Path, PathBuf},
    process::{Command, Stdio},
    time::{SystemTime, UNIX_EPOCH},
};

pub(super) struct Options {
    pub before: PathBuf,
    pub after: PathBuf,
    pub commit: Option<String>,
    pub source_only: bool,
    pub hunks: bool,
    pub items: bool,
    pub allow_script: bool,
    pub patch: bool,
    pub split: Vec<String>,
    pub witness: Option<super::witness::Witness>,
    _snapshot: Option<Scratch>,
    pub probe: String,
    pub out: PathBuf,
    pub driver: Option<PathBuf>,
    pub audit: bool,
    pub direct: bool,
    pub projects: bool,
    pub online: bool,
    pub defaults: bool,
    pub budget: usize,
    pub timeout: u64,
    vary: Vec<String>,
    features: Vec<String>,
    support: String,
    targets: Vec<String>,
}

impl Options {
    pub fn family(&self, package: &str) -> Result<Family> {
        if self.witness.as_ref().is_some_and(|w| w.package != package) {
            return Err("the witness names another library".into());
        }
        let mut forward = BTreeMap::new();
        for k in &self.features {
            if forward.insert(k, "true").is_some() {
                return Err(format!("repeated feature {k}").into());
            }
        }
        for k in &self.vary {
            if forward.insert(k, k.as_str()).is_some() {
                return Err(format!("repeated feature {k}").into());
            }
        }
        let plan: Plan = serde_json::from_value(json!({
            "schema":1,"package":package,
            "revisions":[{"id":"before","path":self.before},{"id":"after","path":self.after}],
            "targets":self.targets,"support":self.support,"features":self.vary,
            "forward":forward,"default_features":self.defaults,
            "probes":[{"id":"usage","body":self.probe}]
        }))?;
        Family::compile(plan, Path::new("."))
    }
}

fn git(root: &Path, args: &[&str]) -> Result<Vec<u8>> {
    let r = Command::new("git").current_dir(root).args(args).output()?;
    if !r.status.success() {
        return Err(format!(
            "Git could not read the requested tree at {}",
            root.display()
        )
        .into());
    }
    Ok(r.stdout)
}

fn object_id(s: &str) -> bool {
    matches!(s.len(), 40 | 64) && s.bytes().all(|c| c.is_ascii_hexdigit())
}

// No Git checkout, worktree registration, smudge filters or archive extraction.
// The comparison varies only src/. Cargo.toml must be byte-identical. All
// non-source inputs outside this scope stay at their working-tree values.
pub(super) fn from_commit(
    root: &Path,
    reference: &str,
    allow_script: bool,
    complete: bool,
) -> Result<(Scratch, String)> {
    let id = String::from_utf8(git(
        root,
        &[
            "rev-parse",
            "--verify",
            "--end-of-options",
            &format!("{reference}^{{commit}}"),
        ],
    )?)?;
    let id = id.trim();
    if !object_id(id) {
        return Err("invalid Git object identity".into());
    }
    let (list, mut files) = if complete {
        (
            git(root, &["ls-tree", "-rlz", id, "--", "."])?,
            conditional::Files::new(),
        )
    } else {
        let mut working = conditional::isolation_snapshot(root, allow_script)?;
        working.retain(|p, _| !p.starts_with("src/") && p != "Cargo.toml" && p != "build.rs");
        (
            git(
                root,
                &["ls-tree", "-rlz", id, "--", "src", "Cargo.toml", "build.rs"],
            )?,
            working,
        )
    };
    let mut entries = vec![];
    let mut left = conditional::PER_TREE as usize;
    for line in list.split(|b| *b == 0).filter(|l| !l.is_empty()) {
        let line = std::str::from_utf8(line)?;
        let (header, path) = line.split_once('\t').ok_or("invalid Git entry")?;
        let fields: Vec<_> = header.split_whitespace().collect();
        if fields.len()!=4 || !matches!(fields[0],"100644"|"100755") || fields[1]!="blob" || !object_id(fields[2])
            || path.chars().any(char::is_control) || !Path::new(path).components().all(|c|matches!(c, Component::Normal(s) if !matches!(s.to_str(),Some(".git"|".cargo"|".branchline"|".env")) && !s.to_string_lossy().starts_with(".env.")))
            || path.contains('\\') || path.starts_with("target/") || path=="build.rs" && !allow_script
            || !(complete || path.starts_with("src/") || path=="Cargo.toml" || allow_script && path=="build.rs") {
            return Err("unsupported Git source, build script or path".into());
        }
        let size: usize = fields[3].parse()?;
        left = left
            .checked_sub(size)
            .and_then(|v| v.checked_sub(256))
            .ok_or("Git sources exceed 64 MiB")?;
        entries.push((fields[2], size, path));
    }
    let mut child = Command::new("git")
        .current_dir(root)
        .args(["cat-file", "--batch"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()?;
    let result = (|| -> Result<()> {
        let mut input = child.stdin.take().ok_or("could not send Git object list")?;
        let mut output = BufReader::new(child.stdout.take().ok_or("could not read Git objects")?);
        for (hash, size, name) in entries {
            writeln!(input, "{hash}")?;
            input.flush()?;
            let mut header = String::new();
            output.read_line(&mut header)?;
            if header != format!("{hash} blob {size}\n") {
                return Err("Git object changed".into());
            }
            let mut bytes = vec![0; size];
            output.read_exact(&mut bytes)?;
            let mut end = [0];
            output.read_exact(&mut end)?;
            if end != *b"\n" || files.insert(name.to_string(), bytes.into()).is_some() {
                return Err("invalid Git blob".into());
            }
        }
        Ok(())
    })();
    let status = child.wait()?;
    result?;
    if !status.success() {
        return Err("incomplete Git tree".into());
    }
    let scratch = Scratch::new()?;
    trees::write(&scratch.0.join("before"), &files)?;
    Ok((scratch, id.to_string()))
}

pub(super) fn parse(args: impl Iterator<Item = String>) -> Result<Options> {
    let mut patch = false;
    let mut inputs = vec![];
    let mut allow_script = false;
    let (mut hunks, mut items, mut split) = (false, false, vec![]);
    let (mut probe, mut out, mut driver, mut reference) = (None, None, None, None);
    let (mut direct, mut audit, mut online, mut projects, mut defaults) =
        (false, false, false, true, true);
    let (mut timeout, mut budget) = (300u64, 256usize);
    let mut vary = vec![];
    let mut features = vec![];
    let mut targets = vec![];
    let mut support = String::from("true");
    let (mut source_only, mut witness) = (false, None);
    let mut args = args.peekable();
    while let Some(a) = args.next() {
        let mut next = || args.next().ok_or_else(|| format!("expected value for {a}"));
        match a.as_str() {
            "--from" if reference.is_none() => reference = Some(next()?),
            "--probe" if probe.is_none() => probe = Some(next()?),
            "--witness" if witness.is_none() => {
                witness = Some(super::witness::Witness::load(&next()?)?)
            }
            "--source-only" => source_only = true,
            "--hunks" => hunks = true,
            "--items" => items = true,
            "--allow-build-script" => {
                allow_script = true;
                direct = true;
            }
            "--patch" => patch = true,
            "--split" => split.push(next()?),
            "--driver" if driver.is_none() => driver = Some(PathBuf::from(next()?).canonicalize()?),
            "--out" if out.is_none() => out = Some(PathBuf::from(next()?)),
            "--audit" => audit = true,
            "--direct" => direct = true,
            "--online" => online = true,
            "--no-projects" => projects = false,
            "--no-default-features" => defaults = false,
            "--vary" => vary.extend(next()?.split(',').map(str::to_owned)),
            "--features" => features.extend(next()?.split(',').map(str::to_owned)),
            "--support" => support = next()?,
            "--target" => targets.push(next()?),
            "--budget" => budget = next()?.parse()?,
            "--timeout" => timeout = next()?.parse()?,
            arg if !arg.starts_with('-') => inputs.push(PathBuf::from(arg).canonicalize()?),
            _ => return Err(format!("unknown or repeated isolate option {a}").into()),
        }
    }
    if items && (hunks || !split.is_empty()) {
        return Err(
            "--items selects Rust declarations across all changed files. Omit --hunks and --split."
                .into(),
        );
    }
    if budget == 0 || budget > 4096 || timeout == 0 || vary.len() > 8 || targets.len() > 16 {
        return Err("isolate supports 1 to 4096 checks, a positive timeout, at most 8 varying features and 16 targets".into());
    }
    if let Some(w) = &witness {
        if probe.is_some()
            || !defaults
            || !features.is_empty()
            || !vary.is_empty()
            || !targets.is_empty()
            || support != "true"
        {
            return Err("--witness imports the failing caller, defaults, features and target. Omit overrides.".into());
        }
        probe = Some(w.caller.clone());
        defaults = w.defaults;
        features = w.features.clone();
        targets.push(w.target.clone());
    }
    let probe = probe
        .filter(|s| !s.trim().is_empty())
        .ok_or("pass --probe with Rust statements using the dependency as api")?;
    if targets.is_empty() {
        targets.push("host".into());
    }
    if direct && driver.is_some() {
        return Err("--direct and --allow-build-script exclude --driver".into());
    }
    if let Some(d) = driver.as_deref() {
        check_driver(d)?;
    } else if !direct {
        let candidate = env::current_exe()?.with_file_name("branchline-driver");
        if candidate.is_file() && check_driver(&candidate).is_ok() {
            driver = Some(candidate);
        }
    }
    let mut snapshot = None;
    let (before, after, commit) = match inputs.as_slice() {
        [a, b] if reference.is_none() => (a.clone(), b.clone(), None),
        [] | [_] => {
            let root = inputs.pop().unwrap_or(env::current_dir()?.canonicalize()?);
            let (saved, id) = from_commit(
                &root,
                reference.as_deref().unwrap_or("HEAD"),
                allow_script,
                false,
            )?;
            let path = saved.0.join("before");
            snapshot = Some(saved);
            (path, root, Some(id))
        }
        _ => return Err("use isolate BEFORE AFTER, or isolate [ROOT] [--from REF]".into()),
    };
    let out = out.unwrap_or_else(|| {
        PathBuf::from(".branchline").join(format!(
            "edits-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos()
        ))
    });
    Ok(Options {
        before,
        after,
        commit,
        source_only,
        hunks,
        items,
        allow_script,
        patch,
        split,
        witness,
        _snapshot: snapshot,
        probe,
        out,
        driver,
        direct,
        audit,
        projects,
        online,
        defaults,
        budget,
        timeout,
        vary,
        features,
        support,
        targets,
    })
}
