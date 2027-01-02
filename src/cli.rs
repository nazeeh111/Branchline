use crate::{
    compiler::{self, Runner, Settings},
    engine, evidence,
    model::Family,
    report, Result,
};
use std::{
    env,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

const HELP: &str = "\
Branchline  ·  compare downstream Rust builds across release candidates

  branchline init --baseline DIR --candidate DIR --downstream DIR --out DIR
    [--package NAME] [--powerset | --features A,B] [--defaults on|off|both] [--target TRIPLE]
    Repeat --candidate, --downstream or --target to include more inputs.
  branchline dispatch BEFORE AFTER [ALTERNATIVE ...] --downstream CLIENT [--driver PATH]
    [--vary A,B] [--features C] [--support EXPR] [--target TRIPLE] [--no-default-features]
    [--migrate] [--max-checks N] [--allow-build-script] [--out DIR]
    Compare method selection even when every build passes. Use a matching nightly driver.
    Repeat --downstream for more clients. A Git checkout with --from REF also works.
  branchline preflight [BEFORE AFTER | ROOT --from REF] [--out DIR]
    [--downstream CLIENT ... | --caller 'RUST STATEMENTS' ...] [--discover] [--syntax]
    [--features A,B] [--vary C,D] [--support EXPR] [--no-default-features]
    [--target TRIPLE] [--max-checks N] [--max-witnesses N] [--trace-budget N]
    [--allow-build-script] [--driver PATH]
    Audit two releases and test a combined rollback across all working callers.
    Discover from Rust source on stable or expanded rustdoc on nightly. --syntax forces source.
    Repeat --caller to supply your own callers. Add --discover to check both sets.
    Or repeat --downstream for complete Cargo libraries. Feature flags then select client
    features. --trace-budget bounds the joint search (64 checks) or each caller trace (8).
    --migrate also tests client edits across both releases. A local adapter may include
    baseline code. Review behavior and licensing before applying any patch.
    The output includes copies of the trusted inputs. Keep private code private.
  branchline isolate [BEFORE AFTER | ROOT --from REF] [--source-only]
    (--probe 'RUST STATEMENTS' | --witness DIR) [--split src/FILE.rs | --hunks | --items] [--patch]
    [--features A,B] [--vary C,D] [--support EXPR] [--no-default-features]
    [--target TRIPLE] [--driver PATH | --direct] [--audit] [--budget N]
    [--out DIR] [--no-projects] [--timeout SECONDS] [--online] [--allow-build-script]
    Find minimal breaking file combinations and rollbacks. Defaults to HEAD vs current src/.
    Use api:: to refer to the library or import a witnesses/0000 directory.
    --source-only holds the baseline manifest and non-library files fixed.
    Repeat --split for finer choices, or use --hunks on every changed Rust file.
    --allow-build-script permits a trusted root build.rs and forces individual builds.
    --items separates Rust declarations, including adjacent trait implementations.
    --patch rechecks joint rollbacks against the actual candidate and exports Git diffs.
  branchline reproduce [--json | --html FILE | CASE --out DIR]
  branchline diagnose [--workspace DIR] [--from GIT_REF | --base-lock FILE]
    [--all-targets] [--all-features] [--client NAME[@VERSION]] [--patch] [--out DIR]
    Check the workspace using the lockfile in HEAD and the current Cargo.lock.
    Add --patch to test dependency edits in private copies and export a verified Git diff.
  branchline diagnose BEFORE AFTER [--client NAME[@VERSION]] [--out DIR]
    [--features A,B] [--no-default-features] [--target TRIPLE] [--budget N]
    [--repair-budget N] [--timeout SECONDS] [--online] [--audit]
    Compare two Cargo.lock files or directories. Use --repair-budget 0 to skip feature probes.
  branchline plan PLAN.json
  branchline discover SEED.json --out DIR [--shadow] [--inference]
  branchline check PLAN.json [--out DIR] [OPTIONS]
  branchline explain REPORT CANDIDATE CONSUMER TARGET [FEATURE ...]
  branchline render REPORT --out FILE.html
  branchline frontier REPORT [--json]
  branchline suite REPORT [--max-search N] [--plans DIR] [--json]
  branchline history REPORT [--json]
  branchline trace REPORT [RUN [NODE]] [--json | --html FILE]
  branchline values REPORT [ITEM] [--json]
  branchline owners REPORT [NAME|KEY] [--json | --html FILE]

  --direct              Check each assignment with ordinary Cargo
  --share-features      Group equivalent Cargo and single-file feature requests
  --share-revisions     Validate generated queries on leaf revisions from rustc reads (--driver)
  --audit               Cross-check projections with ordinary Cargo
  --attribute           Test candidate edits in an isolated copy
  --repair              Test qualified trait calls and lost dependency features
  --incremental         Route corresponding revision batches through one rustc cache
  --family-cache        Share a private rustc cache across feature requests per target
  --driver PATH         Use the pinned nightly driver for guarded rustc queries
  --trace-queries       Map guards onto rustc dependencies (--driver and --incremental)
  --trace-projects      Record actual library function queries using --driver
  --locality            Visit a nearest pending feature request in the shared project cache
  --profile-queries     Record rustc query events (requires nightly)
  --observe-types       Compare method result categories and test stronger clients (--driver)
  --online              Allow Cargo network access (offline by default)
  --cargo-only          Ask Cargo to drive even small refinement checks
  --max-checks N        Compilation budget including witnesses (2000)
  --max-contexts N      Dependency feature partitions (256)
  --max-direct N        Per-phase pointwise check ceiling (1024)
  --max-witnesses N     Paired witness ceiling (64)
  --max-reductions N    Statement deletion attempts per witness (20)
  --timeout SECONDS     Per Cargo process limit (600)

Exit 0 resolved, 1 confirmed break or observed dispatch difference, 2 invalid input or system error,
3 incomplete, 4 audit mismatch. Use trusted sources only. Cargo runs build scripts.";

pub(crate) fn check_driver(driver: &Path) -> Result<()> {
    let actual = compiler::version(compiler::path_string(driver)?)?;
    let expected = compiler::version("rustc")?;
    for key in ["commit-hash: ", "host: "] {
        let required = expected
            .lines()
            .find(|s| s.starts_with(key))
            .ok_or("unidentified rustc")?;
        if !actual.lines().any(|line| line == required) {
            return Err("the driver and active rustc must match exactly".into());
        }
    }
    Ok(())
}

fn run() -> Result<i32> {
    if let Some(code) = compiler::wrapper()? {
        return Ok(code);
    }
    let mut args = env::args().skip(1).peekable();
    if args.peek().map(String::as_str) == Some("branchline") {
        args.next();
    }
    let Some(command) = args.next() else {
        println!("{HELP}");
        return Ok(0);
    };
    match command.as_str() {
        "--help" | "-h" | "help" => {
            println!("{HELP}");
            Ok(0)
        }
        "--version" | "-V" => {
            println!("branchline {}", env!("CARGO_PKG_VERSION"));
            Ok(0)
        }
        "init" => crate::init::run(args),
        "preflight" | "dispatch" => crate::isolate::preflight::run(args, command == "dispatch"),
        "isolate" => crate::isolate::run(args),
        "diagnose" => crate::upgrades::run(args),
        "reproduce" => crate::cases::run(&args.collect::<Vec<_>>()),
        "discover" => {
            let seed = args.next().ok_or("expected seed plan")?;
            if args.next().as_deref() != Some("--out") {
                return Err("discover needs --out DIR".into());
            }
            let dir = args.next().ok_or("expected output directory")?;
            let (mut shadow, mut inference) = (false, false);
            for opt in args {
                match opt.as_str() {
                    "--shadow" if !shadow => shadow = true,
                    "--inference" if !inference => inference = true,
                    _ => return Err(format!("unknown or repeated discovery option {opt}").into()),
                }
            }
            crate::discover::run_with_inference(
                Path::new(&seed),
                Path::new(&dir),
                shadow,
                inference,
            )
        }
        "owners" => {
            let path = args.next().ok_or("expected a saved report")?;
            crate::owners::run(Path::new(&path), &args.collect::<Vec<_>>())?;
            Ok(0)
        }
        "values" => {
            let path = args.next().ok_or("expected a saved report")?;
            crate::values::run(Path::new(&path), &args.collect::<Vec<_>>())?;
            Ok(0)
        }
        "suite" => {
            let path = args.next().ok_or("expected a saved report")?;
            crate::suite::run(Path::new(&path), &args.collect::<Vec<_>>())?;
            Ok(0)
        }
        "trace" => {
            let path = args.next().ok_or("expected a saved report")?;
            crate::trace::run(Path::new(&path), &args.collect::<Vec<_>>())?;
            Ok(0)
        }
        "frontier" | "history" => {
            let path = args.next().ok_or("expected a saved report")?;
            let json = match args.next().as_deref() {
                None => false,
                Some("--json") => true,
                _ => return Err("expected --json".into()),
            };
            if args.next().is_some() {
                return Err(format!("unexpected {command} argument").into());
            }
            if command == "history" {
                crate::history::run(Path::new(&path), json)?;
            } else {
                crate::frontier::run(Path::new(&path), json)?;
            }
            Ok(0)
        }
        "render" => {
            let src = args.next().ok_or("expected a saved report")?;
            if args.next().as_deref() != Some("--out") {
                return Err("render needs --out FILE.html".into());
            }
            let dest = args.next().ok_or("expected an HTML output filename")?;
            if args.next().is_some() {
                return Err("unexpected render argument".into());
            }
            crate::web::from_saved(Path::new(&src), Path::new(&dest))?;
            Ok(0)
        }
        "explain" => {
            let rest = args.collect::<Vec<_>>();
            if rest.len() < 4 {
                return Err("expected REPORT CANDIDATE CONSUMER TARGET [FEATURE ...]".into());
            }
            report::explain(
                Path::new(&rest[0]),
                &rest[1],
                &rest[2],
                &rest[3],
                &rest[4..],
            )?;
            Ok(0)
        }
        "plan" | "check" => {
            let plan = args.next().ok_or("expected path to a family plan")?;
            let mut f = Family::load(Path::new(&plan))?;
            if command == "plan" {
                if args.next().is_some() {
                    return Err("unexpected plan argument".into());
                }
                println!("{}", serde_json::to_string_pretty(&report::plan(&f))?);
                return Ok(0);
            }
            let mut out = None;
            let mut s = Settings::default();
            while let Some(arg) = args.next() {
                let mut next = || args.next().ok_or_else(|| format!("{arg} needs a value"));
                match arg.as_str() {
                    "--out" => out = Some(PathBuf::from(next()?)),
                    "--direct" => s.direct = true,
                    "--audit" => s.audit = true,
                    "--share-features" => s.share_features = true,
                    "--share-revisions" => s.share_revisions = true,
                    "--profile-queries" => s.query_profile = true,
                    "--trace-queries" => s.trace_queries = true,
                    "--trace-projects" => s.trace_projects = true,
                    "--locality" => s.locality = true,
                    "--observe-types" => s.observe_types = true,
                    "--driver" => s.driver = Some(PathBuf::from(next()?).canonicalize()?),
                    "--incremental" => s.incremental = true,
                    "--family-cache" => {
                        s.incremental = true;
                        s.family_cache = true;
                    }
                    "--attribute" => s.attribute = true,
                    "--repair" => s.repair = true,
                    "--online" => s.online = true,
                    "--cargo-only" => s.refine = false,
                    "--max-checks" => s.max_checks = next()?.parse()?,
                    "--max-contexts" => s.max_contexts = next()?.parse()?,
                    "--max-direct" => s.max_direct = next()?.parse()?,
                    "--max-witnesses" => s.max_witnesses = next()?.parse()?,
                    "--max-reductions" => s.max_reductions = next()?.parse()?,
                    "--timeout" => s.timeout = next()?.parse()?,
                    _ => return Err(format!("unknown option {arg}").into()),
                }
            }
            if s.direct
                && (s.audit
                    || s.query_profile
                    || s.driver.is_some()
                    || s.incremental
                    || s.share_features)
            {
                return Err(
                    "--direct excludes --share-features, --audit, --driver, --incremental, --family-cache and --profile-queries"
                        .into(),
                );
            }
            if s.share_revisions
                && (s.driver.is_none()
                    || s.incremental
                    || s.family_cache
                    || s.trace_queries
                    || s.trace_projects
                    || s.observe_types
                    || s.direct)
            {
                return Err(
                    "--share-revisions needs --driver and ordinary non-incremental batches".into(),
                );
            }
            if s.locality && (!s.trace_projects || !s.family_cache) {
                return Err("--locality requires --trace-projects and --family-cache".into());
            }
            if s.trace_projects
                && (s.driver.is_none() || !f.clients.iter().any(|c| c.project.is_some()))
            {
                return Err("--trace-projects requires --driver and a downstream project".into());
            }
            if s.trace_queries && (s.driver.is_none() || !s.incremental) {
                return Err(
                    "--trace-queries requires --driver and either --incremental or --family-cache"
                        .into(),
                );
            }
            if s.observe_types && s.driver.is_none() {
                return Err("--observe-types needs a matching --driver".into());
            }
            if let Some(driver) = &s.driver {
                check_driver(driver)?;
                s.refine = false;
            }
            if s.timeout == 0 {
                return Err("timeout must be positive".into());
            }
            let default = PathBuf::from(".branchline").join(format!(
                "run-{}-{}",
                std::process::id(),
                SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos()
            ));
            let mut runner = Runner::new(&out.unwrap_or(default), s)?;
            let mut study = engine::analyze(&mut f, &mut runner)?;
            if runner.settings.audit {
                engine::audit(&mut f, &mut runner, &mut study)?;
            }
            let mut rows = evidence::compare(&mut f, &mut runner, &study)?;
            if runner.settings.observe_types {
                crate::observe::analyze(&mut f, &mut runner, &study, &mut rows)?;
            }
            report::save(&f, &runner, &study, &rows)
        }
        _ => Err(format!("unknown command {command:?}. Try branchline --help").into()),
    }
}

pub fn entry() -> i32 {
    match run() {
        Ok(code) => code,
        Err(error) => {
            eprintln!("branchline: {error}");
            2
        }
    }
}
