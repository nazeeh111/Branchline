# Generated-client replication for Branchline 0.4.0

[Timing table](RESULTS.md) · [All 51 trial records](summary.json) · [Per-assignment archive](https://github.com/nazeeh111/Branchline/releases/download/v0.4.0/branchline-0.4.0-sweep.zip)

The [Linux run](https://github.com/nazeeh111/Branchline/actions/runs/52425325174) repeated 17 generated workloads three times with rotated order. Each arm classified 30,624 requested builds including repeated trials. Every included assignment was checked against all three controls. See [how child CPU time was measured](../../SCALING.md).

At ten flags Branchline reached a median 41.42 times the throughput of direct rustc with Cargo metadata. The compatible release pairs at their initial widths reached 6.08 times. On bytes at four flags, batched Cargo and direct rustc were faster. These rates concern isolated generated clients. [The unmodified library study](../../projects/README.md) had different controls and much lower ratios.

The two files above are the original table and machine-readable summaries. From the repository root, run `python3 evaluation/scale_summary.py` to verify each row, the order of every comparison, the aggregate rates and the release digests. The [full archive checks](../../../releases/v0.4.0/README.md#verify-downloads) also reconstruct each control’s verdicts.
