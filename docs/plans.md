# Write a Branchline plan

## Share results across proposed source trees

For independent revisions of a standalone library with the same manifest, use `branchline check plan.json --driver path/to/branchline-driver --share-revisions --audit`. This mode accepts generated probes. It needs the [pinned extension](../compiler/README.md) and excludes incremental lanes. If the driver cannot certify a reusable region, Branchline retries on the actual library path. The report records incoming observations, validity lists and the first input that differed. [Read the exact conditions](../compiler/CONDITIONAL.md).

To examine combinations of changes within a revision pair, use [`branchline isolate`](isolate.md). It accepts an ordinary Rust caller or a generated witness from this report.

## Start from Cargo manifests

`branchline init` reads the baseline, candidates and downstream manifests using `cargo metadata --no-deps --frozen`. It writes `inventory.json` with each package’s declared normal edges and reasons for exclusions, then `plan.json` for review. The command needs no downloaded dependencies and does not run build scripts. Use a fresh output directory.

```sh
branchline init --baseline examples/dial/original --candidate examples/dial/candidate \
  --downstream examples/dial/display --powerset --out work/inputs
branchline check work/inputs/plan.json --attribute --repair --out work/results
```

The first command discovers the `panel` feature. The second returns 1 and emits a [tested downstream patch](#test-a-downstream-repair). Substitute your own package directories or Cargo.toml files. Repeat `--candidate`, `--downstream` and `--target` as needed. Choose `--package NAME` for a multi-library upstream workspace. A downstream workspace root scans its members. A member manifest selects that member.

By default each consumer requests its defaults and no extra flags. `--defaults off` disables defaults. `--defaults both` creates two policies for crates with a default feature. Use `--features serde,derive` to vary particular flags, or `--powerset` to vary every declared non-default flag. An unavailable flag is forced off for that client. Requests can still activate equivalent feature sets through Cargo implications. Use `--share-features` to reuse proven equivalents.

Review the support policy before relying on the result. A declared powerset may contain combinations maintainers do not support. Optional dependencies or target constraints can make an edge inactive. Path and Git edges generally cannot be patched through crates.io. The later build step checks the actual edge. A missing selection stays unresolved. No matching library produces an inventory and exits 3.

## Write JSON directly

Paths are relative to the JSON file. The first revision is the baseline. Every later revision is compared with that same baseline. Put each package's Cargo.toml in the directory named by `path`.

```json
{
  "schema": 1,
  "package": "pulse-demo",
  "revisions": [
    {"id": "old", "path": "before"},
    {"id": "proposal", "path": "after"}
  ],
  "features": ["small", "collect"],
  "default_features": false,
  "forward": {"compact": "small"},
  "probes": [{
    "id": "slot",
    "when": "collect",
    "body": "let _: u16 = api::Channel::open(5).slot();"
  }]
}
```

Put this file next to [the example](../examples/pulse/plan.json). `branchline plan FILE` validates it and shows symbolic demand without compiling. `branchline check FILE --out RESULT` analyzes it. Choose a new or empty output directory. Checks default to offline. Pre-fetch dependencies or explicitly use `--online` with trusted packages.

## Fields

| Field | Semantics |
|---|---|
| `features` | Up to 48 independent local feature names. The empty list describes one assignment. `default`, `true` and `false` are reserved. |
| `support` | Boolean formula over local flags, with `!`, `&&`, `||`, parentheses, `true` and `false`. Default is `true`. |
| `targets` | Host by default, or explicit installed Rust target triples. Use separate runs for different toolchains. |
| `default_features` | Whether generated clients request the dependency's default features. Defaults to true. |
| `forward` | Map each additional upstream feature name to a local enabling condition. Cargo computes its transitive closure. |
| `probes` | Each `body` is a Rust function body. The upstream crate is available as `api`. `when` defaults to true. Identical bodies are interned. |
| `consumers` | Each has an `id`, an optional additional `support` formula, and a list of probe IDs. If omitted, one consumer named `consumer` uses all probes. |
| `source` | Instead of probe IDs, a consumer can give a path to a Rust library root that uses `api`. By default each assignment runs directly. With `--share-features` the CLI can group equivalent local `cfg` decisions. |
| `project` | Instead of probes or source, give a downstream package name and directory. See below. |

Names start with an ASCII letter or digit and may contain ASCII letters, digits, `-`, `_`, `+` and `.`. Use Cargo-valid feature and package names. Limits are 64 revisions, 16 targets, 256 consumers and 4,096 probes per family. The combined supported build count must fit in an unsigned 64-bit integer. Split very large policies by consumer or target. Avoid giant guard expressions. Decision diagrams have exponential worst cases.

## Whole libraries

See [the serde_json control](../evaluation/plans/unchanged.json). A project consumer can look like this.

```json
{"id":"parser","project":{"package":"serde_json","path":"../serde_json","default_features":true}}
```

Branchline builds a disposable Cargo package that depends on this library, forwards the selected local flags to it and patches the selected crates.io dependency to each proposed checkout. The library must directly depend on that package through a normal dependency. Explicit `forward` is unavailable in project mode. Cargo must resolve the patch, and the library's constraints still apply. Branchline checks the target-filtered graph, requires the normal edge in the locked Cargo tree, and checks that the API library actually compiled. The harness can adjust its own lockfile to select a compatible version. Original manifests and lockfiles are left in place.

This assesses the package as a library dependency in a fresh resolution. It omits the application's root lockfile, dev dependencies, binaries and tests. A library using only a path or Git dependency can ignore a crates.io patch. That yields an unresolved result. Always inspect `dependency_edge` in `report.json` before interpreting a migration experiment.

### Equivalent requests in complete libraries

`--share-features` is an opt-in optimization for `project` consumers. It uses Cargo's local feature declarations to prove when two requests enable the same set of features. For example, if `std` is already included by default, adding it explicitly has no further effect. A representative build is checked with ordinary Cargo and its result can cover the entire group. With `--audit` the remaining members are checked separately. The [serde_json experiment](../evaluation/findings/feature-union/report.json) issued eight representative checks and verified all eight other assignments independently. See [the plan](../evaluation/plans/feature-union.json) and [the equivalence rule](design.md#equivalent-project-features).

To inspect the compiler's own function results, add `--trace-projects --driver target/branchline-driver --family-cache --locality` with the pinned nightly. Add `--profile-queries` for independent event evidence. The [driver guide](../compiler/README.md#follow-a-function-across-whole-library-builds) explains collection and `branchline owners REPORT --html functions.html`.

### Single Rust source files

If a consumer already lives in a Rust file, describe it with `"source": "client.rs"`. Use `api` to refer to the release under test. Compare the [module](../examples/pulse/client.rs) with its [plan](../examples/pulse/source.json).

```sh
code=0
branchline check examples/pulse/source.json --share-features --audit --out work/module || code=$?
test "$code" = 1
python3 evaluation/verify.py work/module --replay
branchline frontier work/module
```

Here 24 representative Cargo checks cover 72 builds. The audit separately checks the other 48. Three supported configurations regress. The original file stays intact, so method bodies and other declarations can interact normally. With `--share-features` an unsupported observer such as a macro, external module or `cfg_attr` forces direct checks. The report records a `source_partition.barrier` for that case. Keep the original file for witness replays.

## Discovery and debugging

Add `--inference` to `branchline discover SEED.json --out WORK` to search for type arguments formerly implied by a comparison, conversion, borrow, collection or indexing operation. A new trait implementation can make that type ambiguous. The generated probes are hypotheses until the paired Cargo check confirms them. This can be combined with `--shadow`. [See the two samples](../evaluation/inference/FINDINGS.md).

Use a seed with two revisions, one target and no probes, for example [bytes](../evaluation/seeds/bytes.json). Run from the repository root with Python 3.12+ for the corpus scripts and a nightly compiler for rustdoc JSON.

```sh
python3 evaluation/fetch.py bytes
RUSTUP_TOOLCHAIN=nightly-2026-09-01 branchline discover evaluation/seeds/bytes.json --out .branchline/proposed
branchline check .branchline/proposed/plan.json --attribute --out .branchline/checked
```

Discovery visits up to 32 upstream feature vectors and retains at most 256 hypotheses. It looks at public paths, methods, primitive function signatures, enum variants and selected trait impl interactions. `--shadow` also synthesizes local extension-trait conflicts. No proposals or an incomplete search yields exit 3. Read `discovery.json` before using a generated plan. A proposal only becomes a finding if its baseline compiles and its failure is reproduced.

`branchline explain RESULT CANDIDATE CONSUMER TARGET [FEATURE ...]` evaluates a saved report locally. Omitted features are off. `--direct` bypasses symbolic projection for a fresh check. `--audit` checks projected results separately. `--incremental` enables experimental reuse between successive revision batches. `--profile-queries` requests nightly self-profiles. The [pinned nightly driver](../compiler/README.md) accepts `--driver PATH` and verifies individual compiler reads. See `branchline --help` for ceilings on checks, direct builds, contexts, witnesses, reduction attempts and process duration.

When a rule can suggest an explicit type, `--inference` writes a second plan, `controls.json`. The local feature in `discovery.json` under `control_feature` switches between the original expression and the suggested alternative. A fresh flag named `explicit_types` is used when available. If all 48 slots are occupied, discovery keeps only the original plan. Check both variants on both releases. Passing the alternative says nothing about runtime equivalence.

### Follow an ordered history

Use `branchline history REPORT` after `check` when the revisions form a series in the order given. It reports adjacent failures and repairs for each consumer and target. A transition is unresolved if either side lacks a verdict. The CLI never sorts revisions by version string or assumes a failure persists. For unrelated alternatives, use `frontier`.

```sh
branchline history evaluation/intervals/results/serde_bytes/check
branchline history evaluation/intervals/results/tinystr/check --json
```

The JSON includes a decision table for the computed guards. For an assignment known to pass the baseline, `first_definite` requires every earlier release to have passed and the current release to fail. `first_possible` includes any step that could be the first failure for at least one completion of the missing observations. These upper bounds can overlap. The [historical check](../evaluation/intervals/README.md) reconstructs them by enumerating both possible outcomes at each missing observation. A transition locates a release interval. Establishing a source cause requires a separate intervention.

### Trace compiler dependencies

With the pinned driver built from the same source checkout, pass `--driver target/branchline-driver --incremental --trace-queries` to `check`. Use `branchline trace REPORT` to list successful batches, `branchline trace REPORT RUN` to locate owner roots, and `branchline trace REPORT RUN NODE --json` for dependencies, callers and exact consumer guards. The numbers are local to this report and batch. Capture costs extra time and memory. [Try a saved graph](../evaluation/results/dependencies/README.md).

The trace can also be saved as a self-contained HTML file. Supply an optional run and node to choose what opens first. The file includes all successful batches, their reachable nodes, the original probes and the consumer conditions. Use a new output path. Inspect these contents before sharing a private analysis.

```sh
branchline trace evaluation/results/dependencies 2 296 --html queries.html
```

After capturing with the pinned driver, `branchline values REPORT 0 --json` lists the type-check and borrow-check result classes of item zero. Omit the item to see all active queries. The [offline viewer and CLI](../evaluation/results/query-values/README.md) also report where no answer was observed.

### Compare feature requests in one compiler cache

For generated probe bodies, `--family-cache` implies `--incremental`. It lets rustc revalidate surviving items across different dependency requests and changes to the selected items. Only the target separates private cache directories. Whole downstream projects use separate caches only when `--trace-projects` is active. Witness replays and audit builds stay outside both kinds of cache.

```sh
status=0
branchline check examples/pulse/plan.json --family-cache --audit --out work/shared || status=$?
test "$status" = 1
python3 evaluation/verify.py work/shared --replay
```

This opt-in path works on stable Rust. Add `--driver target/branchline-driver --trace-queries --profile-queries` using the matching nightly toolchain to see the compiler evidence. The [comparison](../evaluation/results/cache/README.md) shows an improvement for some workloads and no change on another. Results can depend on the order of revisions.

### Observe inference in passing builds

With the [pinned driver](../compiler/README.md), run `branchline check examples/pulse/observed.json --driver target/branchline-driver --observe-types --audit --out work/observed`. The terminal, HTML and JSON reports separate changes in inferred method result categories from build failures. When an extra client requiring the old result fails, its project is saved under `witnesses/observed-*`. These extra checks use the remaining check and witness budgets after the original pairs. See [examples and limitations](../evaluation/results/observations/README.md).

### Test a downstream repair

Run this example from the repository root with a locally built CLI. The screen uses a downstream extension trait. A new method with the same name makes the original receiver ambiguous only with `panel` enabled.

```sh
code=0
branchline check examples/dial/plan.json --out work/dial --attribute --repair || code=$?
test "$code" = 1
python3 evaluation/verify.py work/dial --replay-edits
git apply --check --directory=examples/dial/display work/dial/witnesses/0000/repair.patch
```

`--repair` writes a proposed unified diff inside a confirmed witness directory. It handles two-trait `E0034` conflicts on a single-line call such as `sensor.level()`. The old trait must be visible in the failing file. Branchline checks the syntax, rebuilds a copied project with the same lockfiles and resolved features, and requires these five outcomes.

| Test | Baseline | Candidate |
|---|---|---|
| Unchanged copy | Pass | Original error |
| Explicit trait call | Pass | Pass |
| Restored copy | — | Original error |

Nothing is applied to the input tree. A missing patch is inconclusive. The original regression still determines the release gate. Check intent, behavior and other supported combinations before adopting a patch. The independent Python replayer needs Git and Cargo. Review the diff for private code before sharing. [The Arrow study](../evaluation/arrow/README.md) shows the same operation on a published package.

For whole downstream libraries, `--repair` also tests whether an explicit dependency feature request restores the build. A request can require several flags. Each recommendation has passing checks on both releases and a failing withdrawal. [Read the controls and limits](feature-repairs.md) or [try the queue example](../examples/feature-loss/README.md).

### Compare multiple revisions

Use [`branchline frontier RESULT`](frontier.md) to compare exact regression sets across candidates. Add `--json` for structured results. This reads a completed report and returns a summary. Use the `check` exit code as the release gate.

A fresh output directory is reserved for each run. Completed reports are never overwritten. An interrupted run can leave a reservation in its directory. Choose a fresh location and keep the old directory for diagnosis.

### Recheck a distinguishing suite

Use `branchline suite REPORT --plans DIR` to export a distinguishing suite. It chooses one consumer, target and exact assignment for each selected check. A pair is distinguished only when the very same input is known to pass one revision and fail the other. The [selection algorithm and limits](frontier.md#choose-a-small-set-of-checks) explain when a minimum is proved. [The study](../evaluation/results/separation/README.md) enumerated every smaller set for a controlled family.

## CI

| Exit | Meaning |
|---|---|
| 0 | All comparisons resolved without a newly broken consumer |
| 1 | At least one Cargo-confirmed regression, possibly alongside unresolved cases |
| 2 | Invalid input or tool failure |
| 3 | Incomplete analysis or audit, with no confirmed regression |
| 4 | Direct and projected results disagreed |

Treat every nonzero exit as requiring review. Retain the entire output directory with the checkouts used to produce it. The action builds the CLI from its own source and runs the plan offline. Pin an audited commit SHA when using it across repositories.

```yaml
permissions:
  contents: read
steps:
  - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
    with:
      persist-credentials: false
  - uses: nazeeh111/Branchline@82380c87b5600c4d7cd9af98f5c0382e51917584 # Branchline 0.5 compiler and action
    with:
      plan: compatibility/plan.json
      output: branchline-results
      audit: 'true'
      share-features: 'true'
      repair: 'true'
      suite: 'true'
```

The pinned action includes `family-cache`, `repair` and `suite`. All three default to false. With `suite: 'true'` and an original check status of 0 or 1, the action writes `selection/suite.json` and one plan per chosen case under the output directory. The original check exit code remains available as `exit-code`. A selected set never overrides a release regression or turns an unresolved report into a pass.

Use the example inside a job on a runner with Rust and the project's dependencies already available. Keep write credentials and secrets away from untrusted builds.
