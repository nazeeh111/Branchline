# Guarded compiler queries

Branchline answers a finite question. For each downstream consumer, target and assignment allowed by its support predicate, does the generated or explicitly selected library still check? It compares a baseline to each candidate separately. The reusable units are isolated downstream items. The tool does not enumerate arbitrary Rust programs. One assignment selects a set of local features. A guard is the Boolean expression identifying exactly those assignments where a fact applies.

## Where work is shared

1. Intern the exact bytes of each function body. Keep the original probe IDs. For each consumer, union the conditions of aliases for that body and intersect with support.
2. Use reduced ordered Boolean decision diagrams in plan feature order. Group supported assignments by the truth vector of upstream feature requests. This groups hundreds of local combinations even when Cargo has to build the dependency more than once.
3. In one compiler invocation per batch, the [wrapper](../src/compiler.rs) selects one Rust item per live query. Its generated identifier is `__bl_qN`. Calls to the same function under many guards share an actual rustc owner. Cargo still compiles the selected dependency. Branchline never imports a raw compiler arena pointer or DefId from another process.
4. A successful batch supplies positive evidence for each demanded item, with a guard for precisely the consuming region. A failed batch is split using primary diagnostic spans, then checked recursively. Failure of a single body needs a diagnostic inside that body. Unreported siblings in a failed batch get no credit.
5. Project each item back to the assignments that demand it. If an active isolated item fails, the consumer fails. Otherwise every active item must have passed. A consumer with no active items still needs evidence for the dependency and empty carrier.
6. A new break requires baseline success and candidate failure. Reserve a smallest-cardinality satisfying assignment for each failure region. Recheck both sides using ordinary Cargo. Missing or different replay evidence moves the affected region to unresolved.

The resulting certificate records a topologically ordered decision table, individual demand facts, the underlying build invocations and the comparison partition. Nodes 0 and 1 are false and true. Node `i + 2` is `decision_nodes[i]`. A profile can contain additional rustc work for constants, nested closures and internal queries. One selected item does not mean one total rustc query.

## Why projection works, and where it stops

Assume immutable inputs, deterministic compiler and build-time code, equivalent dependency resolution and flags inside a context, adequate resources and isolation of each item. Generated items are ordinary functions with no visible interaction. Their local type and borrow obligations depend on the body and the compiler environment, not which independent siblings were selected. The conjunction of these obligations equals success of that carrier. Substitution of identical demand keys therefore preserves acceptance under those assumptions. The [decision algebra](../src/guard.rs) uses exact node identities, unions, intersections and complements. Every split stays inside support.

This is a conditional argument, not a mechanized proof of all Rust semantics. The [isolation visitor](../src/model.rs) sends assignments involving macros, attributes, item definitions, reserved cross-item names or certain unparsed constructs to ordinary Cargo. Whole libraries also take this path. No absence of diagnostics, disabled feature combination, infrastructure failure, budget exhaustion, compiler crash or missing target is treated as an unconditional pass. Compiler versions and paths can affect diagnostics. Build scripts, procedural macros, environment state and external files can defeat deterministic assumptions. Audit unfamiliar families before relying on projection.

For baseline pass set P and fail set F, and candidate pass Q and fail G, the four concrete outcomes are intersections of P or F with Q or G. Everything else is unresolved. The new-break intersection P ∩ G is further restricted to regions with paired replay evidence. Failures on both sides are reported separately. Overlapping witnesses are counted once by union. The cardinality of a reduced diagram accounts for every skipped variable. Minimum assignments break ties by numeric bitmask in manifest order.

## Rechecking a subset

For a known Cargo metadata-only invocation, the wrapper retains the argument vector in private scratch storage. If a batch fails, the next subset can go straight to rustc with the same dependency metadata and a fresh output directory. The lookup requires matching revision, target and upstream feature request, and the child may only ask for items present in that parent. No incremental directory or profiling flags are inherited. The evidence points to that parent. A single successful compiler exit still needs a metadata artifact. A compiler crash or missing result supplies no positive evidence.

