# Isolating a regression from source changes

Three experiments answer different questions. A search can find a useful intervention with most of the space still open. A full audit describes every individual selection for a smaller diff. A throughput test asks whether matching compiler inputs lets us classify the same selections more cheaply.

## How much can eight checks tell us?

We took five existing generated Rust callers from [historical comparisons](../findings) and supplied two source tags for each. The [harness](bounded.py) gives Branchline the caller, feature and target request, exact diagnostic, both crate directories and a budget of eight Cargo checks. It supplies no expected file or declaration. We use `--direct --items --source-only --patch`. The trusted root build script of `semver` requires an explicit opt-in. All five searches checked exactly three source selections and inferred none.

| Library and tags | Edit choices | What changed the outcome | Compiler error | Full source |
|---|---:|---|---|---|
| arrayvec 0.7.2 → 0.7.6 | 32 | `AsRef<Path>` for `ArrayString` | E0282 | Fails |
| once_cell 1.17.0 → 1.21.3 | 53 | `Clone` for `OnceBox` | E0308 | Fails |
| bytes 1.4.0 → 1.10.1 | 140 | `BufMut` for `&mut [MaybeUninit<u8>]` | E0790 | Fails |
| semver 1.0.16 → 1.0.26 | 17 | Inherent `Version::cmp_precedence` shadows a client method | E0061 | Fails |
| itoa 0.4.8 → 1.0.15 | 41 | Restoring `Copy` for `Buffer` avoids a move | E0382 | Passes |

For the first four pairs the checks were the source baseline, full proposed source, and proposal minus one declaration. Removing that declaration alone restored the caller. For `itoa` the same removal introduced a failure. The full proposed source and baseline both passed. That fifth comparison is a warning for partial backports. It does not label the full release broken.

Every pair also received two new checks on the exported Cargo projects. The first four received three further checks each with the **actual proposed package**, including its own manifest. The client had to fail at the predicted site, pass with the Git patch and fail again when we reversed it. That is **37 recorded Cargo checks** across the five investigations. The separate Python replays are additional work. A rollback may delete a useful new API.

The table counts independently selectable edits. For `bytes` the family contains two to the power of 140 possible combinations. All except the three directly observed selections remain unresolved. The search makes no assertion that it found every contributing edit. These are development cases with deliberately selected callers, including an extension trait, a masked restoration and a library with a build script. They do not estimate the prevalence of regressions, a success rate on unseen libraries, or historical novelty.

## What does an exhaustive audit add?

For shorter [tag pairs](history.py) we requested one ordinary check per source selection. The eligibility boundary and witness requirements stay fixed. "Unresolved" includes library builds that fail before the caller can be checked. It remains possible to compare two valid neighbors across one edited range.

| Source comparison | Individual checks | Pass | Caller fails | Unresolved | One rollback |
|---|---:|---:|---:|---:|---|
| once_cell 1.20.2 → 1.21.0 | 16 | 8 | 4 | 4 | `src/race.rs` lines 443–451 |
| itoa 0.4.8 → 1.0.1 | 4 | 2 | 2 | 0 | `src/lib.rs` |
| bytes 1.4.0 → 1.5.0 | 128 | 6 | 4 | 118 | `src/buf/buf_mut.rs` lines 1422–1456 |
| arrayvec 0.7.4 → 0.7.6 | 64 | 32 | 16 | 16 | `src/array_string.rs` lines 506–512 |
| **Total** | **212** | **48** | **26** | **138** | **4 verified patches** |

