# From compiler experiments to upstream validation

**Status.** The current source observes actual provider calls and [propagates guards through retained compiler dependency graphs](query-graph.md). The [family cache experiment](../evaluation/results/cache/README.md) measures rustc revalidation across changing Cargo feature requests. The CLI also shares isolated downstream items and groups equivalent complete builds. General reuse of arbitrary compiler answers across contexts remains a proposal. There has been no upstream submission or approval.

The [source observation experiment](../compiler/CONDITIONAL.md) narrows this gap for standalone libraries. It reuses a successful generated query when an alternative revision preserves the complete observed input set. The source selector also computes exact single-edit transitions and joint rollbacks over a family of file choices. The library-wide input guard remains a conservative approximation to a provider-specific read set.

## The operational problem

Consider the [bytes witness](../evaluation/findings/bytes/check/witnesses/0000/after/src/lib.rs). The downstream source and the previously selected implementation can be unchanged. A second implementation can still make inference ambiguous. A cache that checks only the selected method or compares exported signatures is insufficient. It must know that the set of candidates seen by resolution is unchanged, including the absence of alternatives.

Branchline groups many requests for exactly the same body into a single compiler owner. Each client keeps a separate Boolean condition for that request. For a given dependency configuration, the driver can ask for the same concrete answer more than once. Inside one compiler session it checks object identity. Across sessions it relies on rustc's own validation. No pointer, local definition ID or inference variable is transported to another compiler.

A demand may be needed when `metrics` is on, but valid only for clients using the same resolved dependency graph and target. Keeping those conditions separate is essential. The first tells us **where to ask**. The second tells us **where the answer counts**. The reported guard is their intersection with declared support.

## Research behind the design

| Established idea | Consequence for this implementation |
|---|---|
| [Bryant’s decision diagrams](https://aima.eecs.berkeley.edu/~russell/classes/cs289/f04/readings/Bryant%3A1986.pdf) | Boolean regions have canonical identities for a fixed variable order. Counting skipped variables permits exact totals over sparse high-dimensional support. An unfortunate order can still cause exponential growth. |
| [Variability-aware analysis of C](https://www.cs.cmu.edu/~ckaestne/pdf/oopsla12.pdf) | Track presence conditions on local obligations. Keep configurations where multiple definitions coexist distinct from ones in which only one is active. Rust type inference remains with rustc. |
| [Variational execution through bytecode transformation](https://arxiv.org/abs/1809.04193) | Merge equivalent work before evaluating a provider. Split a failed batch and retain the association between each answer and the requests it covers. |
| [Demand-driven incremental computation in Adapton](https://www.cs.tufts.edu/~jfoster/papers/cs-tr-5027.pdf) | Separate the observer’s demand from cache invalidation. Avoid evaluating obligations for regions with no clients. |
| [Shadow symbolic execution](https://srg.doc.ic.ac.uk/publications/shadow-icse-16.html) | Keep versions aligned on the same input, then produce a small witness at a divergence. The variables in this experiment describe builds. It makes no claims about runtime path coverage. |
| [Rust’s query model](https://rustc-dev-guide.rust-lang.org/query.html) and [red-green validation](https://rustc-dev-guide.rust-lang.org/queries/incremental-compilation-in-detail.html) | Keep ordered dependencies, compiler-owned fingerprints and the current type context. An incremental load and a fresh provider invocation are counted separately. |
| [Cargo feature unification](https://doc.rust-lang.org/cargo/reference/features.html) and [conditional compilation](https://doc.rust-lang.org/reference/conditional-compilation.html) | A request mask is not a complete compiler environment. Target-dependent dependencies, weak edges, build scripts and macros constrain sharing. |
| [API compatibility research](https://arxiv.org/abs/2308.14623), [cargo-semver-checks](https://github.com/obi1kenobi/cargo-semver-checks) and [Crater](https://github.com/rust-lang/crater) | Combine an API-oriented search with concrete Cargo reproductions. Generated programs test possible uses. An unmodified released client is stronger evidence of historical impact. |

The contribution here is a specific integration of these ideas with Rust item identities, support policies, conservative replay and multi-candidate evidence. It makes no priority claim for decision diagrams, conditional typing, symbolic comparison or incremental queries.

## A possible compiler interface

A first upstream experiment could be a read-only observer behind an unstable flag. For each query request it would record a stable owner key, a context-local result identity, an ordered sequence of input observations and an outcome including emitted diagnostics. A build family would assign a guard to each request. Temporary identifiers and region variables must be remapped or kept inside their original session.

An observer must be able to distinguish a successful provider, an in-memory hit, an incremental load, a cycle, a cancellation and an error. Each explicit input read needs a stable fingerprint or a value that can be checked in the receiving world. Useful initial providers are item signatures and type-check results of bodies free of expansion side effects.

### Validation procedure proposed for a second experiment

1. Start with the supported requests for one provider key and a candidate trace. Exclude incompatible compiler versions, target specifications, command-line modes and crate identities.
2. Revalidate the ordered reads against the current world. A read may introduce a smaller valid region. Continue along the old trace only inside that region.
3. At the first changed read, hand the complement back to the provider. Later control flow may read entirely different dependencies. Never validate a stale suffix as though it were the new trace.
4. Include failed name lookups, applicable trait and inherent implementation sets, negative coherence facts, macro inputs, relevant environment observations and dependency metadata. Untracked effects require fresh execution.
5. Rebind a validated answer inside the receiving context. Keep source spans and diagnostic provenance separate when equivalent values have different locations. If rebinding cannot be proved correct, recompute.
6. Refuse to publish results from aborted computations. Merge equal values only after checking equivalent obligations and effects. Keep unsupported and exhausted regions explicit.

For a deterministic provider, this is a conditional induction argument. Equal observations in the same order entail the same next read or return. When a comparison fails, fresh evaluation starts a new trace. At every split the continuing and recomputed regions are disjoint and their union equals the input region. The argument relies on observing all relevant dependencies and effects. The current extension does not have that visibility into every rustc provider and never asserts this stronger property.

## Acceptance experiments

- Add an impl without editing the previously selected item. Require the [bytes and arrayvec probes](../evaluation/FINDINGS.md) to invalidate in exactly the affected contexts.
- Select the same dependency in a build script and an inactive platform section. Require an unresolved normal edge, even when Cargo emits an artifact.
- Preserve an existing type signature while changing a body. Require the observer to distinguish revalidation from an actual provider call and report any diagnostic drift.
- Replay edits and reversions with shared and fresh compiler state. [The sixteen-proposal study](../evaluation/results/revisions/README.md) gives concrete inputs and a finite oracle. Repeat with different proposal orders before extending the reuse policy.
- Exercise nested macros, build scripts, generics, specialization, negative lookups, cycles and exhausted resource budgets. Compare against fresh ordinary builds and report unresolved regions separately.
- Measure memory, peak retained compiler state and CPU alongside coverage. Evaluate code unseen during rule development. On real libraries include the time to obtain a trustworthy dependency graph.

An extension for batches of generated patches can reuse this protocol regardless of who produced each patch. Checkouts must be isolated, inputs frozen, and untrusted build-time code executed without credentials. The [candidate comparison rule](frontier.md) already handles incomplete evidence without giving speculative patches an advantage.
