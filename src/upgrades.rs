//! Diagnose interactions that appear only after several locked releases change.
mod axes;
mod build;
mod hints;
mod lock;
mod providers;
mod repair;
mod search;
mod units;
mod workspace;
pub(crate) use workspace::REPLAY_ENV;

use crate::{
    compiler::{version_at, Scratch, Status},
    model::valid_name,
    output::Lease,
    Result,
};
use axes::{Graph, Space};
use build::{Builder, Outcome};
use lock::{Lock, Package};
use search::Search;
use serde::Serialize;
use std::{
    fmt::Write,
    fs,
    path::PathBuf,
    time::{SystemTime, UNIX_EPOCH},
};

fn ensure(condition: bool, details: &str) -> Result<()> {
    if condition {
        Ok(())
    } else {
        Err(details.to_string().into())
    }
}

#[derive(Clone)]
struct Options {
    input: [PathBuf; 2],
    workspace: Option<PathBuf>,
    from: Option<String>,
    base_lock: Option<PathBuf>,
    all_targets: bool,
    patch: bool,
    all_features: bool,
    out: PathBuf,
    client: Option<String>,
    defaults: bool,
    features: Vec<String>,
    target: Option<String>,
    online: bool,
    audit: bool,
    budget: usize,
    repair_budget: usize,
    timeout: u64,
}

fn path(s: &str) -> PathBuf {
    let p = PathBuf::from(s);
    if p.is_dir() {
        p.join("Cargo.lock")
    } else {
        p
    }
}

impl Options {
    fn parse(args: impl Iterator<Item = String>) -> Result<Self> {
        let mut paths = vec![];
        let mut workspace = None;
        let mut from = None;
        let mut base_lock = None;
        let mut all_targets = false;
        let mut patch = false;
        let mut all_features = false;
        let mut out = None;
        let mut client = None;
        let mut defaults = true;
        let mut features = vec![];
        let mut online = false;
        let mut audit = false;
        let mut target = None;
        let mut budget = 64;
        let mut repair_budget = 16;
        let mut timeout = 300;
        let mut seen = std::collections::BTreeSet::new();
        let mut args = args.peekable();
        while let Some(s) = args.next() {
            if !s.starts_with('-') {
                paths.push(path(&s));
                continue;
            }
            ensure(seen.insert(s.clone()), "repeated diagnose option")?;
            let mut value = || {
                args.next()
                    .filter(|v| !v.starts_with('-') && !v.is_empty())
                    .ok_or_else(|| format!("{s} requires a value"))
            };
            match s.as_str() {
                "--out" => out = Some(PathBuf::from(value()?)),
                "--client" => client = Some(value()?),
                "--workspace" => workspace = Some(PathBuf::from(value()?)),
                "--base-lock" => base_lock = Some(path(&value()?)),
                "--from" => from = Some(value()?),
                "--all-targets" => all_targets = true,
                "--all-features" => all_features = true,
                "--no-default-features" => defaults = false,
                "--features" => {
                    for name in value()?.split(',') {
                        ensure(valid_name(name), "invalid client feature")?;
                        features.push(name.to_owned());
                    }
                }
                "--online" => online = true,
                "--audit" => audit = true,
                "--patch" => patch = true,
                "--target" => {
                    let v = value()?;
                    ensure(valid_name(&v), "invalid target triple")?;
                    target = Some(v);
                }
                "--budget" => budget = value()?.parse()?,
                "--repair-budget" => repair_budget = value()?.parse()?,
                "--timeout" => timeout = value()?.parse()?,
                _ => return Err(format!("unknown diagnose option {s}").into()),
            }
        }
        ensure(
            budget <= 4096 && timeout > 0,
            "use a budget of 0 to 4096 trials and positive timeout",
        )?;
        ensure(
            repair_budget <= 128,
            "the feature search supports up to 128 candidate requests",
        )?;
        features.sort();
        features.dedup();
        ensure(
            from.is_none() || base_lock.is_none(),
            "choose --from or --base-lock",
        )?;
        ensure(
            !all_features || (defaults && features.is_empty()),
            "use --all-features by itself",
        )?;
        let input = if paths.is_empty() {
            if workspace.is_none() {
                workspace = Some(std::env::current_dir()?);
            }
            Default::default()
        } else {
            ensure(
                workspace.is_none() && from.is_none() && base_lock.is_none(),
                "use either the current workspace or two explicit lockfiles",
            )?;
            paths
                .try_into()
                .map_err(|_| "diagnose expects a workspace or a pair of lockfiles")?
        };
        ensure(
            workspace.is_some() && client.is_none() || (!all_targets && !all_features),
            "--all-targets and --all-features require a workspace check",
        )?;
        ensure(
            !patch || (workspace.is_some() && client.is_none() && repair_budget > 0),
            "--patch requires a workspace check and a positive repair budget",
        )?;
        let out = out.unwrap_or_else(|| {
            PathBuf::from(format!(
                ".branchline/diagnose-{}",
                SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .unwrap_or_default()
                    .as_nanos()
            ))
        });
        Ok(Self {
            input,
            workspace,
            from,
            base_lock,
            all_targets,
            patch,
            all_features,
            out,
            client,
            defaults,
            features,
            online,
            audit,
            budget,
            repair_budget,
            timeout,
            target,
        })
    }

