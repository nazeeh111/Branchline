# A cache load across both a feature and a revision change

In [this trace](report.json), Pulse’s `receive` body was type checked on `narrow` with `compact` enabled and then requested on `preserve` with `compact` disabled. The compiler assigned different local node numbers to the same function. Inspect both without compiling the analyzed crates.

```sh
branchline trace evaluation/results/feature-loads 5 207
branchline trace evaluation/results/feature-loads 6 296
branchline trace evaluation/results/feature-loads 6 296 --html shared.html
```

The predecessor at [run 5, node 207](query-graphs/5.json) and the [current node 296](query-graphs/6.json) share the same type-check key. rustc loaded the result in run 6. The new guard applies to `live` with `compact` off for the recorder and the viewer, eight assignments each. The [twelve paired loads](loads.json) record the before and after requests, resolved dependency features, local node numbers and current guard roots. A failed batch breaks the chain. [The protocol](../../../docs/query-graph.md#comparing-adjacent-batches) explains the inference boundary.

This directory, except for this page, is the `family/` portion of the [cache-pulse archive](https://github.com/nazeeh111/Branchline/releases/download/v0.3.0/branchline-0.3.0-cache-pulse.zip). The [replication](https://github.com/nazeeh111/Branchline/actions/runs/52396481172) produced it. It preserves the relative paths to [Pulse](../../../examples/pulse/plan.json). Check the evidence with Python 3.12+, the CLI and Cargo from a repository checkout.

```sh
python3 evaluation/query_graph.py evaluation/results/feature-loads
python3 compiler/test_trace.py "$(command -v branchline)" evaluation/results/feature-loads
python3 evaluation/verify.py evaluation/results/feature-loads --replay
```

The independent checker follows every graph root, enumerates masks, compares the exported view with the CLI and rejects twelve altered records. [The comparison](../cache/README.md) reports the same measurements across five inputs.
