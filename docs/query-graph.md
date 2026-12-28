# From consumer guards to rustc dependencies

**Scope.** For a successful compiler batch, identify which requested downstream checks reach each recorded rustc dependency. [Try the saved example](../evaluation/results/dependencies/README.md). A guard is a Boolean condition on the switches in a plan.

## From a body to two real query roots

[The driver](../compiler/graph.rs) installs Rust's original [type-check and borrow-check providers](https://github.com/rust-lang/rust/blob/b90dc1e597db0bbc0cab0eccb39747b1a9d7e607/compiler/rustc_middle/src/queries.rs#L1249-L1272) behind two counters using [the compiler callback](https://github.com/rust-lang/rust/blob/b90dc1e597db0bbc0cab0eccb39747b1a9d7e607/compiler/rustc_interface/src/interface.rs#L355). It invokes each original provider with the original context and key, increments the count on return, and returns that same value. Per-process storage holds function pointers and counts keyed by local item identifiers. Compiler-owned results stay in their session.

After successful analysis, each selected owner contributes a `typeck` and a `mir_borrowck` root. The driver uses the owner's definition path hash to find the actual nodes in [rustc's retained graph](https://github.com/rust-lang/rust/blob/b90dc1e597db0bbc0cab0eccb39747b1a9d7e607/compiler/rustc_middle/src/dep_graph/retained.rs). It copies reachable node identities and edges while the graph is locked. It runs no compiler queries under that lock. The snapshot preserves each node's dependency kind, key fingerprint, incremental color and debug load marker. Dependencies are deduplicated and sorted. The serial order of provider reads cannot be recovered from this snapshot.

## One guard per consumer on every observed node

A read is a triple of body, consumer and condition. Its condition already intersects the global policy, the consumer policy, the selected dependency feature request, the body activation condition and the portion where projection is allowed. A root receives the identifiers of all the corresponding reads. In an edge from a query to a dependency, pass that query's set of read identifiers to the dependency by union.

The [coordinator](../src/compiler/graph.rs) walks nodes from larger to smaller indices. Each edge points to a smaller index. It interns equal sets, memoizes repeated unions, and gives each node a compact index into a table of distinct final sets. The group records retain the original read identities. They can distinguish two consumers with identical conditions.

For a selected node and consumer, the [inspector](../src/trace.rs) takes the Boolean union of that consumer's guards in its group. This avoids double counting a configuration reached through several functions. The JSON output preserves the individual decision-table roots under `source_guards`. These remain exact even when a long human-readable formula is abbreviated.

### Argument for exactness on the recorded graph

Every read at a root has a path of length zero. Assume that every larger-index node already has precisely the reads that can reach it. Every nonempty path to the current node ends in an edge from one of those larger nodes. Propagating their sets therefore supplies every reachable read, and every propagated read extends a real path by one edge. Adding the root's own reads if applicable completes the induction. Idempotent union handles multiple paths. Grouping retains exactly the distinct sets. The final Boolean union is precisely the feature assignments of this consumer that supplied at least one such read.

The traversal visits each edge once in addition to the cost of set unions. Distinct guard sets and decision diagrams can still grow rapidly. The Python [independent checker](../evaluation/query_graph.py) instead starts at each pair of roots and follows edges to exhaustion before comparing the exact sets.

## Boundary of the evidence

- These are recorded demand paths in the selected batch. Some paths reflect work shared by the compiler's batch itself. A path does not establish that a change would invalidate a query, or that every independent single-client compilation would read the same inputs.
- The compiler deliberately treats retained edges as debug data. [The encoder](https://github.com/rust-lang/rust/blob/b90dc1e597db0bbc0cab0eccb39747b1a9d7e607/compiler/rustc_middle/src/dep_graph/serialized.rs#L625-L642) can skip observations if the retained graph is locked. A missing edge never proves independence. The graph omits the control-flow order, full environment and some side effects required for independent cache validation.
- A key fingerprint identifies a query key. It does not describe the returned value. Green and red are compiler observations of change, not counters of provider work. Provider counts are recorded only for selected type-check and borrow-check roots. `null` in the CLI means uninstrumented.
- Failed analysis produces no positive graph. Missing, inconsistent or malformed observations invalidate the affected successful batch. The final check can still use independent Cargo evidence where available. Empty carriers can have zero roots. Direct projects have no synthetic owner graph.
- Reuse across revisions still belongs to rustc's red-green implementation inside a matching incremental lane. Branchline never imports a compiler value with a matching fingerprint into a different type context. The [upstream design](upstream.md) describes what a general compiler interface would need.
