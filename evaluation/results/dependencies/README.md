# Which builds needed one rustc query?

This is a complete dependency trace for the [Pulse example](../../../examples/pulse/plan.json). Use the source CLI from this checkout. Viewing the saved records needs no nightly toolchain and does not invoke Cargo inside the analyzed projects.

```sh
cargo build --locked --bin branchline
target/debug/branchline trace evaluation/results/dependencies
target/debug/branchline trace evaluation/results/dependencies 0
target/debug/branchline trace evaluation/results/dependencies 0 296
target/debug/branchline trace evaluation/results/dependencies 2 296 --json
target/debug/branchline trace evaluation/results/dependencies 2 296 --html queries.html
```

Open `queries.html` offline. Each column shows a successful batch. Each cell gives a type-check node number local to that batch. From the disk load in run 2, visit the previous run, switch to the borrow check or follow an edge. Search accepts an exact node number, a query kind or a complete key. The graph and consumer counts come from the same verified records as the CLI.

In the [first batch](query-graphs/0.json), the type check of item 2 is **node 296**. Two consumers need it. Each has eight supported feature choices with `live` on and `compact` off. A single provider call served both requests. Node 147 (`type_of`) is one of its prerequisites. Other functions also reach that node. Inspect it with the same command and change the last number to 147.

The [second revision](query-graphs/2.json) loads item 2's type-check result from disk. In that same batch, item 0 at node 218 is green but ran its provider again. Green means rustc considered the result unchanged. The provider hook and [independent self-profile events](providers.json) distinguish recomputation from loading. Node numbers belong to one session. Identify corresponding owners across sessions by the batch's lane, revision and item, then check the saved key.

## Test design and outcomes

The [Linux run](https://github.com/nazeeh111/Branchline/actions/runs/52349411067) used [24b5926](https://github.com/nazeeh111/Branchline/tree/24b5926e38c5d42f1dc5218762a227c59fc5ae8d) and the [pinned compiler](../../../compiler/README.md). The first row is the example saved here. The next two rows use the [same sixteen proposed changes](../revisions/README.md) in opposite orders. Each order starts with the original baseline and fresh compiler state.

| Count across successful batches | Pulse | Forward | Reverse |
|---|---:|---:|---:|
| Guarded reads | 41 | 216 | 216 |
| Function owners | 29 | 130 | 130 |
| Reachable nodes in retained graphs | 2,563 | 14,114 | 14,114 |
| Recorded edges | 7,980 | 39,316 | 39,316 |
| Nodes reached from multiple items | 952 | 1,098 | 1,098 |
| Nodes reached by multiple consumers | 1,456 | 5,352 | 5,352 |
| Type-check providers executed | 26 | 56 | 56 |
| Among those, green after recomputation | 12 | 12 | 12 |
| Type checks loaded from disk | 3 | 74 | 74 |
| Borrow-check providers executed | 29 | 130 | 130 |
| Ordinary Cargo audits | 120 | 544 | 544 |
| Newly failing pairs relative to the baseline | 3 | 246 | 246 |

The counts include repeated sessions. Both revision orders matched the independently calculated set of broken builds, the ordering of candidate patches, the Cargo audits and the self-profile counts. An observed overlap in the graph is evidence of shared demand. It does not measure CPU savings. These instrumented runs are separate from the [throughput study](../scaling/README.md).

## Verify and reproduce

- `python3 evaluation/query_graph.py evaluation/results/dependencies` re-derives all consumer groups by walking from each function independently. It checks the provider counts against [the selected profile events](providers.json). `python3 compiler/test_trace.py target/debug/branchline evaluation/results/dependencies` compares CLI counts with all local masks and rejects twelve altered records in both readers.
- [The report](report.json) and six graph files cover the successful Pulse batches. The example omits Cargo witness directories and raw profiles. [The study record](study.json) gives the aggregates for all three schedules. [The source run and hashes](receipt.json) identify the export.
- For the full replay follow [the workflow](../../../.github/workflows/graph.yml). From a clean checkout with the tested nightly and driver, run `python3 compiler/trace_study.py work/trace --binary target/debug/branchline --driver target/branchline-driver` and then `python3 compiler/trace_study.py work/trace`. The first command uses rustc's raw profile streams. The second verifies the stored provider events and graphs without executing the compiler.

[Why the projection works](../../../docs/query-graph.md) explains why the observer cannot certify an arbitrary cache hit across compiler sessions.
