# Reproduce a result

[Workspace diagnosis](diagnose/README.md) records which combinations of locked releases fail. The [five wide comparisons](broad/README.md) include the complete raw observations from three rotations against cargo-hack and grouped Cargo.

Start with the [v0.5.0 registry study](unification/FINDINGS.md) for eleven failures and 43 stock Cargo projects. The [whole-library compiler study](../compiler/SCHEDULING.md) compares self-profile events, result fingerprints and CPU time under different cache schedules. [Download and audit the records](../releases/v0.5.0/README.md).

The [v0.4.0 studies](../releases/v0.4.0/README.md#independent-measurements) separate [unmodified downstream libraries](projects/README.md) from generated programs. The [compiler value study](results/query-values/README.md) and [minimum test set](results/separation/README.md) have separate controls. Run `python3 evaluation/paired_checks.py` to validate their published tables and the [intervention results](intervals/impl-sets/README.md).

The [v0.3.0 replication](../releases/v0.3.0/README.md#independent-measurements) includes all four comparison arms, [paired compiler cache experiments](results/cache/README.md) and an offline graph inspector. Code and archival commands for earlier trials remain linked below.

Start with the [v0.2.0 measurements](results/scaling/README.md) for the three-way comparison with cargo-hack, batched Cargo and direct rustc. The [protocol](SCALING.md) gives a short smoke test and a full run. The [release guide](../releases/v0.2.0/README.md) describes the seven evidence archives and the offline verifier.

For warning-free examples, see [the type inference experiment](inference/FINDINGS.md). Read the [held-out discovery study](holdout/FINDINGS.md) for the 59 new library pairs and the [historical cases](FINDINGS.md) for evidence on published libraries and generated client failures. Use Python 3.12+, Rust 1.82+, Cargo and cargo-hack. The control runs used cargo-hack 0.6.39. Work from a fresh checkout. The first command fetches the upstream tag and crates.io archives listed in [the corpus lock](corpus.lock.json), checks SHA-256 and package identities, and refuses to overwrite changed files. It accepts an archive cache with `--cache DIR`.

```sh
python3 evaluation/fetch.py arrayvec
cargo build --locked --release --bin branchline
python3 evaluation/suite.py --binary target/release/branchline --out work/trial --packages arrayvec --repetitions 1
python3 evaluation/verify.py work/trial/arrayvec-branchline-1 work/trial/arrayvec-hack-1.json work/trial/arrayvec-workspace-1.json --replay
```

Cargo builds are offline after setup. Run `python3 evaluation/fetch.py` without package names for the complete corpus. For an initial smoke test use `python3 evaluation/oracle.py evaluation/plans/arrayvec.json work/smoke.json --mode cargo --limit 5` after creating `work`.

The manual [Evaluate workflow](../.github/workflows/evaluate.yml) runs the same benchmark on a single clean Linux runner. It fixes the compiler and cargo-hack versions, rotates the execution order, checks every trial, and publishes the raw per-assignment results. To run the full set locally after fetching all packages, omit `--packages` and use `--repetitions 3`. Run `python3 evaluation/table.py work/trial --save` to recompute the table for a three-trial run. Use a fresh directory for each experiment.

## Check everything offline

From a checkout, `python3 evaluation/qualify.py` recomputes all three Linux result tables, the Apple Silicon cross-check, the historical comparison, the discovery findings and the revision ordering from the committed records. It needs Python 3.12 or newer. No downloads, Rust toolchain or build scripts are involved.

For a separate archive check, download the evidence ZIPs named in [archives.json](archives.json) from [the release](https://github.com/nazeeh111/Branchline/releases/tag/v0.1.0) into one directory. Run `python3 evaluation/qualify.py --archives DIRECTORY`. This verifies pinned SHA-256 digests and source commits, compares the raw evidence with the repository, checks the full 16-proposal reports, and requires the mismatched preliminary historical result to be rejected. The archives exclude raw compiler profiles. Recreate those with the pinned driver workflows.

## Check a wide family

The [48-feature study](results/wide/README.md) uses a second Boolean set representation to verify the isolated-item derivation. Run `python3 evaluation/wide.py evaluation/results/wide` to check the local records and fixed Cargo sample. To validate a new trusted projection-only report, run `python3 evaluation/certificate.py RESULT --plan INPUT.json --replay`. This deliberately narrow certificate checker rejects direct clients and instrumentation. The ordinary finite verifier is still used for audits, performance comparisons and full projects.

## Inspect the original v0.1.0 trial

[Run 52181430379](https://github.com/nazeeh111/Branchline/actions/runs/52181430379) measured [6331aba](https://github.com/nazeeh111/Branchline/tree/6331aba5a28cbd537830318ee427133e99019818) with Rust 1.94.0 on Ubuntu. All 15 plan trials and their controls, per-mask verdicts, timings and Cargo reproductions are under [results/release](results/release). The [original workflow ZIP](https://github.com/nazeeh111/Branchline/releases/download/v0.1.0/branchline-0.1.0-benchmark.zip) has SHA-256 `2767b16d00fb2d8480cc26491508cd26ab45337a0c259241b45bc52e87f1cbb5`. It also contains the generated HTML pages.

```sh
python3 evaluation/table.py evaluation/results/release
python3 evaluation/history.py evaluation/results/history
python3 evaluation/search.py evaluation/findings
target/release/branchline render evaluation/results/release/arrayvec-branchline-1 --out arrayvec.html
```

The first three commands inspect the saved evidence offline. The last builds a standalone HTML page. To execute Cargo witnesses, fetch the corresponding sources and populate the Cargo cache first.

The primary group contains four generated families. Three use compatible version numbers. The fourth forces an itoa major migration. The mixed once_cell control stays separate. Its untyped `Lazy` was already ambiguous on the baseline. The clean variant supplies the type annotation. Each feature mask selects one downstream build on each side. The new-break count compares pairs, so it has half the denominator of the build count. There are 960 primary pairs, of which 608 regress. The compatible group accounts for 448 pairs and 160 regressions. These are controlled configurations of generated programs. They cannot estimate the prevalence of failures on crates.io.

### Coverage per CPU-hour

For a trial, sum child CPU seconds across the included plans. Divide the number of checked configurations by that sum and multiply by 3,600. Compare rates for the same assignments within a trial, then report the median of the three ratios. The primary run covers roughly 1.56 million configuration verdicts per CPU-hour at the median measured CPU cost. This extrapolates from a small workload with many shared obligations.

| Linux subset | vs cargo-hack | vs two-job batched Cargo |
|---|---:|---:|
| Compatible-version pairs | 14.63× | 6.06× |
| Including the itoa major migration | 23.98× | 10.45× |

The [full table](results/release/RESULTS.md) includes individual results. The primary gain against batched Cargo ranged from 10.39× to 10.51×. Three trials do not establish a general speedup. The [first Linux run](results/linux/RESULTS.md) at [bbc2d7d](https://github.com/nazeeh111/Branchline/actions/runs/52145007681) predates the viewer and several evidence checks. The [Apple Silicon results](results/APPLE.md) use a separate schedule. Neither is pooled into the primary result. Recompute these controls with `python3 evaluation/table.py evaluation/results/linux` and `python3 evaluation/apple.py`.

### What each control does

- [oracle.py](oracle.py) renders a normal downstream Cargo client and runs cargo-hack 0.6.39 over the powerset, or invokes Cargo individually. It checks the actual feature schedule and compiler artifacts.
- [workspace.py](workspace.py) uses the same consumer renderer as the first control. It builds one independent package per assignment in a workspace per upstream feature request. Separating the requests avoids unification across the intended upstream configurations. The workspace uses `--keep-going` and two jobs.
- [measure.py](measure.py) times the whole Branchline process tree, including planning, compilation, reduction, paired replays and HTML output. The controls time the Cargo or cargo-hack process trees. Python setup, control package generation and independent checking are outside their timed intervals. The asymmetry favors the controls. Each method starts with a fresh target directory and reuses it within one plan. All measured Linux arms use `CARGO_INCREMENTAL=0`. No run includes fetching, discovery, native profiling or a separate audit in its timed interval.
- [verify.py](verify.py) independently expands small families and checks guard coverage, exact outcome partitions, minimum assignments, demand evidence, client identity, audit accounting and paired diagnostics. For performance comparisons it checks control identity, every verdict, the resolved upstream features and at least one common diagnostic code for each failed assignment. Different compiler schedules may emit different additional diagnostics. [table.py](table.py) checks the input and binary digests. Only families below the verifier’s explicit expansion limit can enter this table.
- [replay.py](replay.py) checks trusted Cargo projects with fresh target directories. It verifies exact library targets, normal dependency selection and where the diagnostic originated. Use `--replay` to run before and after, including reductions. With current reports `--replay-edits` also reconstructs attributed source edits from byte ranges in the baseline and candidate. Structural checks without execution cannot prove that an external build really ran.
- [semver.py](semver.py) runs cargo-semver-checks separately with a fixed minor-release lint threshold. It checks API changes and has no equivalent downstream-throughput metric. [Pinned output](findings/api-lints.json) records each pass and skip count.

The [16-proposal experiment](results/revisions/README.md) records compiler events and tests every revision comparison. The [smaller driver experiment](../compiler/README.md) gives per-owner examples. Neither enters the CPU table.

## Check a known patch regression with published downstreams

The [published downstreams workflow](../.github/workflows/history.yml) reruns the exact `prost-types` test on Ubuntu with Rust 1.94.0. The registry checksums in `corpus.lock.json` include the yanked version 0.11.7. The script downloads archives directly to reproduce history. It never adds that release to Branchline’s dependencies. `history.py` fills Cargo’s registry cache in a temporary project before starting the offline comparison. The [result](FINDINGS.md) counts 27 whole builds, separate from the throughput benchmark.

```sh
python3 evaluation/fetch.py prost-types prost-reflect protoc-gen-prost
cargo build --locked --bin branchline
python3 evaluation/history.py work/published --binary target/debug/branchline --replay
```

## Inferred method results

The [optional native study](results/observations/README.md) compares result categories on builds that pass on both releases. It checks generated programs with stronger requirements separately. Fresh and incremental modes must agree. A third mode disables generation to test budget handling.

## Post-release test on Apache Arrow

The [Chrono experiment](arrow/README.md) uses the released Linux binary on three unmodified versions of `arrow-arith`. It checks both a confirmed failure and versions excluded by dependency resolution. A separate source run discovers the conflicting method, reduces the original client and verifies an intervention on three identifiers.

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
