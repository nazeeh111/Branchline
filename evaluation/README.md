# Reproduce a result

Start with the [historical cases](FINDINGS.md) for evidence on published libraries and generated client failures. Use Python 3.12+, Rust 1.82+, Cargo and cargo-hack. The control runs used cargo-hack 0.6.39. Work from a fresh checkout. The first command fetches the upstream tag and crates.io archives listed in [the corpus lock](corpus.lock.json), checks SHA-256 and package identities, and refuses to overwrite changed files. It accepts an archive cache with `--cache DIR`.

```sh
python3 evaluation/fetch.py arrayvec
cargo build --locked --release --bin branchline
python3 evaluation/suite.py --binary target/release/branchline --out work/trial --packages arrayvec --repetitions 1
python3 evaluation/verify.py work/trial/arrayvec-branchline-1 work/trial/arrayvec-hack-1.json work/trial/arrayvec-workspace-1.json --replay
```

Cargo builds are offline after setup. Run `python3 evaluation/fetch.py` without package names for the complete corpus. For an initial smoke test use `python3 evaluation/oracle.py evaluation/plans/arrayvec.json work/smoke.json --mode cargo --limit 5` after creating `work`.

The manual [Evaluate workflow](../.github/workflows/evaluate.yml) runs the same benchmark on a single clean Linux runner. It fixes the compiler and cargo-hack versions, rotates the execution order, checks every trial, and publishes the raw per-assignment results. To run the full set locally after fetching all packages, omit `--packages` and use `--repetitions 3`. Run `python3 evaluation/table.py work/trial --save` to recompute the table for a three-trial run. Use a fresh directory for each experiment.

## Inspect the published trial

[Run 52145007681](https://github.com/nazeeh111/Branchline/actions/runs/52145007681) measured [commit bbc2d7d](https://github.com/nazeeh111/Branchline/tree/bbc2d7d15aeeaab71c2c4466e1953f1a49f86756) with Rust 1.94.0 on Ubuntu. All 15 comparisons, controls, per-mask outcomes and Cargo reproductions are under [results/linux](results/linux). The release also carries the original workflow ZIP, SHA-256 `50baf63eb4825f13c2137f6a7ab30d912c31c6d8dc706f19be8a96fa619a4785`.

```sh
python3 evaluation/table.py evaluation/results/linux
target/release/branchline render evaluation/results/linux/arrayvec-branchline-1 --out arrayvec.html
```

The table can be checked offline without compiling. To execute archived witnesses, fetch the corresponding sources first. The HTML viewer and shorter within-support explanations were added after that measurement. They are excluded from the timed executable at the linked revision.

The primary group contains four generated families. Three use compatible version numbers. The fourth forces an itoa major migration. The separate untyped once_cell control prevents a pre-existing failure from being credited as a new break. Outcomes concern consumer designs in the plans, not observed counts of published dependents. The controlled comparison counts both passing and failing assignments, with one build per side of a release pair. The [Apple Silicon measurements](results/APPLE.md) are a secondary hardware check. Recompute them with `python3 evaluation/apple.py`. Their separate timing schedule excludes them from the paired Linux ratios.

## Controls

- `oracle.py` independently renders a normal Cargo consumer. It checks the entire feature powerset through cargo-hack or invokes Cargo directly. It checks the actual feature schedule and compiler artifacts.
- `workspace.py` is a stronger batched control. It builds one independent Cargo package per feature assignment, with one workspace per upstream projection, to avoid feature unification. It uses `--keep-going` and two jobs.
- `measure.py` times the whole CLI, including analysis, reduction and ordinary replays. Each method starts with a fresh target directory and reuses it within the run. CPU is the child process tree's user plus system time measured by the parent. Compare equal verified build counts per CPU-hour. Keep wall time separate. Setup, downloads, the independent verification script and discovery are outside the steady-state comparison.
- `verify.py` independently expands small families, checks guard coverage, comparison counts, minimum assignments, demand evidence, replay diagnostics and the competitor's per-assignment verdicts. It refuses large expansions. Add `--replay` only with trusted files.
- `semver.py` runs cargo-semver-checks on default-feature rustdoc JSON with a fixed minor-release lint threshold. It is an API comparison and has no equivalent downstream-throughput metric.

The workload files describe reproducible generated clients. They do not purport to count real projects affected. `once_cell.json` intentionally retains an early caller whose `Lazy` type is ambiguous even on the baseline. `once_cell-clean.json` supplies the missing type annotation. Report both outcomes.

## Check a known patch regression with published downstreams

The [published downstreams workflow](../.github/workflows/history.yml) reruns the exact `prost-types` test on Ubuntu with Rust 1.94.0. The registry checksums in `corpus.lock.json` include the yanked version 0.11.7. The script downloads archives directly to reproduce history. It never adds that release to Branchline’s dependencies. `history.py` fills Cargo’s registry cache in a temporary project before starting the offline comparison. The [result](FINDINGS.md) counts 27 whole builds, separate from the throughput benchmark.

```sh
python3 evaluation/fetch.py prost-types prost-reflect protoc-gen-prost
cargo build --locked --bin branchline
python3 evaluation/history.py work/published --binary target/debug/branchline --replay
```

## Real library controls

```sh
python3 evaluation/fetch.py
python3 evaluation/prepare_downstream.py
target/release/branchline check evaluation/plans/unchanged.json --out work/unchanged
target/release/branchline check evaluation/plans/migration.json --out work/migration
```

The first plan checks the untouched serde_json 1.0.145 library against two compatible itoa versions. For the second, the preparation script widens the itoa constraint in isolated copies of serde_json 1.0.39 and 1.0.72 and points the older copy to a pinned ryu. It verifies that all non-manifest files are identical. This deliberately forces a major-version migration outside the original constraints. It should exit 1. Inspect `dependency_edge` in the reports.

## Discovery and attribution

Each file in [seeds](seeds) specifies releases without downstream bodies. Use `branchline discover` on nightly and check the emitted plan with `--attribute`. `--shadow` additionally considers possible downstream extension-trait conflicts. The [issue-search log](results/issue-search.json) records limited prior-report checks. A negative issue search cannot establish first discovery, and a generated client is not evidence of a real affected deployment.

[Raw control measurements](results) include per-mask labels and run metadata. They can be independently checked against a fresh measured run if the compiler, host and plan match. Re-run all arms together when the environment changes.
