# Whole downstream libraries

These checks use the original Rust sources and Cargo manifests of syn, serde_json and prost-reflect. No expressions or independent functions are generated inside these libraries. A small wrapper passes the selected flags to the client and applies the proposed version through `[patch.crates-io]`. The client must actually select that direct normal dependency. Every build in the experiment checks the library on the host.

## Questions

1. How many distinct client and dependency feature combinations does Cargo select?
2. How much child CPU time does each complete command take at each workload?
3. How many additional checks does Branchline run to confirm failures and extract examples?

The methods differ in grouping, lockfile handling, dependency resolution, reporting and confirmation work. Their times compare complete commands. They cannot isolate the cost of any one stage or show how fast Branchline would run with a particular optimization disabled.

[Cases](cases.json) and [archive hashes](packages.json) fix this experiment. The two syn cases use one downstream version and one pair of upstream releases. They deliberately have different default policies and flag sets. A request is one combination of toggles against one revision. An effective build here means one distinct pair of resolved client and API feature lists **within a case and revision**. Neither count measures distinct users or released deployments.

| Client | Dependency | Defaults | Requests | Effective builds |
|---|---|---|---:|---:|
| syn 2.0.106 | proc-macro2 1.0.101 → 1.0.104 | On | 256 | 8 |
| syn 2.0.106 | proc-macro2 1.0.101 → 1.0.104 | Off | 32 | 32 |
| serde_json 1.0.145 | itoa 1.0.1 → 1.0.15 | On | 32 | 16 |
| prost-reflect 0.10.2 | prost-types 0.11.6 → 0.11.7 → 0.11.8 | On | 24 | 24 |

Five of the seven optional requests in the first case already belong to the default set. The second uses four independent toggles. The JSON library enables `std` by default. The last case includes eight failures of an unmodified client at the middle release. The two comparisons there both use the first release as baseline. The verifier requires zero failures, eight `E0603` failures and zero failures in release order, in every trial and for all three methods.

## Independent controls

- **cargo-hack 0.6.39** checks the entire powerset of wrapper flags with `--keep-going`. We match the logged invocations with Cargo's JSON completion records and require every mask exactly once per revision.
  Successful builds have client and wrapper artifacts. Failing builds lack those artifacts. All arms therefore enable Cargo verbose logging. For each failed job, the collector matches Cargo’s actual rustc command for the specified source to the requested client features and the exact dependency metadata filename. The archive retains the client name, feature arguments, metadata identity and dependency filename. A repeated failing compiler identity is rejected within a revision. This check relies on sequential cargo-hack execution and the order of the two streams. It can detect a duplicate failed build record even when the two diagnostics match. The compact records cannot authenticate a process against a forged log.
- **Grouped Cargo** gets the full partition of effective builds for free. Before timing, `cargo tree --locked` records the active normal client and dependency paths and both feature lists at every mask. The first mask in each group gets a stock `cargo check`. Agreement with exhaustive cargo-hack is required even for masks skipped by this control. This is an optimistic baseline for this workload. Two feature lists cannot establish equivalent builds for arbitrary projects.
- **Branchline** runs `check --share-features` on the supplied release and support plan. It derives its own classes from the declared local feature implications. It has no access through the plan to the control grouping. Its time includes resolution, generating reports, confirming diagnostic witnesses and extracting smaller clients.

Each arm starts with empty build outputs and reuses its own target directory across releases. Build scripts and dependencies are included. The arms rotate through three orders. Rust uses two build jobs, no Cargo incremental state, no debug information, the same pinned, offline registry and no inherited wrapper. The controls receive lockfiles before timing. Analysis uses its normal disposable lockfiles. The locked vendor set has no alternative version of the proposed dependency.

The unit is one verified verdict per child CPU-hour. We sum user and system time for the timed commands and their reaped descendants. The Python controller, source preparation, independent resolution pass, comparison and final stock Cargo replay are outside the timer. Wall times are retained separately. Speed ratios divide a control's CPU seconds by Branchline's seconds in each paired trial. A ratio below one favors the control. We report both the minimum and maximum alongside the median. We do not extrapolate a whole-crate speedup from a generated probe.

## Reproduce

Use a trusted checkout. Cargo builds can execute third-party code. Use Python 3.12 or newer and the [workflow](../../.github/workflows/projects.yml) for the exact Linux x86-64 tools and binary checksum. Downloaded archives are verified against SHA-256 before extraction. The binaries on PATH must include cargo-hack.

```sh
export RUSTUP_TOOLCHAIN=1.94.0
cargo build --release --locked --bin branchline
export PATH="$(dirname "$(rustup which rustc)"):$PATH"
for name in syn-defaults syn-explicit serde-json prost-reflect
do
    python3 evaluation/projects/study.py "$name" "work/$name" --binary target/release/branchline --cache work/archives
    python3 evaluation/projects/study.py "$name" "work/$name"
    python3 evaluation/projects/test_controls.py "$name" "work/$name"
done
python3 evaluation/projects/study.py prost-reflect work/prost-reflect --replay --cache work/archives
```

For a single trial, add `--quick` to every `study.py` command, including `--replay`. The default offline verification of an existing result needs only Python. It reconstructs every region and joins it to each saved Cargo event and exact coded error set. The negative tests mutate real schedules, build completions, feature lists, package identities, errors and timing records in memory. `--replay` additionally restores the checked sources and executes witness projects using ordinary Cargo. A populated `--cache` avoids the source downloads.

The graph and event files are compacted records. They drop unrelated dependencies' progress messages, build paths and warnings. Verification checks internal consistency and agreement across tools. It cannot authenticate a measurement from arbitrary input bytes. Use the release archive digests or run the experiment again.
