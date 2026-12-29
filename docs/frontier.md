# Compare competing patches

Give the first revision the baseline checkout. List each proposed revision once, in any order. Branchline evaluates every proposal against the same baseline. The order can change the amount of incremental reuse. It does not set a preference between proposals.

```sh
cargo build --locked --bin branchline
code=0
target/debug/branchline check examples/pulse/plan.json --out work/choices || code=$?
test "$code" = 1
target/debug/branchline frontier work/choices
target/debug/branchline frontier work/choices --json
```

The demo has two proposals. `narrow` breaks three configurations of the recorder. `preserve` breaks none. Branchline shows the smaller regression set and gives a concrete assignment where the retained build makes a difference. You can run `frontier` on an existing report without compiling or opening its checkouts.

## What makes one proposal better here

A build is identified by the consumer, target and exact feature selection. Start with the set of confirmed regressions for each candidate. Add every unresolved build to obtain a conservative upper bound. Some unknowns may turn out to have failed even in the baseline.

The command lists A under B’s `strictly_better` alternatives only when both of the following hold.

1. Every confirmed or possible new break in A is already confirmed broken in B.
2. A retains at least one build that B provably breaks.

This is a sufficient condition for A to have a strictly smaller set of regressions no matter how unresolved cases turn out. It compares identities. Two candidates breaking disjoint sets of ten builds remain incomparable. A candidate with fewer breaks can also be incomparable if it newly breaks a different build. No ordering is reported after an audit disagreement or a skipped required audit.

The JSON `avoided` count describes confirmed breaks of B retained by A. Its example selects the first differing consumer and target in plan order and a smallest assignment within that difference. A recommendation about performance, runtime correctness or the value of a feature requires additional evidence. A smaller regression set can still include regressions.

## Batches of generated revisions

Put each proposed patch in its own immutable checkout and keep the toolchain, registry cache, target and environment fixed. One plan can hold up to 63 candidates. Treat code from a generator as untrusted until reviewed, including build scripts, manifests and procedural macros. Prefer credential-free disposable machines. The [16-proposal experiment](../evaluation/results/revisions/README.md) exercises this workflow and checks the comparison relation against explicit sets.

## Choose a small set of checks

Use `suite` when the question is which concrete downstream builds can tell the recorded proposals apart. This is useful when comparing multiple generated patches. Two revisions that agree everywhere on the original policy remain indistinguishable by these tests. For a release decision, keep using the full declared policy.

```sh
cargo build --locked --bin branchline
target/debug/branchline suite evaluation/results/feature-loads
target/debug/branchline suite evaluation/results/feature-loads --plans work/selection --json
target/debug/branchline check work/selection/case-0000.json --direct --out work/probe
```

The last command deliberately exits 1. The selected recorder build turns on `compact` and `metrics`. It passes on `published` and `preserve`, then fails on `narrow` when checked in isolation. The two passing revisions have equal outcomes across this policy.

### Guarantee

For each client and target, start with its support region. Split it by the known pass, known failure and unknown regions of every revision in turn. This produces disjoint regions with a constant vector of statuses. Every assignment belongs to one region. Every assignment in that region distinguishes exactly the same unordered pairs of revisions. One representative therefore suffices. The representative has the fewest enabled flags in its region. Complementary pass and fail vectors distinguish the same pairs and can share a representative.

Take the union of all pairs with known opposite outcomes. The selection problem is to cover that union using as few representatives as possible. A greedy cover supplies an upper bound. For a lower bound, divide the number of remaining pairs by the largest number any one test can still cover, rounding up. Also find a clique of pairwise distinguishable revisions. A clique of size 16, for example, needs at least four binary observations to encode 16 different outcomes. Filling unknowns with zero cannot erase any pair distinguished by a known pass versus a known failure, so this bound also holds for incomplete tables.

The solver chooses a remaining pair and explores tests that cover it, trying larger gains first. Every valid solution must include one of those tests. A branch can be pruned once its lower bound cannot improve the best known solution. Reaching the root lower bound or finishing all potentially improving branches establishes minimum cardinality. `minimum_proven` records this distinction. No secondary minimum on cost, wall time or enabled flags is implied.

- `distinguished` cites a test by its zero-based position in `tests`. A known difference suffices, even when some other configurations are unresolved.
- `same_outcomes` requires known, identical verdicts everywhere under this policy.
- `unresolved_pairs` have no known difference and at least one missing observation. Skipped required audits and audit disagreement withhold the selection altogether.

### Limits and replays

`--max-search N` defaults to 100,000 search states. Zero requests the greedy solution with its initial lower bound. A bound of four million candidate evaluations and a depth limit of 64 further constrain the search. An interrupted search still returns a verified cover with a lower bound. The exact partition allows 65,536 regions and 4,096 distinct separating choices. Exceeding either limit stops selection with a diagnostic. The underlying report is unchanged.

Reading a saved report needs no compiler or original checkout. `--plans DIR` needs the input paths recorded by the report. It writes one concrete plan for each test, preserves revision order and rebases paths relative to a fresh directory. It also writes `suite.json`. Plan bodies are limited to 64 MiB in total. Re-running the plans requires trusted inputs. Check that the referenced sources and compiler still match the original study. The exporter does not copy or pin a checkout.

See the [sixteen-proposal result](../evaluation/results/separation/README.md) for an independent count over every smaller suite, the per-pair assignments, new Cargo controls and limits on generalization.
