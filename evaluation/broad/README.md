# Wide downstream comparisons

These five cases test the effect of **request redundancy** on unchanged releases of regex and regex-automata. We replace regex-syntax 0.8.6 with 0.8.8. We expect no coded client error on either version. A disagreement, unknown result, unused patch, or incomplete feature inventory invalidates a trial. This is a scaling experiment, with no estimate of ecosystem frequency.

Four plans keep the client's defaults. Most requested switches are already on through defaults. Two switches per client can change the graph. The last plan disables defaults and requests six features independently. That case tests performance when sharing opportunities shrink. The widths and both controls are retained regardless of the measured times.

We use the [unmodified project harness](../projects/) on a fresh target directory for each arm and trial. Each compares identical wrapper requests against both libraries. Cargo-hack exhausts the powerset with a shared target. Grouped Cargo receives a complete, separately observed partition of the Cargo feature trees for free, then checks a representative per group. Branchline pays for its own discovery. Compare CPU time of the entire timed command and its descendants, then take the median of the paired ratios across three rotating orders. Compiler builds, registry downloads, independent graph enumeration and replay are outside all timers.

The [workflow](../../.github/workflows/broad.yml) pins the toolchain, checks cargo-hack bytes and runs the controls. The first smoke run checks every mask once. Subsequent pushes on the study branch and a full manual dispatch measure all rotations. To reproduce a single full case with the listed tools and environment variables, start in the repository root with a fresh output path.

```sh
cargo build --release --locked --bin branchline
python3 evaluation/broad/run.py regex-11 work/results --binary target/release/branchline --cache work/archives
python3 evaluation/broad/run.py regex-11 work/results
python3 evaluation/broad/run.py --controls regex-11 work/results
python3 evaluation/broad/run.py regex-11 work/results --cache work/archives --replay
```

Use `--quick` on collection, verification and replay to check a smoke run. The corruption tests always read the first trial.
