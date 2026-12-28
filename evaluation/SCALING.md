# Exhaustive scaling protocol

The [registered specification](scaling.json) fixes the plans, widths and number of repetitions. The [runner](sweep.py) tests two questions separately.

1. What throughput does the new build achieve on the five original plans, keeping both version-compatible and major-migration aggregates?
2. How does throughput change as the number of independent local choices increases on the three compatible-version pairs?

The additional widths are 4, 6, 8 and 10. The runner keeps each plan's original order, appends distinct exercises from the specification and takes prefixes. Each flag changes one body or forwards one dependency feature. Each workload has a fixed original baseline and candidate. No aggregate combines different widths. Some widths coincide with an original plan and are repeated as a check on variability.

## Controls

All arms run on a single Linux x86-64 host. The [workflow](../.github/workflows/sweep.yml) pins Rust 1.94.0 and cargo-hack 0.6.39. It avoids rustup shims for every arm, disables incremental compilation and dev debug information, and requests two Cargo jobs. Each method receives a new target directory per family and trial. Each may reuse its own dependency metadata inside a family. Method order rotates. Plan order also changes across trials.

- **cargo-hack** checks the feature powerset in one client crate per revision.
- **Batched Cargo** checks a workspace of independent clients using `--keep-going`. It separates upstream feature requests to avoid accidental unification.
- **Direct rustc** prepares metadata with Cargo for each upstream context. A fresh stock rustc process checks the complete feature-selected library for each assignment using that metadata. This removes Cargo from the inner loop. This comparator only supports the restricted generated workloads, where the client is independent of Cargo-injected environment variables.
- **Branchline** shares isolated items. The measured run includes reporting, reduction and ordinary Cargo witnesses. It uses the default stable wrapper.

The three controls share a separate client renderer. They provide three timing baselines for the same programs. Their shared renderer is one possible common source of errors. The [finite verifier](verify.py) checks every assignment, requiring equal successful or failing verdicts, upstream features and a shared diagnostic code on failures. The [symbolic verifier](certificate.py) checks the supplied plan and projection separately. All original witnesses are replayed after timing.

The primary metric is the paired ratio of configuration verdicts per child CPU-hour. One build on one release is one verdict. Numerators are identical across arms for each row. For each trial and group, sum child CPU times by method. Divide the control sum by the Branchline sum. Report the median, minimum and maximum of three paired ratios. Absolute rates use the median time. The controls exclude Python preparation and parsing. The entire Branchline process is timed. Discovery, independent verification and downloads are outside the comparison. Results do not measure real project throughput or production prevalence.

## Run

From a fresh checkout, install the pinned compiler and cargo-hack as in the workflow. Use Python 3.12 or newer. A full run performs 30,624 configuration verdicts per arm, including repeated trials. Ensure sufficient scratch space.

```sh
export RUSTUP_TOOLCHAIN=1.94.0 CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_BUILD_JOBS=2
export PATH="$(dirname "$(rustup which rustc)"):$PATH"
cargo build --release --locked --bin branchline
python3 evaluation/fetch.py arrayvec bytes once_cell itoa
python3 evaluation/sweep.py evaluation/results/scale-ci --binary target/release/branchline
python3 evaluation/sweep.py evaluation/results/scale-ci
```

For one short check of the three four-flag plans, add `--smoke` to both Python invocations and choose a fresh output directory. A smoke run does not measure the complete protocol.
