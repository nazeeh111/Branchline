# Guarded reads inside rustc

The optional [driver](driver.rs) runs in the compiler process. It reads the [type-check and borrow-check queries](https://github.com/rust-lang/rust/blob/b90dc1e597db0bbc0cab0eccb39747b1a9d7e607/compiler/rustc_middle/src/queries.rs#L1249-L1272) for the exact Rust functions selected by the wrapper. A guard is the Boolean condition under which a downstream consumer needs one of those functions. A single guard can cover many assignments.

## Method selection

The [dispatch driver](dispatch.rs) reads type-dependent definitions, qualified paths, generic substitutions and concrete instances when available. It compares unchanged client sites even when every Cargo check succeeds. [Try four alternatives and verify the traces](../docs/dispatch.md).

## Reuse across source proposals

With a driver built from the current source, add `--share-revisions --driver target/branchline-driver` to a generated `branchline check` plan. Use `--audit` to compare the projections with ordinary Cargo. [Read how source observations are checked](CONDITIONAL.md) and [how to isolate changes inside a proposal](../docs/isolate.md). The source mode and incremental lanes are separate experiments.

## Run the prebuilt driver

The v0.5 binary packages include `bin/branchline-driver` and `libexec/branchline-rustc`.
Keep these directories together. In the extracted directory use the
[minimal Rust profile](https://rust-lang.github.io/rustup/concepts/components.html).
This is the only toolchain download needed for the following example.

```sh
rustup toolchain install nightly-2026-03-05 --profile minimal
(
  export RUSTUP_TOOLCHAIN=nightly-2026-03-05
  bin/branchline check examples/pulse/observed.json --out typed --audit \
    --driver bin/branchline-driver --trace-queries --family-cache --observe-types
)
bin/branchline values typed 0
bin/branchline trace typed 0 --html values.html
```

All 36 original builds pass. Open `values.html` and select the slot expression.
There are 20 requests with one type-check fingerprint and four with another.
In the four, the method's inferred result changed from `u16` to `u8`. Extra
Cargo projects under `typed/witnesses` make the old expectation explicit.

The [launcher](launcher.rs) checks the active rustc commit and host before
loading any compiler libraries. It locates the sysroot through the same compiler,
sets the library path only in the driver process and passes the matching sysroot.
An explicit `RUSTC` takes precedence over the `rustc` on PATH. Check `rustc -vV`
and any `RUSTC` setting if the launcher refuses to run.
The [four-host test](https://github.com/nazeeh111/Branchline/actions/runs/52423823816)
used separate build and runtime installations, a path with spaces and no
compiler development packages in the runtime. This checks the tested Rust builds
on those hosts. It does not make the [internal interfaces](https://rustc-dev-guide.rust-lang.org/rustc-driver/intro.html)
stable or the two executables interchangeable with another nightly.

## Follow a function across whole library builds

Use a plan with a `project` consumer. From an extracted archive, keep the matching nightly active. To prime an empty cache, run `cargo fetch --manifest-path examples/feature-loss/original/Cargo.toml` on a connected machine first. [The queue example](../examples/feature-loss/README.md) works with the project's Serde dependencies cached and produces an intentional exit 1.

```sh
bin/branchline check examples/feature-loss/plan.json --out work/native-project \
  --driver bin/branchline-driver --trace-projects --family-cache --share-features \
  --locality --profile-queries --audit --repair
bin/branchline owners work/native-project --html functions.html
python3 evaluation/owner_events.py work/native-project --collect
python3 evaluation/owner_events.py work/native-project
python3 evaluation/verify.py work/native-project --replay-edits
```

Open `functions.html` to inspect the exact requests associated with each answer, including builds without an observed result. `branchline owners work/native-project --json` gives the machine-readable form. Read an existing report on stable Rust without the driver. Only invoke `--collect` once, with raw profiles present. Later checks read the compact evidence. Keep raw profiles private if they contain local paths.

In this mode `--family-cache` keeps a compiler cache for the selected downstream library per consumer and target. `--locality` chooses the next pending request with the fewest changes to local flags. Replays and independent audits stay separate. Read [the protocol and four paired trials](SCHEDULING.md) for the effect on provider executions and end-to-end CPU time.

## Observe dependencies on the driver

Use `--trace-queries` with `--driver` and `--incremental` to collect per-owner provider executions, disk-load markers and the actual retained dependency subgraphs. Include `--profile-queries` for the independent self-profile check. [Inspect recorded data](../evaluation/results/dependencies/README.md) or [read the evidence boundary](../docs/query-graph.md). This optional mode adds instrumentation. The earlier experiment below did not use this provider hook.

## Trace result changes

With this checkout and a matching driver, run `branchline values REPORT 0 --json` after a traced check. New graphs record return-value fingerprints as well as key fingerprints for the selected roots. [The result study](../evaluation/results/query-values/README.md) separates a type change, a recomputed but unchanged type result, an incremental load and a missing observation. [Read the format and its limits](../docs/query-graph.md#result-fingerprints).

## Across dependency feature requests

`--family-cache` changes the partition of generated compiler work to one cache per target. The compiler checks the current input in each session. Compare the [five paired workloads](../evaluation/results/cache/README.md) or use `branchline trace REPORT RUN NODE --html trace.html` to inspect both endpoints of a matching type check. Failed builds break the observed chain. [Definitions and caveats](../docs/query-graph.md#comparing-adjacent-batches).

## Run the compiler experiment

The source build needs [the compiler and LLVM development components](https://doc.rust-lang.org/unstable-book/language-features/rustc-private.html). Run from the repository root. The local `compiler/build.sh` embeds this sysroot. Rebuild that version after moving the toolchain. The release variant uses `bash compiler/portable.sh target/portable` with the same components to build the relocatable launcher and driver.

```sh
export RUSTUP_TOOLCHAIN=nightly-2026-03-05
rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal --component rustc-dev --component llvm-tools-preview
bash compiler/build.sh
cargo build --locked --bin branchline
code=0
target/debug/branchline check examples/pulse/plan.json --driver target/branchline-driver \
  --audit --incremental --profile-queries --out work/native || code=$?
test "$code" = 1
python3 evaluation/verify.py work/native --replay
python3 compiler/check.py work/native
```

For the control, omit `--incremental` and choose another directory. The [workflow](../.github/workflows/native.yml) runs both versions. All replays and audits use ordinary Cargo with the custom compiler disabled.

## What the receipts establish

The coordinator sends an ordered list of triples containing a query number, a consumer index and a guard node. For example, in [the recorded run](../evaluation/results/native/plain/report.json), the first read connects query 0 to consumer 0 under guard 23. It observes 16 typed nodes and records the resolution of `Channel::open` and `Channel::slot`. The numbers refer to the report's own `family.queries`, `family.clients` and `family.decision_nodes`. Only the first two guard IDs have fixed meanings across reports. Zero means never and one means always.

In [the after-analysis callback](https://github.com/rust-lang/rust/blob/b90dc1e597db0bbc0cab0eccb39747b1a9d7e607/compiler/rustc_driver_impl/src/lib.rs#L320-L336), the driver maps every generated body to its local compiler owner. It asks the type context for `typeck` and `mir_borrowck` once per demand. The driver checks that repeated requests for one owner return the very same allocated objects in this compiler session. It serializes only the demand, the type table size, selected resolution names and a reuse flag. These names are observations of type-dependent paths. They do not enumerate every dependency the compiler read.

The [coordinator](../src/compiler/native.rs) rejects missing, reordered, extra or inconsistent reads. When the driver is requested, a successful process with an invalid receipt leaves the batch unresolved. Compilations with errors take the diagnostic isolation path. Refinement by direct invocation is disabled for this mode. The [independent verifier](../evaluation/verify.py) checks that successful guarded facts have a matching receipt.

## Optional method observations

With `--observe-types` the driver reads the pre-adjustment type of method expressions from the same [type-check tables](https://github.com/rust-lang/rust/blob/b90dc1e597db0bbc0cab0eccb39747b1a9d7e607/compiler/rustc_middle/src/ty/typeck_results.rs#L357-L380). The side table contains one entry per compiler owner with byte positions relative to the original body, method names and result categories. It includes primitive scalars, references, mutable references and a single category for structs, enums and unions. Other results cannot provide comparison evidence.

The coordinator parses each body separately, checks method names and byte ranges, and rejects a missing, reordered or malformed receipt. Across revisions it joins on the interned body, request guard, method and source range. It intersects each match with the assignments where both clients passed after audit. The resulting guard licenses an observation in that region. It never authorizes copying a type across compiler contexts.

When possible, Branchline inserts a type constraint at the call, runs ordinary Cargo against both libraries at one minimal assignment and saves a separate example only for a matching result. Original client verdicts keep priority over this optional work. [See the six runs and limits](../evaluation/results/observations/README.md).

## Results

[The paired run](https://github.com/nazeeh111/Branchline/actions/runs/52156680185) used Rust commit `b90dc1e597db0bbc0cab0eccb39747b1a9d7e607`. Each column describes the successful generated batches for the same three revisions and two consumers.

| Observation | [Fresh compiler state](../evaluation/results/native/plain/events.json) | [Incremental](../evaluation/results/native/incremental/events.json) |
|---|---:|---:|
| Guarded reads | 41 | 41 |
| Distinct owners, summed across batches | 29 | 29 |
| Repeated reads of the same objects | 12 | 12 |
| Type-check provider calls | 29 | 26 |
| Explicit loads of cached type-check results | 0 | 3 |
| Borrow-check provider calls | 29 | 29 |
| Ordinary builds checked separately | 120 | 120 |
| Disagreements | 0 | 0 |

The self-profiler measures provider calls independently. Counting only exact generated owner names excludes nested constants and closures. Cache hits inside one compiler process also include rustc's own work. An absent provider event alone cannot prove reuse. Only explicit `IncrementalLoadResult` events count as loads here. Rustc decides whether a result can be reused across revisions. A repeated reference within a session and a validated disk load across sessions are different observations.

The [archived data](../evaluation/results/native) contains receipts and selected profile counts. Raw self-profiles can include local paths and are excluded. To reproduce the Cargo witnesses as well, run the experiment in a fresh directory. The [generated-client throughput study](../evaluation/SCALING.md) uses the default stable wrapper, with neither driver instrumentation nor profiling in its timed runs.
