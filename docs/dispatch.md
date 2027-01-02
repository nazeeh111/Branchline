# Catch an upgrade that still compiles

An extension trait in a client provides `a.cmp_precedence(&b)`. A later version of the library adds a method with the same spelling, inputs and result type. Cargo accepts both builds. Which comparison is actually running?

`branchline dispatch` observes the selection inside the downstream library. It reports the source location, the condition under which a change was seen, and the old and new receiver adjustments, generic arguments, item and output. A separate executable experiment can establish whether the change matters to a particular caller.

## Try four possible releases

Use a trusted checkout. Build the driver against the pinned compiler, or use the matching native release archive. From source, run the following in Bash.

```sh
rustup toolchain install nightly-2026-03-05 --profile minimal --component rustc-dev,llvm-tools-preview
export RUSTUP_TOOLCHAIN=nightly-2026-03-05
cargo build --locked --bin branchline
bash compiler/build.sh
export PATH="$PWD/target/debug:$PATH"
export DRIVER="$PWD/target/branchline-driver"
```

From an extracted native archive, install the same nightly with the minimal profile, export `RUSTUP_TOOLCHAIN=nightly-2026-03-05`, put `bin` on your path and set `DRIVER="$PWD/bin/branchline-driver"`. The installed launcher supplies the compiler libraries.

```sh
branchline dispatch examples/selection/up-{0,1,2,3} \
  --downstream examples/selection/display --vary hot,cold \
  --support '!(hot && cold)' --driver "$DRIVER" --migrate --out work/selection
```

**Expect exit 1.** The [display](../examples/selection/display/src/lib.rs) calls two trait methods on one line. One proposal adds an inherent `hot` method, one adds `cold` and one adds both. The policy excludes requesting both features together. Read `work/selection/index.html`.

- All twelve original release and setting combinations compile. The baseline is checked once per client request and shared across the three comparisons.
- Requesting just `hot` and just `cold` separates all six pairs of revisions, including candidate against candidate. No single allowed request can do that. Expand **Compare any two revisions** to see a specific witness.
- `qualify-000.patch` names both original trait methods explicitly. Every setting of all four releases is checked again after applying the patch, then after reversing it. No input checkout is edited.

Verify from a fresh directory with the saved report. Python 3.11 or later and Git are required. The verifier works without the Branchline CLI.

```sh
python3 -B evaluation/isolate/dispatch_verify.py work/selection --driver "$DRIVER"
```

With no replay option the verifier reconstructs the grid, trace tables, differences, guards, pair witnesses, minimum bound and exported patch evidence. `--replay` also uses ordinary offline Cargo for accepted observations. `--driver PATH` adds a separate Cargo wrapper that runs the compiler extension directly and compares the raw method receipts byte for byte. A report is evidence from a trusted producer. It carries no cryptographic assertion about its origin. Failed trials without an exported patch and unresolved builds are outside the replay claim.

## Check your own code

```sh
branchline dispatch /path/to/library --from origin/main \
  --downstream /path/to/client --vary std,metrics \
  --driver "$DRIVER" --migrate --out work/methods
```

Alternatively pass a baseline directory, a candidate, then any further candidate directories in order. Repeat `--downstream` for multiple client libraries. Use trusted standalone package roots with normal registry dependencies. Make dependencies available in the local Cargo cache first. The same [snapshot restrictions as preflight](preflight.md) apply. Cargo may execute procedural macros. Root build scripts require `--allow-build-script`. Keep report directories private because they contain copies of the input code.

| Option | Meaning |
| --- | --- |
| `--features list` | Always request these comma-separated client features |
| `--vary list` | Enumerate up to eight optional client features declared by each project |
| `--support expr` | Limit requests using `!` for negation, `&&` for conjunction and `\|\|` for disjunction |
| `--no-default-features` | Disable defaults on the client declaration |
| `--target triple` | Use one platform, the host by default |
| `--max-checks n` | Budget for Cargo checks, including controls and patch trials. Defaults to 512 with a maximum of 4096 |
| `--migrate` | Attempt one checked trait qualification patch per affected client |
| `--driver path` | Supply the pinned compiler extension, otherwise look next to the CLI |

