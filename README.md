# Branchline

**Which downstream builds will this Rust release break?** Give Branchline a baseline, candidate checkouts and a support policy. It returns the exact feature conditions for observed or inferred build failures, a separate list of unresolved cases, and small projects you can check with ordinary Cargo.

[Latest release](https://github.com/nazeeh111/Branchline/releases/latest) · [Source investigations](https://github.com/nazeeh111/Branchline/releases/download/v0.8.0/branchline-0.8.0-edits.zip) · [28 interactive investigations](https://github.com/nazeeh111/Branchline/releases/download/v0.8.0/branchline-0.8.0-diagnoses.zip) · [Offline demo](https://github.com/nazeeh111/Branchline/releases/download/v0.8.0/branchline-0.8.0-demo.zip) · [46 Cargo projects](https://github.com/nazeeh111/Branchline/releases/download/v0.8.0/branchline-0.8.0-cases.zip) · [Try the example](#try-the-example) · [Write a plan](docs/plans.md) · [Compare patches](docs/frontier.md) · [Results](evaluation/README.md) · [Verify downloads](releases/v0.8.0/README.md#verify-the-downloads)

Branchline is an experimental Rust compiler extension and local CLI. Stable Rust supports the default Cargo wrapper. A [pinned nightly driver](compiler/README.md) reads type-check and borrow-check results inside rustc. Preflight can propose callers from Rust source on stable. Expanded API discovery and query profiling use nightly. Build only trusted projects because Cargo can execute build scripts and procedural macros.

## Catch a regression even when every build passes

[Compare method selection](docs/dispatch.md) with `cargo branchline dispatch`. In a test client built against **semver 1.0.16 and 1.0.26**, the same call compiled and returned `Ordering` on both versions. With the client's `metadata` feature enabled it switched from a local trait to a new inherent method. **Six of 25 comparisons changed.** A generated client patch restored all 25 results. Reversing it brought the six differences back.

Branchline can compare several proposed releases at once, find the smallest set of client builds that distinguishes their observed selections, and refuse a migration that still chooses the wrong trait implementation. Open [the offline experiment](evaluation/isolate/ordering.html) in a browser after cloning, [see the 25 results on GitHub](evaluation/isolate/ordering.md) or [rerun the study](docs/dispatch.md#reproduce-the-experiments).

[![Six version pairs changed their ordering after an upgrade. Explore the recorded method selections and compare two interventions.](evaluation/isolate/ordering.png)](evaluation/isolate/ordering.html)

## Check a release in one command

From a trusted library checkout, run `cargo branchline preflight --from origin/main`. Branchline looks for calls that used to compile, tests them against your working tree, and checks whether one rollback restores the failures while keeping working callers intact. It prints the path to a local HTML report.

To protect a real package, add `--downstream`. From this repository, run the following example with the [source build](#try-the-example).

```sh
cargo branchline preflight examples/dial/original examples/dial/candidate \
  --downstream examples/dial/display --vary panel --migrate --out work/meter
```

**Only the panel build breaks.** An added trait method makes a call ambiguous. The report shows the conflicting traits, a reduced caller and a tested two-edit rollback. One smaller rollback leaves the library unable to compile, so minimality stays unresolved. Exit 1 keeps the proposed release blocked.

- **Keep the new release.** [Test a client migration](docs/preflight.md#keep-the-release-and-update-a-client). The example also produces a one-line change in the display that works on both releases. A separate [serializer migration](evaluation/isolate/README.md#can-the-client-keep-the-new-library) repaired eight call sites with one local adapter. Both examples have executable Cargo checks.
- Repeat `--downstream` to test several Cargo libraries or omit it for automatic discovery. Use `--caller` for exact Rust statements.
- If no combination of the modeled edits works, an exhaustive search can identify incompatible builds and show what works when each is left out.
- [Read the preflight guide](docs/preflight.md) for guarantees, limits, independent replay and the [CI action](preflight/action.yml). Preflight and source isolation are available in this source tree. The v0.7 downloads predate both commands.

## Which edits can ship together?

A baseline and a proposed release can both pass while a cherry-pick breaks the client. The new [source investigation](docs/isolate.md) checks combinations of whole files, Rust declarations or changed lines. In a trusted library checkout, give it a downstream call.

```sh
cargo branchline isolate --from origin/main \
  --probe 'let _: u8 = api::read();' --vary fast,rescue --patch
```

Open the printed `index.html`. Compare two builds that differ by one edit, see which other changes are required, and inspect verified Git diffs. The command keeps your working tree intact. The default uses rustc dependency records or a matching compiler extension. An optional `--audit` asks Cargo to build every selection.

- [Find the decisive edit in a large release](docs/isolate.md#find-a-change-in-a-large-release). In five historical comparisons, three ordinary Cargo selections per pair isolated a change that flipped the build. Four complete candidates also yielded tested rollback diffs. The fifth passed at both endpoints.
- [Try the three-edit example](examples/dispatch/README.md). One pair of edits breaks the client. A third hides the failure. Two different rollbacks work across all four feature configurations.
- [Trace a historical witness back to seven changed lines](docs/isolate.md#trace-a-published-change-down-to-its-lines). An existing `arrayvec` client revealed an inference break. Branchline distinguishes the 16 selections that reproduce it from another 16 where the library itself cannot compile.
- [Explore nine reproducible comparisons](evaluation/isolate/README.md#inspect-the-frozen-studies) or [inspect the CPU study](evaluation/isolate/README.md#verified-selections-per-cpu-hour). On the controlled architecture edits, throughput relative to warmed incremental Cargo ranges from 7.13× to 19.13×. Supplying the active-file groups in advance was faster in all four comparisons.
- [Inspect the compiler evidence](compiler/CONDITIONAL.md). For a plan of independent proposals, `check --share-revisions --driver PATH` reuses successful generated queries when the compiler sees identical inputs. The report records which changes invalidated each observation.

## My build broke after `cargo update`

In the affected Git workspace, with both dependency sets cached and Cargo 1.97 or later, run one command.

```sh
cargo branchline diagnose --audit --patch
```

Branchline compares the lockfile in `HEAD` with your working lockfile using the same current code. It checks combinations of changed releases and prints **which upgrades fail together** and **which minimal rollbacks work**. Every result has a saved lockfile or a reason it remains unresolved. Open the printed `index.html` to change selections, inspect the compiler error and copy a check that leaves your lockfile in place.

With [`--patch`](docs/workspace-patches.md), Branchline can keep the updated releases and export a Git diff. It tests the application, applies the generated patch in a fresh copy and checks that reversing it restores the failure. It rechecks the edited manifests against the other tested release combinations. A new failure in any previously passing selection blocks that proposal. The original checkout stays unchanged.

For a pull request use `--from origin/main`. For two files use `branchline diagnose old.lock new.lock --client name@version` to test an unchanged published library. [Read the guide](docs/diagnose.md) for online mode, budgets, feature selection and the [workspace action](docs/diagnose.md#check-a-pull-request). For offline examples open `index.html` from the [diagnoses ZIP](https://github.com/nazeeh111/Branchline/releases/download/v0.8.0/branchline-0.8.0-diagnoses.zip).

### A fix in an actual downstream manifest

In [duo-auth](examples/duo-auth/README.md), upgrading `serde_with` exposed a missing request on the client's own Serde dependency. Branchline generated this [one-line change](examples/duo-auth/workspace.patch) and tested it against both selections. The updated lock stayed byte-identical.

```diff
-serde = "1.0"
+serde = { version = "1.0", features = ["derive"] }
```

The [nine workspace investigations](evaluation/diagnose/README.md#applying-the-patches) include four published client source trees and five application harnesses. Eight yielded verified full-update patches. The Pavex migration has no verified patch. The Cairo and ghapi fixes require a release unavailable in their older selections. Those cells remain unresolved.

## Two upgrades that only break a client together

Either dependency upgrade alone worked for `bombay` 0.0.4. Updating both removed the last request for Serde's derive macros. The compiler rejected `Playlist` at a serialization call. The input in each case is an empty Rust library with a single dependency on the published client. Only the lockfile changes.

| Rust 1.92.0 on x86-64 Linux | `url` 2.5.7 | `url` 2.5.8 |
|---|---|---|
| `serde_with` 3.6.0 | Pass | Pass |
| `serde_with` 3.6.1 | Pass | **Fail, E0277** |

Open `index.html` in the [cases ZIP](https://github.com/nazeeh111/Branchline/releases/download/v0.8.0/branchline-0.8.0-cases.zip), or use the CLI. The last command intentionally fails. Use an isolated environment with the listed Rust version and access to registry packages.

```sh
branchline reproduce --html view.html
branchline reproduce bombay-grid --out bombay-grid
cargo +1.92.0 check --locked --lib --manifest-path bombay-grid/after-after/Cargo.toml
```

Branchline identified both requesters of `serde/derive` in the original graph, one after each single update and none after both. A direct request for that feature made the updated client compile. Withdrawing the request restored the error. [Reproduce the four combinations](docs/diagnose.md).

Across [19 comparisons](evaluation/diagnose/README.md), Branchline found a feature request that restored compilation in 10 of 12 distinct broken clients. The Wayland client needed both `nix/fs` and `nix/poll`. Its server needed only `nix/fs`. A separate [57-client search](evaluation/diagnose/COHORT.md) exposed an apparently overlooked failure in [duo-auth 0.0.1](examples/duo-auth/README.md). Five other clients lost the feature and still compiled.

[Read the original eleven cases](evaluation/unification/FINDINGS.md), including the earlier date when Bombay still passed, or [test a feature repair locally](examples/feature-loss/README.md).

## A patch release that broke two published crates

[Branchline reproduced a historical regression](evaluation/FINDINGS.md#nine-builds-broken-by-a-patch-release) in `prost-types` using the original `protoc-gen-prost` and `prost-reflect` packages. All nine tested configurations passed on 0.11.6, failed on 0.11.7 and passed again on 0.11.8. Each failure reduced to `use prost_types::compiler;`. Restoring the visibility of that module fixed each reproduction.

Discovery also generated [two less obvious failures](evaluation/FINDINGS.md#two-source-compatibility-hazards-from-additive-changes) in bytes and once_cell. In each case, adding a trait implementation changed what an existing Rust program meant.

[On 59 additional release pairs](evaluation/holdout/FINDINGS.md), the public v0.2.0 binary generated 17 failing programs across seven libraries. Every failure involved cloning a reference. Forty-eight pairs generated no program and one failed during discovery. The [111-version follow-up](evaluation/timeline/RESULTS.md) found the first affected releases and confirmed that the original clients already triggered a compiler warning.

[Additional inference checks](evaluation/inference/FINDINGS.md) found ten generated clients whose old versions compiled without warnings. In tinystr, adding an implementation of `Borrow<str>` left an existing call ambiguous. Removing the implementation fixed the generated program. The separate API lint comparison passed. The [121-version follow-up](evaluation/intervals/README.md) localized the first break. Reproduce the [tinystr map lookup](examples/tinystr-lookup/README.md) and [serde_bytes feature bug](examples/serde-edge/README.md) with Cargo alone.

A [test on Apache Arrow](evaluation/arrow/README.md) reproduced a known Chrono method conflict and correctly left two excluded version pairs unresolved. The follow-up source experiment found the collision directly from Chrono’s API and verified the cause on the original Arrow library. It also [generated a one-line downstream repair](evaluation/arrow/README.md#downstream-patch) that compiled with both Chrono versions. [Try repair locally](docs/plans.md#test-a-downstream-repair) with the CLI.

## Comparing proposed patches

Use these commands for hand-written or machine-generated candidates. Keep separate checkouts for each revision.

- [Inspect result fingerprints](evaluation/results/query-values/README.md). `branchline values` shows exactly where the recorded type-check and borrow-check results occurred. Missing observations stay separate. This needs a newly recorded trace.
- [Select a distinguishing test suite](docs/frontier.md#choose-a-small-set-of-checks). In a controlled comparison of a baseline and sixteen proposals, four downstream builds distinguish all 135 pairs with different recorded outcomes. All [68 selected checks](evaluation/results/separation/README.md) were independently replayed.
- [Test related trait additions together](evaluation/intervals/impl-sets/README.md). At the first failing release of each generated inference client, removing a single impl worked for six programs. Joint edits and individual restorations accounted for the other five.

The v0.7 packages include the compiler extension. Use glibc 2.36 or later for Linux. On older systems, use the source build below. [Run it with a minimal nightly toolchain](compiler/README.md#run-the-prebuilt-driver) on Linux or macOS. The default wrapper and the suite command run on stable Rust.

## Start from your own crates

[Generate a plan from Cargo manifests](docs/plans.md#start-from-cargo-manifests). Repeat `--candidate` for more revisions or `--downstream` for additional clients.

```sh
branchline init --baseline path/to/old --candidate path/to/new \
  --downstream path/to/workspace --features serde,derive --out work/inputs
branchline check work/inputs/plan.json --share-features --attribute --repair --out work/report
```

Start without `--features` for default builds. Inspect `inventory.json` for skipped packages and `plan.json` for the proposed support policy before running the second command.

## Reading the configuration map

In a generated consumer of `arrayvec`, `ArrayString::<16>::new().as_ref().len()` builds on 0.7.4. On 0.7.6 an extra `AsRef<Path>` implementation makes the receiver ambiguous when `std` is enabled. The [known upstream report](https://github.com/bluss/arrayvec/issues/276) describes the same inference problem.

| [Consumer plan](evaluation/plans/arrayvec.json) | Baseline | Candidate |
|---|---:|---:|
| Supported assignments | 256 | 256 |
| Builds that pass | 256 | 192 |
| Builds that fail | 0 | 64 |
| Failure condition | never | `std && text` |

Here `std` is forwarded to the library. `text` activates the downstream call. The other six flags enable distinct downstream code. The [independent Cargo control](evaluation/results/arrayvec-cargo-1.json) and [cargo-hack sweep](evaluation/results/arrayvec-hack-1.json) check every assignment. The counts describe the constructed downstream configurations in this plan.

![Offline report for arrayvec showing 64 regressed and 192 retained assignments, with the failing Rust statement and replay commands](docs/arrayvec.png)

Each square represents a downstream feature combination. The highlighted example has both `std` and `text` enabled. Turn either off to recover a build that passes.

## Try the example

For a ready-made report, extract the [demo ZIP](https://github.com/nazeeh111/Branchline/releases/download/v0.8.0/branchline-0.8.0-demo.zip) and open `report/report.html`. Open `queries.html` to follow a cached type check, or `typed/queries.html` to see how a method’s inferred result changed while the program still compiled. These pages work offline without an installation.

To build it yourself, start in the repository root with Rust 1.82 or later. The [binary archives](https://github.com/nazeeh111/Branchline/releases/tag/v0.8.0) include both commands and the same offline example. See `START.md` in the archive.

```sh
cargo build --locked --bin branchline
target/debug/branchline check examples/pulse/plan.json --out .branchline/demo
```

**Exit 1 is expected.** One candidate narrows a return type. It breaks three of the recorder's 24 supported configurations. The viewer and the second candidate remain compatible. Open `.branchline/demo/report.html` to inspect the flags and nearest retained build. You can also query the report and reproduce the witness from the terminal.

```sh
target/debug/branchline frontier .branchline/demo
target/debug/branchline suite .branchline/demo --plans .branchline/selected
target/debug/branchline explain .branchline/demo narrow recorder host compact metrics
cargo check --offline --locked --manifest-path .branchline/demo/witnesses/0000/before/Cargo.toml
cargo check --offline --locked --manifest-path .branchline/demo/witnesses/0000/after/Cargo.toml
```

The `frontier` command shows which proposals have a strictly smaller regression set and gives an example. The last command should emit `E0308`. Omit `--out` on subsequent checks to get a fresh directory. The [example plan](examples/pulse/plan.json) compares three revisions and two consumers. Run `cargo install --locked --path .` to install `branchline` and `cargo branchline` locally.

## Measured coverage

The [v0.4.0 Linux trials](releases/v0.4.0/README.md#independent-measurements) measured **verified build verdicts per child CPU-hour**. Each table reports the median of three paired ratios. Above one favors Branchline. Each verdict concerns one requested build on one release. Branchline’s time includes checking, witness generation and reporting. Independent verification and discovery are separate.

### Unmodified downstream libraries

**New wide comparisons.** [Five unmodified library plans](evaluation/broad/README.md) covered 51,072 requested builds per arm over three rotations. At 12 flags, regex-automata reduced 8,192 requests to six effective builds. The median throughput was **42.38× cargo-hack** and **0.92× grouped Cargo**. With default features off, all 128 requests in the regex control were distinct. Branchline reached 0.90× each control there. Grouped Cargo receives the independently computed partition before timing. These results depend on redundancy. They do not establish a general tenfold compiler speedup.

The original whole-library measurements follow.

| Library and flags | Requests | Effective | Checks by Branchline | vs cargo-hack | vs grouped Cargo |
|---|---:|---:|---:|---:|---:|
| syn, defaults on | 256 | 8 | 8 | 2.36× | 0.93× |
| syn, defaults off | 32 | 32 | 32 | 0.86× | 0.85× |
| serde_json | 32 | 16 | 16 | 0.97× | 0.89× |
| prost-reflect | 24 | 24 | 56 | 0.73× | 0.73× |

With syn defaults on, 256 requests reduced to eight builds and Branchline reached 2.36× cargo-hack’s throughput. Grouped Cargo was faster in all four workloads. The [whole-library protocol](evaluation/projects/README.md) gives grouped Cargo the effective feature sets before timing. Branchline must derive its own groups. The 56 checks for prost-reflect include verification and reduction work for eight regressions. The other workloads found none.

### Generated Rust clients

| Generated workload | Verdicts per trial | vs cargo-hack | vs batched Cargo | vs direct rustc |
|---|---:|---:|---:|---:|
| Original compatible pairs | 896 | 17.36× | 7.30× | 6.08× |
| Including the itoa major migration | 1,920 | 29.46× | 12.93× | 10.51× |
| 4 flags per compatible pair | 96 | 2.42× | 1.27× | 1.19× |
| 6 flags | 384 | 7.85× | 3.47× | 3.06× |
| 8 flags | 1,536 | 30.04× | 12.90× | 10.70× |
| 10 flags | 6,144 | 122.85× | 55.88× | 41.42× |

At ten flags every trial exceeded 10× against each control. The ratio against direct rustc ranged from 41.22× to 42.20×. The original compatible widths reached 6.08× by that comparison. These clients share many guarded Rust functions. The [protocol](evaluation/SCALING.md) uses the default stable wrapper. Compare the [prior study](evaluation/results/scaling-03/README.md), [all 51 paired timings](evaluation/results/scaling-04/README.md) and [whole-library timing records](evaluation/results/projects-04/README.md).

## What sharing looks like inside rustc

Use `branchline owners REPORT --html functions.html` with a [whole-library trace](compiler/README.md#follow-a-function-across-whole-library-builds). In the [v0.5 scheduling study](compiler/SCHEDULING.md), changing the order of equivalent-group representatives raised type checks loaded from disk from 13,445 to 21,403 out of 48,480 observed functions across builds. The median throughput gain over the same cache in its original order was 4.1%. The traced path reached 52.2% of the throughput of Cargo with precomputed groups. Every borrow check still executed.

In a [controlled study of 16 candidate revisions](evaluation/results/revisions/README.md), two clients made 216 guarded requests to 130 compiler owners across successful batches. The driver checked that all 86 repeated reads returned the same type-check and borrow-check objects within their sessions. Across revisions, rustc loaded 74 type-check results from its incremental cache and computed 56. Both modes agreed with the expected regression sets. The incremental run matched 544 separate ordinary builds. [Read how the driver works](compiler/README.md).

Run `branchline values evaluation/typed-pulse 0` in this checkout to inspect a [type change that compiled](evaluation/typed-pulse/README.md) using the saved compiler data. No nightly toolchain or build is needed to read the trace.

The [offline query explorer](evaluation/results/dependencies/README.md) connects each recorded dependency to its consumer conditions. Run `branchline trace evaluation/results/dependencies 2 296 --html queries.html` and open the file locally. The saved graph works without nightly or a live checkout of the measured crate.

In a [paired experiment with changing Cargo requests](evaluation/results/cache/README.md), `--family-cache` let rustc load 43 type checks across changes in resolved dependency features. Fourteen also crossed a revision change. Compiler calls fell from 152 to 125 across five workloads. All 1,560 ordinary Cargo checks per mode agreed. [Follow the same item across feature changes](evaluation/results/feature-loads/README.md). These are counts of type checks. The throughput study above uses the default settings.

Try `branchline trace evaluation/results/dependencies 0 296` after building from this checkout. That type check served two clients across sixteen supported builds. Inspect run 2 to see the cached result. The [compiler study](evaluation/results/dependencies/study.json) checks both revision orders against rustc’s own profiles.

### Changes that still compile

The [method result experiment](evaluation/results/observations/README.md) found that the same `value.clone()` call returned a reference on once_cell 1.20.2 and a value on 1.21.0. The original client passed on both. The optional `--observe-types` analysis generated a new client requiring a reference and confirmed its failure in ordinary Cargo. It keeps those generated probes separate from the release gate.

## What is checked

- **Guarded Rust functions** share type-check work across local feature assignments and consumers. A reduced decision diagram tracks when each result applies.
- **Whole downstream libraries** run through Cargo. Branchline checks the resolved dependency edge before accepting a result. Use `--share-features` to group requests made equivalent by Cargo or by the configuration predicates of a single source file. Macros and other unmodeled interactions take a direct path.
- **Suspected regressions** need a passing baseline and matching compiler failure in ordinary Cargo. `--attribute` tests edits in a disposable copy and can verify individual restorations after a joint change. `--audit` compares modeled verdicts with separate builds.
- **Output** includes an offline HTML explorer, `summary.md`, `report.json`, SARIF and Cargo witnesses. It separates retained, regressed, repaired, already failing and unresolved builds.

The plan engine checks `cargo check --lib` under the declared policy. Workspace diagnosis checks `cargo check --workspace` with the requested target and feature scope. A clean result does not establish runtime, linking, test, MSRV or ecosystem-wide compatibility. The [design notes](docs/design.md) specify the assumptions behind reuse.

## CI and contributing

The [CI workflow](.github/workflows/ci.yml) tests the engine, runs the demo and independently checks its evidence. Use [preflight](docs/preflight.md#gate-a-trusted-pull-request) for a quick release check, the [plan action](action.yml) for a declared family, or the [workspace action](workspace/action.yml) for dependency updates. See the [plan workflow](docs/plans.md#ci) and [lockfile workflow](docs/diagnose.md#check-a-pull-request).

```sh
cargo fmt --all -- --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
```

For a bug report, include the compiler version, the smallest plan you can share and what ordinary Cargo did. Review reports for private paths and source before posting. See [security guidance](SECURITY.md).

The embedded [DM Sans](src/web/OFL.txt) subset uses the SIL Open Font License. Original project code is licensed under [MIT](LICENSE-MIT) or [Apache 2.0](LICENSE-APACHE), at your option.
