# Throughput replication for Branchline 0.3.0

[All measured workloads](RESULTS.md) · [All 51 paired timing records](summary.json) · [Full per-configuration archive](https://github.com/nazeeh111/Branchline/releases/download/v0.3.0/branchline-0.3.0-sweep.zip)

The [replication](https://github.com/nazeeh111/Branchline/actions/runs/52396446123) reran the [same protocol](../../SCALING.md) on a new worker with the compiler and CLI sources from the [release](../../../releases/v0.3.0/README.md). The two files above are unchanged from the corresponding archive. The release [pins the summary digest](../../../releases/v0.3.0/studies.json).

Run `python3 evaluation/scale_summary.py` to recompute all aggregates of both releases offline. To check coverage one assignment at a time, follow the [archive verification instructions](../../../releases/v0.3.0/README.md#verify-downloads).

The ten-flag workload cleared a tenfold improvement against every control in [the first run](../scaling/README.md) and in this one. At eight flags the median ratio against direct rustc moved from 9.64× to 11.26×. At four flags, bytes alone was slower than both the workspace and rustc controls. Different runners and trials can move the crossover point. This experiment did not isolate the cause of the timing change between releases.