    fn select(&self, a: &Lock, b: &Lock) -> Result<Package> {
        let selected = match &self.client {
            Some(label) => {
                let (name, version) = label
                    .split_once('@')
                    .map_or((label.as_str(), None), |(n, v)| (n, Some(v)));
                let mut candidates = a.packages.keys().filter(|p| {
                    p.name == name
                        && version.is_none_or(|v| p.version == v)
                        && b.packages.contains_key(p)
                });
                let item = candidates
                    .next()
                    .ok_or("client must occur with the same version and checksum in both inputs")?;
                ensure(
                    candidates.next().is_none(),
                    "multiple possible client versions, use --client NAME@VERSION",
                )?;
                item
            }
            None => {
                let help="use --client NAME@VERSION to choose one unchanged registry library in both lockfiles";
                let inferred = a.infer().ok_or(help)?;
                ensure(b.infer() == Some(inferred), help)?;
                inferred
            }
        };
        Ok(selected.clone())
    }
}

#[derive(Serialize)]
struct Trial {
    mask: u64,
    changed: Vec<String>,
    project: Option<String>,
    client_features: Vec<String>,
    #[serde(skip)]
    units: std::collections::BTreeMap<Package, units::Unit>,
    paired: bool,
    #[serde(flatten)]
    result: Outcome,
}

fn selection(space: &Space, mask: u64) -> Vec<String> {
    space
        .axes
        .iter()
        .enumerate()
        .filter(|(i, _)| mask & (1 << i) != 0)
        .map(|(_, a)| a.name.clone())
        .collect()
}

fn trial(builder: &Builder<'_>, space: &Space, a: &Graph, b: &Graph, mask: u64) -> Result<Trial> {
    let (seed, expected) = space.assemble(a, b, mask);
    let mut trial = Trial {
        mask,
        changed: selection(space, mask),
        project: None,
        client_features: vec![],
        units: Default::default(),
        paired: false,
        result: Outcome::unknown("unverified"),
    };
    let label = format!("lock-{mask:04x}");
    let checked = builder.check(
        &label,
        &seed,
        &expected,
        &builder.target(),
        mask == 0 || mask == space.full(),
    );
    let (observed, lock, flags) = match checked {
        Ok(p) => p,
        Err(reason) => {
            trial.result = Outcome::unknown(reason);
            return Ok(trial);
        }
    };
    trial.client_features = flags.flags.clone();
    let project = format!("cases/{mask:04x}");
    builder.project(&builder.options.out.join(&project), &lock.text)?;
    trial.project = Some(project);
    if observed.status == Status::Fail || builder.options.audit || mask == 0 {
        let clean = Scratch::new()?;
        let again = builder.check(
            &format!("repeat-{label}"),
            &lock.text,
            &expected,
            &clean.0.join("target"),
            true,
        );
        match again {
            Ok((repeat, confirm, active))
                if observed == repeat && confirm.text == lock.text && flags == active =>
            {
                trial.paired = true
            }
            Ok(_) => {
                trial.result = Outcome::unknown("clean reproduction disagreed");
                return Ok(trial);
            }
            Err(e) => {
                trial.result = Outcome::unknown(format!("clean reproduction incomplete. {e}"));
                return Ok(trial);
            }
        }
    }
    trial.units = flags.units;
    trial.result = observed;
    Ok(trial)
}