There are at most 16 revisions including the baseline, 64 client roots, and 256 client requests. An original build needs two checks. A patch adds four checks per build of the affected client. Metadata and dependency selection are extra work. The report distinguishes requested features from Cargo's resolved features. Conditions apply only inside the recorded request domain.

| Exit | Meaning for dispatch |
| --- | --- |
| 0 | At least one paired observation. No recorded change, incomplete build or unpaired site |
| 1 | At least one recorded difference. Review separately listed gaps even on this exit |
| 2 | Input, evidence format or system error |
| 3 | No recorded difference and incomplete evidence, unpaired sites or no comparable calls |

A result of 1 warrants review. It does not establish a defect, a semantic versioning violation or a change in runtime output. A patch never clears the original difference. In CI, retain the report even when the command returns 1 or 3. The [workflow](../.github/workflows/dispatch.yml) demonstrates replay and verification on known inputs.

## Reproduce the experiments

From source with the pinned environment above, run the full study in a new output directory. The study verifies downloaded tag archives against [the pinned manifest](../evaluation/corpus.lock.json). Use `--cache DIR` to reuse the .tgz files, `--local-only` for the offline stress tests or `--history-only` for the release pairs.

```sh
python3 -Bu evaluation/isolate/dispatch_test.py target/debug/branchline "$DRIVER" \
  work/experiment --replay --cache work/archives
```

These are real releases with purpose-built downstream clients. They measure what can go wrong, with no assertion that a published downstream crate had this defect.