This audit used whole files for `itoa`, grouped line changes for `bytes` and `once_cell`, and only split `array_string.rs` in `arrayvec`. A line range, declaration and whole file are different units. Edit counts from the two tables are not interchangeable. The original [arrayvec issue](https://github.com/bluss/arrayvec/issues/276) is public. This table evaluates attribution.

## Inspect the frozen studies

[The frozen evidence](results/source-studies.json.xz) preserves the nine Apple Silicon reports and their exported project files. The records include 269 Cargo checks. The five bounded searches account for 37, and the shorter audits used 212 individual selections plus 20 export and reversal checks. The first command below validates the reports and project inventory. Supplying `--cache` additionally verifies each input archive and reconstructs selections in the opposite direction from the producer. Add `--replay` on the recorded target to recompile both sides and independently test the Git patches. Only replay trusted code, including the semver build script.

```sh
python3 -B evaluation/isolate/gallery.py check
python3 -B evaluation/isolate/gallery.py check --cache work/archives --replay
cargo build --release --locked --bin branchline
python3 -B evaluation/isolate/gallery.py build --out work/download
```

Extract the resulting ZIP and open `index.html`. The builder independently renders each record from the checked-in template and compares it byte for byte with the compiled CLI. The archive includes the original license notices and tag digests. The Python checker does not need a compiler for its default structural checks.

## Repeat the historical experiments

From a clean Branchline checkout with Git, Python 3.12 or newer and a supported Rust installation, run the following commands. The initial downloads use checked upstream archive hashes. Subsequent runs can reuse the cache. Use new output directories for new experiments. Only build trusted dependencies.

```sh
cargo build --release --locked --bin branchline
python3 -Bu evaluation/isolate/bounded.py work/short --cache work/archives --binary target/release/branchline
python3 -Bu evaluation/isolate/history.py work/audit --cache work/archives --binary target/release/branchline
```

Omit `--binary` to verify an existing run. Append `--case bytes` to restrict either command. [verify.py](verify.py) checks the trial ledger, profile requests, lock ancestry, disjoint guards, outcomes, strict subsets and diagnostic bindings. [sources.py](sources.py) rebuilds selections independently from the proposed bytes in reverse order, validates the exported projects against the original tags, then applies, checks and reverses every patch. Neither validation script treats an unknown build as evidence of compatibility. Toolchain-dependent diagnostics can change between versions. A mismatching expected diagnostic invalidates a replay.

## Verified selections per CPU-hour

We froze the [harness and executable source](https://github.com/nazeeh111/Branchline/tree/0aee4698de1b170b66a9b8499d3b98e010528c11) before these runs. The experiment used `memchr` 2.7.5 and ten **controlled** additions in architecture-specific files. Each addition implements `Borrow` for a different fixed-size byte array on `memmem::Finder`. These changes are ours. They describe neither an upstream release nor a defect in `memchr`.

Every arm answers the same 1,024 selections on each of three rotations. One caller triggers inference ambiguity and one uses an unaffected plain `memchr` call. The CPU totals below include all three rotations. Ratios divide the reference's CPU seconds by Branchline's CPU seconds. A value above one favors Branchline.

| Host and caller | Pass / fail per rotation | Incremental Cargo | Branchline | Given groups | Ratio to Cargo | Ratio to given groups |
|---|---:|---:|---:|---:|---:|---:|
| Apple Silicon, inference | 128 / 896 | 753.008 s | 42.410 s | 17.272 s | 17.755× | 0.407× |
| Apple Silicon, plain | 1,024 / 0 | 518.247 s | 27.088 s | 16.693 s | 19.132× | 0.616× |
| Linux x86-64, inference | 64 / 960 | 242.499 s | 25.109 s | 11.032 s | 9.658× | 0.439× |
| Linux x86-64, plain | 1,024 / 0 | 102.310 s | 14.354 s | 8.091 s | 7.127× | 0.564× |

- **Incremental Cargo** retains one client, dependency and target directory per trial. Gray-code order flips one file at a time. Inactive files vary fastest. Cargo reused the dependency artifact on 1,016 of 1,024 selections on Apple Silicon on the recorded incremental runs.
- **Branchline** discovers active inputs via ordinary rustc dependency records, checks controls and writes the report. This measures automatic avoidance of equivalent builds. It does not measure the speed of a rustc query provider or a native extension.
- **Given groups** is a stronger control with the correct relevant files supplied for free. It asks incremental Cargo about only eight distinct source inputs on Apple Silicon or sixteen on Linux. This is the faster approach when a user already knows a correct partition.

The controlled experiment exceeds tenfold on two of four host and caller pairs against incremental Cargo. It falls short on both Linux pairs and trails the supplied grouping everywhere. There is no general tenfold claim. CPU usage, which adds user and kernel time of child processes and descendants, is the measure. The runner and Python launch costs inside each arm are included. Data preparation, post-run verification and waiting for unrelated processes are excluded. The Mac ran other jobs during the experiment. Avoid drawing latency conclusions from it. A prior interrupted run and a seven-file pilot are excluded. Three rotations expose order effects and are too few for precise confidence intervals.

### Check the evidence

```sh
python3 -B evaluation/isolate/measurements.py
```

The [Mac evidence files](results/0aee469) contain the Rust and Cargo versions, all nine timed trials per caller, Cargo reply tables, locks, reported input classes and ordinary controls. The checker verifies the stored hashes, reconstructs exact Gray-code order, compares masks, library features, locks and outcome tables, checks error identities and recomputes CPU ratios. The [Linux run](https://github.com/nazeeh111/Branchline/actions/runs/52933678814) independently validated its trial records in each job. The [Linux log extract](results/0aee469/linux-jobs.json) records both job IDs, all timings, the uploaded artifact digests and the reported summaries. The log extract alone cannot recheck individual compiler observations.

To repeat the timing experiment, use a fresh checkout of commit `0aee4698de1b170b66a9b8499d3b98e010528c11`. Use Rust 1.94.0 on Linux to match the hosted run. The Mac used `rustc 1.100.0-nightly (860c29730 2026-11-16)`. Remove rustup proxy overhead using the actual compiler bin directory when possible. Each invocation requires a fresh study directory.

```sh
cargo build --release --locked --bin branchline
python3 -Bu evaluation/isolate/benchmark.py work/inference --case inference --binary target/release/branchline --cache work/archives
python3 -Bu evaluation/isolate/benchmark.py work/plain --case plain --binary target/release/branchline --cache work/archives
python3 -B evaluation/isolate/benchmark.py work/inference/measurements.json.xz
python3 -B evaluation/isolate/benchmark.py work/plain/measurements.json.xz
```

See [compiler conditions](../../compiler/CONDITIONAL.md), [the CLI guide](../../docs/isolate.md) and [the separate cargo-hack comparison](../broad) for the boundaries between experiments.
