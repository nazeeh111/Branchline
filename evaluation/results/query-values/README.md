# Observe a query key and its results separately

A Rust type check can be requested again, return a different answer, or be rerun and return the same answer. [Two independent runs](results.json) reproduced the same controlled fingerprints, coverage counts and hashes of all three complete result tables. The [first run](https://github.com/nazeeh111/Branchline/actions/runs/52416822822) introduced the index. The [second](https://github.com/nazeeh111/Branchline/actions/runs/52418147101) checked the offline inspector and added a no-budget test.

## A controlled type change

The [native test](../../../compiler/probe.py) edits one function and keeps another constant. A query key identifies each owner throughout. With stable compiler options and one working directory, the first function gives these observations.

| Step | Statement | Type-check provider calls | Disk loads | Result fingerprint |
|---|---|---:|---:|---|
| 0 | `let _: u32 = 1;` | 1 | 0 | A |
| 1 | Same | 0 | 1 | A |
| 2 | `let _: u32 = 2;` | 1 | 0 | A |
| 3 | `let _: u64 = 1;` | 1 | 0 | B |
| 4 | `let _: u32 = 1;` | 1 | 0 | A |

A and B abbreviate the two actual type-check result fingerprints in [the control rows](results.json). The second function's unchanged result loaded four times. A final incompatible value was rejected without emitting a successful graph. A change in a literal can affect runtime behavior even when the type-check result is unchanged.

## Conditions on the results

[Pulse's two clients](../../../examples/pulse/observed.json) share one expression reading a slot. Both still compile. 20 of the 24 demands share one type-check fingerprint. The four with a different result all use the `narrow` revision and the `compact` feature. The recorder needs `metrics` and the panel needs `live`. Separate method observations verified the change from `u16` to `u8`. A second, stable expression has one result for all twelve demands.

[The once_cell example](../../plans/once_cell-observed.json) has two results for the `clone` expression, each serving two assignments, and one result for the four inspections. The [independent type constraints](../observations/README.md) show why a caller expecting a reference fails. A changed fingerprint on its own cannot establish a failure.

In [the deliberately failing Pulse family](../../../examples/pulse/plan.json), 291 of 294 active item demands have results. The three remaining demands were in failed checks. A budget of zero on the compatible Pulse family yielded no fingerprints and recorded all 36 demands as missing. A demand counts one item in one consumer build. Several items can belong to one build.

## Reproduce

Use the [pinned compiler setup](../../../compiler/README.md) from this checkout, followed by these commands.

```sh
code=0
target/debug/branchline check examples/pulse/observed.json --family-cache --audit \
  --trace-queries --observe-types --driver target/branchline-driver --out work/typed || code=$?
test "$code" = 0
target/debug/branchline values work/typed 0
target/debug/branchline trace work/typed 0 --html typed.html
```

[The full workflow](../../../.github/workflows/query-values.yml) additionally checks raw self-profile events, result membership, the forecast of each guard by exhaustive mask enumeration, and the ordinary Cargo witnesses. [The checker](../../query_values.py) verifies the recorded result files without calling the CLI when run without `--binary`. [The dependency protocol](../../../docs/query-graph.md#result-fingerprints) explains exactly what can be inferred.