The same shortcut is available for statement deletion trials. Final witnesses always run through ordinary Cargo. Use `--cargo-only` to disable this refinement, or use `--direct` to disable projection altogether.

## Revision reuse

The normal path shares the baseline and interns equal demands per upstream context. Distinct physical revisions get separate Cargo checks. The experimental `--incremental` path creates a private compiler cache per target, upstream request vector and ordered item list. It gives an isolated generated carrier a stable working directory and logical identity across revisions. Only a check-only leaf with no extern inputs can also receive a stable logical crate identity. No such artifact is used by ordinary witness replays.

rustc still owns red-green invalidation. Branchline does not declare an internal query green or force a cached answer. It can observe query-provider and incremental-load events with nightly self-profiling. Different compilers can invalidate more or fewer queries. Treat the lane as experimental and combine it with `--audit`. The [optional pinned driver](../compiler/README.md) queries both type checking and borrow checking during the compiler’s after-analysis callback and records one receipt per client demand. Rustc validates reuse. The guard constrains projection of the answer. An audit collects all predictions before it invalidates any. A failed or unavailable audit of a known projection moves the affected compiler context to unresolved for every consumer sharing that target and revision. Direct observations keep their own status. Use separate processes for different toolchains.

## Locating a cause

`--attribute` ranks matching change sites, copies the candidate and tests a single syntax change. A cause is verified only when the unchanged copy fails with the same diagnostic, the intervened copy passes, and restoration fails again. This demonstrates necessity for that reproduction under the controlled experiment. It does not establish a unique historical cause. Reductions test deletion of statements under a matching diagnostic and passing baseline. A fixed point is one-statement-deletion minimal, which can be larger than a globally smallest program.

## Research connections

- [rustc queries](https://rustc-dev-guide.rust-lang.org/query.html) and [incremental compilation](https://rustc-dev-guide.rust-lang.org/queries/incremental-compilation-in-detail.html) motivate the separation of demand identity from dependency validation. The [driver and interface](https://rustc-dev-guide.rust-lang.org/rustc-driver/intro.html) describe the in-process interfaces a future upstream implementation could use.
- [TypeChef](https://www.cs.cmu.edu/~ckaestne/pdf/oopsla12.pdf) attaches conditions to program fragments. [Variational execution](https://arxiv.org/abs/1809.04193) executes shared regions once. Branchline uses those ideas at the Rust item boundary and delegates language semantics to rustc.
- [Shadow symbolic execution](https://srg.doc.ic.ac.uk/publications/shadow-icse-16.html) motivates searching for divergent old/new behavior. Here the symbolic variables describe build configurations, with no symbolic execution of runtime values.
- [Cargo feature unification](https://doc.rust-lang.org/cargo/reference/features.html), [Cargo's external-tool protocol](https://doc.rust-lang.org/cargo/reference/external-tools.html) and [the Rust conditional-compilation rules](https://doc.rust-lang.org/reference/conditional-compilation.html) constrain what a wrapper can infer.
- [cargo-hack](https://github.com/taiki-e/cargo-hack) checks feature sets. [cargo-semver-checks](https://github.com/obi1kenobi/cargo-semver-checks) checks public interfaces. A downstream type inference failure can occur following an API addition that does not require a major version under [Cargo's conventions](https://doc.rust-lang.org/cargo/reference/semver.html).

## Upstream path

A compiler-native design would attach a guard to every read edge, including negative name lookups, trait selection, macro expansion, target and environment inputs. A new revision would validate the ordered read trace, split on the first changed observation and join only semantically equal outcomes. Diagnostics would retain world-specific spans. Untracked dependencies and side effects would force singleton execution. The shipped driver tracks reads at the function boundary. Guarding the compiler’s internal dependency graph remains an upstream research problem. The current CLI already compares up to 63 proposed checkouts against one baseline regardless of who or what authored them.