| Library releases | Observation | What the experiment establishes |
| --- | --- | --- |
| arrayvec 0.7.4 → 0.7.5 → 0.7.6 | `ArrayString::as_ptr` moves from a method reached through `str` to the library's own method | The later two revisions agree at the observed site. No behavioral difference is asserted |
| once_cell 1.20.2 → 1.21.0 | `x.clone()` on a reference to `OnceBox<u32>` changes its concrete `Clone` implementation | The inferred result changes from a reference to an owned box. Both unannotated clients compile |
| semver 1.0.16 → 1.0.26 | The local `Priority` trait loses to the [new inherent method](https://github.com/dtolnay/semver/blob/1.0.26/src/lib.rs#L475) | Both return `Ordering`. The method ignores build metadata. Six of 25 ordered input pairs change only under `metadata` |

[See the output before, after, patched and reversed](../evaluation/isolate/ordering.md). The [priority client](../evaluation/isolate/priority/src/lib.rs) deliberately treats build metadata as part of its ordering. The library's precedence semantics are intentional. The [test executable](../evaluation/isolate/compare.rs) uses five valid version strings in every ordered combination. With `metadata`, comparing `1.0.0+a` to `1.0.0+b` changes from `Less` to `Equal`. The generated edit replaces `a.cmp_precedence(&b)` with `Priority::cmp_precedence(&a, &b)`. The four builds, their patched versions and their reversals produce twelve independent Cargo projects. Each executable runs twice. The test requires the original differences to return after reversal.

**Try a different input generator.** Supply a trusted Rust `main` that calls your downstream library under the name `client` and prints deterministic results. This is a separate opt-in execution step. The ordinary Cargo projects remain runnable without any driver.

```sh
python3 -B evaluation/isolate/dispatch_runtime.py work/experiment/semver \
  --main evaluation/isolate/compare.rs --out work/run
cd work/run/case-003/harness
cargo run --offline --locked --no-default-features --features metadata
```

The runner targets host builds. Select a client with `--package 0`, using its zero-based input position. It binds source copies, Cargo locks, library artifacts and resolved features, stores the actual stdout and command in each case, and compares against the matching baseline request. Equal stdout on these inputs is a bounded observation. Time, I/O, other inputs and other effects remain untested.

### Is the newly added method responsible?

A second intervention leaves the downstream code untouched. The [source control](../evaluation/isolate/dispatch_control.py) takes the unique public method declaration named by the observation, renames just its identifier in a copy of semver 1.0.26 and reverses that edit in a fourth tree. It checks the original candidate, changed candidate and restoration against the baseline, with the same locked packages on all three candidate runs.

```sh
python3 -Bu evaluation/isolate/dispatch_control.py work/experiment \
  target/debug/branchline "$DRIVER" work/rename --replay
```

The rename restored the full baseline selection tables in both feature settings. All 25 comparisons agreed again. Undoing the rename restored the original candidate bytes, method selections and six output differences. This separates the effect of one method name from all other release changes for this client. The control is specific to the pinned example and assumes a unique declaration.

## Why this requires a compiler observation

The [Rust Reference](https://doc.rust-lang.org/reference/expressions/method-call-expr.html) describes the ordered search across receiver types. A library can add an inherent method that wins before a previously applicable extension trait. [rustc's lookup guide](https://rustc-dev-guide.rust-lang.org/hir-typeck/method-lookup.html) separates probing from confirmation. Branchline reads the confirmed result. An implementation of `Local<u8>` and one of `Local<u16>` may share a trait method declaration and still execute different code. The [driver](../compiler/dispatch.rs) records substitutions and tries to resolve a [concrete item](https://github.com/rust-lang/rust/blob/b90dc1e597db0bbc0cab0eccb39747b1a9d7e607/compiler/rustc_middle/src/ty/instance.rs#L476-L525).

[Cargo SemVer guidance](https://doc.rust-lang.org/cargo/reference/semver.html), [cargo-semver-checks](https://github.com/obi1kenobi/cargo-semver-checks) and [Crater](https://github.com/rust-lang/crater) inform complementary questions about interface compatibility and build or test outcomes. Here the unit of comparison is a downstream source location. Even a passing test suite can leave a changed selection unexercised.

[TypeChef](https://ckaestne.github.io/TypeChef/) and [variational execution](https://www.cs.cmu.edu/~ckaestne/pdf/diss19Meinicke.pdf) motivate retaining a condition for each alternative and merging identical observations. Branchline combines observed request sets with binary decision diagrams. [Symbolic execution](https://www.usenix.org/legacy/events/osdi08/tech/full_papers/cadar/cadar.pdf) motivates the distinction between an input condition and a concrete witness. The executable experiment enumerates explicit inputs. It does not solve Rust execution paths.

The [existing guarded queries](../compiler/README.md) can share generated callers and compiler work. The dispatch study spends two fresh builds per observed cell. It never grants an unmeasured build a pass. Candidate pairing reuses the resulting tables without recompiling. Sharing more across revisions would require [rustc dependency tracking](https://rustc-dev-guide.rust-lang.org/queries/incremental-compilation-in-detail.html) for the lookup environment, successful and rejected impl candidates, imports, receiver adjustments, type parameters, target and macro inputs. A change can introduce a previously absent method. Tracking only yesterday's chosen method would be unsound. No dispatch throughput advantage is claimed.

## Evidence boundary

1. Require both ordinary Cargo and the traced build to succeed, agree on dependency selection, features and lock, and show the proposed dependency as the actual extern of the client. Compare Cargo artifacts, build script outputs and generated files, and tracked environment dependencies of both libraries. Treat mismatches as gaps. Trusted, deterministic build code remains an assumption. Untracked environment reads in procedural macros and external state can evade these checks.
2. Match source-relative filename, line, character column, spelling and syntax form in unchanged client snapshots. Record dot calls, qualified associated functions and references to associated functions, including anonymous constant bodies. Generic or virtual calls with no concrete instance, ambiguous sites, observed expansions and receipt truncation can block a clean outcome. Counts cover the driver's visited type-check tables. They are not counts of all conceivable Rust operations.
3. A changed printed destination, substitution, concrete item, receiver or result is evidence about those compiler observations. Rendering can hide differences between versions of identically named types or introduce cosmetic differences. Calls through arbitrary function pointers, operator desugaring, dynamic targets, changed function bodies, unvisited expansions and runtime effects remain outside the guarantee.
4. A migration covers simple identifiers or two-segment paths. Check the exact Git patch on copies of every request for the client, including unaffected builds. Require the original trait declaration and implementation locations, concrete item, arguments, adjusted receiver and result at each active edited site. Require every other recorded site to agree with its unpatched build after translating columns. Reverse the patch, restore original bytes and compare every table again. Missing proof withholds the patch.
5. A test setting distinguishes a pair if both builds have complete tables and at least one matched site differs. The solver covers all such pairs. A single multi-valued observation can identify many revisions, so the binary pass/fail information bound is inapplicable here. Exhaustive search or matching bounds establish cardinality minimality. If the search stops early, the report gives a covering set and a lower bound. A pair with no observed difference may still behave differently.
