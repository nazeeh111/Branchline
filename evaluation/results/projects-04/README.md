# Whole-library timing records

[Study procedure](../../projects/README.md) · [All three trial summaries](../../../releases/v0.4.0/projects.json) · [Workflow](https://github.com/nazeeh111/Branchline/actions/runs/52429958455) · [Download and verify](../../../releases/v0.4.0/README.md#verify-downloads)

The four linked JSON files are unchanged copies of the `summary.json` files in the release archives. They retain child CPU and wall time for each trial and arm. The table shows median child CPU seconds. Each test includes both dependency revisions or, for prost-reflect, all three.

| Workload | Requests | Effective builds | Branchline | cargo-hack | Grouped Cargo |
|---|---:|---:|---:|---:|---:|
| [syn, defaults on](syn-defaults.json) | 256 | 8 | 10.87 | 25.74 | 10.14 |
| [syn, defaults off](syn-explicit.json) | 32 | 32 | 15.91 | 13.70 | 13.33 |
| [serde_json](serde-json.json) | 32 | 16 | 11.49 | 11.11 | 10.15 |
| [prost-reflect](prost-reflect.json) | 24 | 24 | 43.19 | 32.26 | 31.63 |

With syn defaults on, throughput was 84,763 requested verdicts or 2,649 effective builds per child CPU-hour. Five toggles already belonged to the default features. The second syn workload varies four independent features with defaults off. All 32 requests there select different builds.

Across this specific mix, taking the sum of each arm’s CPU seconds for each trial number gives median ratios of **1.009× against cargo-hack** and **0.802× against grouped Cargo**. The three ratios ranged from 1.003 to 1.013 and from 0.797 to 0.806 respectively. The workloads ran on separate workers. This descriptive sum gives each measured second equal weight. It cannot estimate a typical crates.io project’s performance.

The three dependency releases for prost-reflect produced zero, eight and zero failures in each trial. The wrapper and whole client must both compile to verify success. For failure, the control records the client’s actual compiler feature arguments and dependency artifact. The verifier rejects swapping failed compilation records even when the error codes agree.

Run `python3 evaluation/project_summary.py` to recompute the rates, ratios, trial counts and release hashes with no Rust tools or network. Use the complete archives to replay the original compiler evidence or inspect individual commands.
