# Can rustc reuse a type check when a dependency feature changes?

**Yes, for 43 observed loads in this study.** In each case the preceding successful build in that cache used a different feature request and a different resolved feature set on the tested dependency. Fourteen of those pairs also changed revision. The other 29 changed features within a single revision. [Hosted experiment](https://github.com/nazeeh111/Branchline/actions/runs/52390895200) · [paired measurements](summary.json) · [artifact identities](receipt.json)

| Input | Ordinary checks per mode | Regressions | Owners | Provider calls with fixed requests | Provider calls with a shared cache | Loads across requests |
|---|---:|---:|---:|---:|---:|---:|
| [Pulse](../../../examples/pulse/plan.json) | 120 | 3 | 29 | 26 | 14 | 12 |
| [16 revisions](../revisions/README.md) | 544 | 246 | 130 | 56 | 55 | 22 |
| [arrayvec](../../plans/arrayvec.json) | 512 | 64 | 31 | 31 | 27 | 4 |
| [bytes](../../plans/bytes.json) | 256 | 64 | 26 | 26 | 16 | 5 |
| [once_cell](../../plans/once_cell-clean.json) | 128 | 32 | 13 | 13 | 13 | 0 |
| Total | 1,560 | 409 | 229 | 152 | 125 | 43 |

Each row uses the same probes in both modes. The first two inputs are controlled experiments. The remaining three use published Rust releases with generated clients. Regressions count failing baseline-to-candidate comparisons where the baseline passed. The total includes separate comparisons to a shared baseline in families with several revisions.

The 229 owners count selected downstream functions once per successful batch. Each has either one observed type-check provider call or a load. The [observer](../../../compiler/graph.rs) counted calls to rustc's original providers. For every owner, [a second implementation](../../query_graph.py) matched the count and the disk marker against rustc's own self-profile. There were 77 disk loads with fixed requests and 104 with a shared cache. In the latter, 61 had no immediately preceding successful batch we could pair. We kept them separate.

**43 loads and 27 fewer calls answer different questions.** The first describes consecutive sessions. The second compares the work across two complete schedules. Changing the cache can displace reuse between revisions, as the sixteen-version experiment illustrates. The once_cell plan has no forwarded switches and received no benefit. These results measure compiler work on successful owners only. They do not measure throughput, include every internal query or establish the origin of a particular cached byte.

[Inspect a real feature transition offline](../feature-loads/README.md). The v0.3.0 replication matches every provider count above.

## What changed

`--incremental` keeps one private compiler directory for each target, ordered set of selected items and dependency request. `--family-cache` uses one per target, keeps stable function names, and replaces its generated file atomically as the selection changes. Both delegate invalidation to rustc. [Read the protocol and limits](../../../docs/query-graph.md#comparing-adjacent-batches).

The study paired every supported assignment with a separate ordinary Cargo check in both modes. It compared the exact pass or fail verdict, set of diagnostic codes and resolved dependency features for every tuple of consumer, target, revision and assignment. No audit was skipped, disagreed or left unresolved. The study additionally checks every witness, the synthetic mutation oracle and all the owner events. The [test of a new conditional trait impl](../../../tests/end_to_end.rs) exercises a negative lookup, the conflicting implementation, an explicitly typed control and a reversion.

## Check or reproduce

`python3 evaluation/cache_summary.py` checks the published arithmetic and the summary digest offline. To regenerate every raw result, install the [matching driver](../../../compiler/README.md) on Linux x86-64, then run from a fresh checkout. The download step uses the corpus lock. The compiler runs offline after setup.

```sh
export RUSTUP_TOOLCHAIN=nightly-2026-03-05 CARGO_INCREMENTAL=0
rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal --component rustc-dev,llvm-tools-preview
bash compiler/build.sh
cargo build --locked --bin branchline
python3 evaluation/fetch.py arrayvec bytes once_cell
for case_name in pulse arrayvec bytes once_cell-clean series
do
  python3 compiler/family_study.py "work/cache/$case_name" --case "$case_name" \
    --binary target/debug/branchline --driver target/branchline-driver
  python3 compiler/family_study.py "work/cache/$case_name" --case "$case_name"
done
python3 evaluation/cache_summary.py --compare work/cache
target/debug/branchline trace work/cache/pulse/family --html work/cache/queries.html
```

The first invocation captures the raw self-profile. The second checks its selected events, graph, clients and load records without Rust. Repeating the computation can change report hashes because timings differ. Each `family/loads.json` lists the previous and current node, matching item and key, revisions, requests, resolved features and the current consumer guard roots. Inspect either endpoint with `branchline trace DIR RUN NODE`. The [workflow](../../../.github/workflows/family.yml) runs the cases on separate workers and omits local profiles from downloadable records.