fn describe(
    rows: &[Trial],
    map: &search::Map,
    space: &Space,
    package: &Package,
    opt: &Options,
) -> Result<String> {
    let mut s = format!("# Dependency changes affecting `{}`\n\n", package.label());
    let report = |dest| rows.iter().find(|r| r.mask == dest);
    let original = report(0)
        .map(|r| r.result.status)
        .unwrap_or(Status::Unknown);
    let updated = report(space.full())
        .map(|r| r.result.status)
        .unwrap_or(Status::Unknown);
    writeln!(s,"Baseline {original:?}. Full update {updated:?}. {} passing, {} failing and {} unresolved combinations.\n",
        map.passed.count,map.failed.count,map.unresolved.count)?;
    if original != Status::Pass {
        writeln!(
            s,
            "The baseline did not pass. No regression or rollback is certified.\n"
        )?;
    }
    if space.conservative {
        writeln!(s,"Some changes could not be assigned to separate releases. The entire difference is one group.\n")?;
    }
    writeln!(s, "## Release groups\n")?;
    let labels = |ps: &[Package]| ps.iter().map(|p| p.label()).collect::<Vec<_>>().join(", ");
    for axis in &space.axes {
        writeln!(
            s,
            "- **{}** switches `{}` to `{}`",
            axis.name,
            labels(&axis.before),
            labels(&axis.after)
        )?;
    }
    writeln!(s,"\n{} further registry packages have the same identities in every tested graph. Each group moves together in this experiment. Minimality applies to these groups only.\n", space.fixed.len())?;
    for (ids, title, rollback) in [
        (
            &map.minimal_failures,
            "Smallest failing sets under inclusion",
            false,
        ),
        (
            &map.minimal_rollbacks,
            "Verified rollbacks under inclusion",
            true,
        ),
        (
            &map.possible_failures,
            "Failing sets with unchecked subsets",
            false,
        ),
        (
            &map.possible_rollbacks,
            "Passing rollbacks with unchecked subsets",
            true,
        ),
    ] {
        if ids.is_empty() {
            continue;
        }
        writeln!(s, "## {title}\n")?;
        for m in ids {
            let chosen = selection(space, if rollback { space.full() ^ m } else { *m });
            let operation = if rollback { "Revert" } else { "Update" };
            writeln!(
                s,
                "- {operation} **{}**. [Locked case](cases/{m:04x}/Cargo.toml)",
                chosen.join(" and ")
            )?;
        }
        writeln!(s)?;
    }
    writeln!(s,"## Ordinary Cargo checks\n\nThe client is a library dependency of an empty crate. Run from this report directory in a trusted environment. Features are fixed by the manifest. Use the same Rust version and target. A registry connection or populated Cargo cache is needed.\n")?;
    let target = opt
        .target
        .as_ref()
        .map(|t| format!(" --target {t}"))
        .unwrap_or_default();
    for row in rows {
        let flags = if row.changed.is_empty() {
            "baseline".to_owned()
        } else {
            row.changed.join(", ")
        };
        writeln!(s, "- **{:?}** with {flags}", row.result.status)?;
        if let Some(e) = row.result.errors.first() {
            writeln!(
                s,
                "  - {} in `{}:{}:{}`",
                e.code,
                e.file.replace('`', ""),
                e.line,
                e.column
            )?;
        }
        if let Some(p) = &row.project {
            writeln!(
                s,
                "  - `{REPLAY_ENV} CARGO_TARGET_DIR={p}/target cargo --config 'resolver.lockfile-path=\"{p}/Cargo.lock\"' check --lib --locked{target} --manifest-path {p}/Cargo.toml`"
            )?;
        }
    }
    writeln!(s,"\nSee `diagnosis.json` for diagnostics, unresolved reasons and decision nodes. The conditions classify only the recorded client, feature request, target and toolchain. No assumption of monotonicity is used.")?;
    Ok(s)
}

pub fn run(args: impl Iterator<Item = String>) -> Result<i32> {
    let options = Options::parse(args)?;
    if options.workspace.is_some() {
        return workspace::run(options);
    }
    let a = Lock::read(&options.input[0])?;
    let b = Lock::read(&options.input[1])?;
    isolate(options, a, b)
}

