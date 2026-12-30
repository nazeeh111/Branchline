# Wide downstream comparisons

These five cases test the effect of **request redundancy** on unchanged releases of regex and regex-automata. We replace regex-syntax 0.8.6 with 0.8.8. We expect no coded client error on either version. A disagreement, unknown result, unused patch, or incomplete feature inventory invalidates a trial. This is a scaling experiment, with no estimate of ecosystem frequency.

Four plans keep the client's defaults. Most requested switches are already on through defaults. Two switches per client can change the graph. The last plan disables defaults and requests six features independently. That case tests performance when sharing opportunities shrink. The widths and both controls are retained regardless of the measured times.

We use the [unmodified project harness](../projects/) on a fresh target directory for each arm and trial. Each compares identical wrapper requests against both libraries. Cargo-hack exhausts the powerset with a shared target. Grouped Cargo receives a complete, separately observed partition of the Cargo feature trees for free, then checks a representative per group. Branchline pays for its own discovery. Compare CPU time of the entire timed command and its descendants, then take the median of the paired ratios across three rotating orders. Compiler builds, registry downloads, independent graph enumeration and replay are outside all timers.

The [workflow](../../.github/workflows/broad.yml) pins the toolchain, checks cargo-hack bytes and runs the controls. The first smoke run checks every mask once. Choose full on manual dispatch to measure all rotations. To reproduce a single full case with the listed tools and environment variables, start in the repository root with a fresh output path.

```sh
cargo build --release --locked --bin branchline
python3 evaluation/broad/run.py regex-11 work/results --binary target/release/branchline --cache work/archives
python3 evaluation/broad/run.py regex-11 work/results
python3 evaluation/broad/run.py --controls regex-11 work/results
python3 evaluation/broad/run.py regex-11 work/results --cache work/archives --replay
```

Use `--quick` on collection, verification and replay to check a smoke run. The corruption tests always read the first trial.

## Results on the pinned releases

The [three rotations](https://github.com/nazeeh111/Branchline/actions/runs/52653537609) checked **51,072 requests per arm** in total. Every verdict agreed. There were no regressions on these releases. Requests include both API versions. The five plans overlap, so their sum is a count of work and includes repetitions.

| Client plan | Requests | Effective builds | Branchline CPU seconds | Throughput vs cargo-hack | Throughput vs grouped Cargo |
|---|---:|---:|---:|---:|---:|
| regex, 8 flags | 512 | 8 | 12.59 | 2.52× | 0.96× |
| regex, 11 flags | 4,096 | 8 | 12.31 | 18.66× | 0.98× |
| regex-automata, 11 flags | 4,096 | 6 | 15.09 | 18.19× | 0.95× |
| regex-automata, 12 flags | 8,192 | 6 | 9.85 | 42.38× | 0.92× |
| regex without defaults, 6 flags | 128 | 128 | 83.32 | 0.90× | 0.90× |

Higher ratios mean more verified requests per CPU-hour. Each ratio is the median of three paired control-to-Branchline CPU times. The CPU column is a separate median. Different plans ran on separate hosts. Compare within each row.

The 12-flag requests resolve to **three** effective client and API feature sets per revision. Instrumenting the Pike VM implies logging. Most flags are already active. All three rotations beat cargo-hack by at least 41× on this particular workload. Grouped Cargo beat Branchline on every plan. Disabling defaults removes the redundancy in the six-flag control. On this control the time spent proving equivalence is a cost.

### Recheck the saved measurements offline

Use Python 3.11 or newer from the repository root.

```sh
python3 -B evaluation/broad/evidence.py
```

The [raw observations](observations.json.xz) preserve the input identities, graph for every request, control command schedules, Cargo artifact records, Branchline reports and per-trial timings. The checker reconstructs both controls, compares them against the decision diagrams and rejects mutated records. It does not execute any recorded code. The [archiver](evidence.py) binds the original GitHub artifact hashes to [source 8edf82c](https://github.com/nazeeh111/Branchline/tree/8edf82cf47edc90295e5a51704008d6143c595ea). Reproduction from the pinned crates is independent of the Actions retention period.
