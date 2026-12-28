# At what size does query sharing pay off?

The [Linux experiment](https://github.com/nazeeh111/Branchline/actions/runs/52277101156) used [9b50fb7](https://github.com/nazeeh111/Branchline/tree/9b50fb73ffaa618a9afd4bd111189dc72b62ccd6). Each of 17 workloads ran three times. Every arm was checked on 30,624 configuration verdicts across the repetitions. The same case can appear in both parts of the experiment. These counts measure work, not independent deployments.

The [fixed specification](../../scaling.json) adds one distinct use per flag or requests an upstream Cargo feature. On the **ten-flag** versions of arrayvec, bytes and once_cell, all three paired trials exceeded 10× each baseline. Against the direct rustc loop, the aggregate median was 37.29× and the three ratios ranged from 36.79× to 37.50×. This includes 6,144 verdicts or 3,072 baseline/candidate pairs per trial. Of those pairs 1,280 regressed. The clients are generated and share many bodies. No major transition contributes to this row.

| Generated workload | vs cargo-hack | vs batched Cargo | vs direct rustc |
|---|---:|---:|---:|
| Original compatible subset | 16.31× | 6.20× | 5.53× |
| Original primary including the itoa migration | 27.87× | 10.84× | 9.77× |
| 4 flags per compatible pair | 2.30× | 1.18× | 1.16× |
| 6 flags | 7.52× | 3.09× | 2.87× |
| 8 flags | 28.06× | 10.73× | 9.64× |
| 10 flags | 114.37× | 45.70× | 37.29× |

**Small inputs can cost more.** At four flags bytes measured 0.93× the throughput of both batched Cargo and direct rustc. Upstream compilation, isolating a failed item and rechecking witnesses still cost time when there are few assignments to share. The 10× target is workload dependent. The width experiment does not establish that every ten-feature crate has this sharing structure.

## Inspect the measurements

- [Full table](RESULTS.md) includes each library separately. [Individual records](summary.json) contain the child CPU and wall times, environment, input, binary, per-mask control and report digests. The ratio in each cell is the median paired throughput ratio. The absolute rates extrapolate from short measurements.
- [Protocol](../../SCALING.md) explains the timing intervals, Cargo workspace partitioning, shared control renderer and Rust settings. The older [two-arm study](../release/RESULTS.md) used a different environment and is not pooled here.
- `python3 evaluation/scale_summary.py` checks the plan hashes, counts, order, aggregate rates and printed table from this checkout. It does not execute the workloads.
- To verify every mask, obtain the `branchline-0.2.0-sweep.zip` evidence from the v0.2.0 release and extract it in a clean checkout under `evaluation/results/scale-ci`. Run `python3 evaluation/sweep.py evaluation/results/scale-ci` and compare the resulting `summary.json` with the one here. No Rust installation or downloads are needed to inspect the archived records. Rebuild the source comparisons with the commands in the protocol.