fn isolate(options: Options, a: Lock, b: Lock) -> Result<i32> {
    let package = options.select(&a, &b)?;
    let hold = Lease::acquire(&options.out)?;
    let builder = Builder::new(&options, package.clone())?;
    let toolchain = version_at("rustc", &builder.scratch.0)?;
    let cargo = version_at("cargo", &builder.scratch.0)?;
    let versions = serde_json::json!({"rustc":toolchain,"cargo":cargo});
    let endpoints = (|| -> Result<_> {
        let left = builder.project_endpoint("before", &a)?;
        let right = builder.project_endpoint("after", &b)?;
        let space = Space::infer(&left, &right, &package)?;
        Ok((left, right, space))
    })();
    let (left, right, space) = match endpoints {
        Ok(d) => d,
        Err(e) => {
            let unknown = serde_json::json!({"schema":"branchline-diagnose/1","client":package,"toolchain":versions,
                "exit":3,"unresolved":e.to_string(),"trials":[]});
            fs::write(
                options.out.join("diagnosis.json"),
                serde_json::to_vec_pretty(&unknown)?,
            )?;
            fs::write(
                options.out.join("index.html"),
                crate::web::render(&unknown)?,
            )?;
            eprintln!("{} · unresolved. {e}", package.label());
            return Ok(3);
        }
    };
    let mut search = Search::new(space.axes.iter().map(|a| a.name.clone()).collect());
    let mut rows = vec![];
    println!(
        "{} · {} release group{} · {} combinations",
        package.label(),
        space.axes.len(),
        if space.axes.len() == 1 { "" } else { "s" },
        space.full() + 1
    );
    while rows.len() < options.budget {
        let Some(mask) = search.next() else {
            break;
        };
        let observed = trial(&builder, &space, &left, &right, mask)?;
        let detail = observed
            .result
            .errors
            .first()
            .map(|d| format!("{} at {}:{}", d.code, d.file, d.line))
            .unwrap_or_default();
        println!(
            "  {mask:04x}  {:?}  {}  {detail}",
            observed.result.status,
            if mask == 0 {
                "baseline".to_owned()
            } else {
                observed.changed.join(" + ")
            }
        );
        if let Some(why) = &observed.result.reason {
            eprintln!("  {why}");
        }
        search.record(mask, observed.result.status);
        rows.push(observed);
    }
    let map = search.finish();
    let baseline = rows
        .first()
        .is_some_and(|r| r.result.status == Status::Pass);
    let status = if baseline && map.failed.count > 0 {
        1
    } else if map.unresolved.count > 0 || !baseline {
        3
    } else {
        0
    };
    let mut markdown = describe(&rows, &map, &space, &package, &options)?;
    let investigation = repair::investigate(&builder, &rows, space.full())?;
    let providers = investigation
        .as_ref()
        .and_then(|d| d.repair.as_ref())
        .map(|proof| providers::inspect(&builder, &rows, proof))
        .unwrap_or_default();
    if let Some(record) = &investigation {
        writeln!(markdown, "\n## Feature requests for the complete update\n")?;
        if let Some(proof) = &record.repair {
            let pkg = &proof.request;
            let flags = pkg.features.join(", ");
            let scope = if proof.baseline.is_some() {
                "both the baseline and the update"
            } else {
                "the update only"
            };
            println!(
                "Verified feature request · {}@{} [{}] · {scope}",
                pkg.package, pkg.version, flags
            );
            writeln!(markdown,"The request below compiled with {scope}. Review the appropriate dependency edge before adopting it. The lock retains every package identity. Withdrawal restored the original error.\n")?;
            writeln!(markdown,"```toml\n[dependencies]\nbranchline_restore = {{ package = \"{}\", version = \"={}\", default-features = false, features = {} }}\n```\n",pkg.package,pkg.version,serde_json::to_string(&pkg.features)?)?;
            for d in std::iter::once(&proof.updated)
                .chain(proof.baseline.iter())
                .chain(&proof.omissions)
            {
                let target = options
                    .target
                    .as_ref()
                    .map(|t| format!(" --target {t}"))
                    .unwrap_or_default();
                writeln!(markdown,"- **{:?}** · `cargo check --locked --lib{target} --manifest-path {}/Cargo.toml`",d.outcome.status,d.project)?;
            }
            if !proof.omissions.is_empty() {
                writeln!(
                    markdown,
                    "\nEvery one-feature omission failed. A different combination might work."
                )?;
            }
        } else {
            writeln!(markdown,"No verified explicit feature request in {} candidate checks. See `investigation` in the JSON report.",record.attempts.len())?;
        }
    }
    if !providers.is_empty() {
        writeln!(markdown, "\n## Which dependency requested the feature?\n")?;
        for source in &providers {
            let requesters = match source.active {
                Some(true) => source.requesters.join(", "),
                Some(false) => "No active request".into(),
                None => "Unknown".into(),
            };
            writeln!(
                markdown,
                "- Case `{:04x}` · `{}` · {}",
                source.mask, source.feature, requesters
            )?;
        }
    }
    fs::write(options.out.join("README.md"), markdown)?;
    let export = serde_json::json!({
        "schema":"branchline-diagnose/1","client":package,"toolchain":versions,
        "target":options.target,"features":options.features,"defaults":options.defaults,
        "audit":options.audit,"budget":options.budget,"repair_budget":options.repair_budget,"investigation":investigation,"providers":providers,
        "endpoints":[a.packages.len(),b.packages.len()],
        "groups":space.axes,"fixed":space.fixed,"conservative":space.conservative,
        "trials":rows,"coverage":map,"exit":status
    });
    let bytes = serde_json::to_vec_pretty(&export)?;
    fs::write(options.out.join("diagnosis.json"), &bytes)?;
    fs::write(options.out.join("index.html"), crate::web::render(&export)?)?;
    for mask in &map.minimal_failures {
        println!(
            "Minimal failing update · {}",
            selection(&space, *mask).join(" + ")
        );
    }
    for mask in &map.minimal_rollbacks {
        println!(
            "Verified rollback · {}",
            selection(&space, space.full() ^ mask).join(" + ")
        );
    }
    println!(
        "{} passed · {} failed · {} unresolved\n{}",
        map.passed.count,
        map.failed.count,
        map.unresolved.count,
        options.out.join("index.html").display()
    );
    drop(hold);
    Ok(status)
}
