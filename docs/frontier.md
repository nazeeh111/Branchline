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
