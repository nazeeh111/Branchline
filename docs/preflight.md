# Check a release before you ship

Run `cargo branchline preflight` in the root of a trusted library. It compares the package in `HEAD` with your files on disk, proposes downstream calls, and checks each one with Cargo. It also investigates the source changes and tests whether one rollback works for the entire checked group. For a real downstream crate, pass its package directory directly.

These commands are in the v0.8 source tree. The v0.7 binaries predate preflight. [Build from source](../README.md#try-the-example) with `cargo install --locked --path .` and keep Cargo's dependency cache available. The command works offline. It does not edit a supplied checkout.

## Try it on a real Cargo dependency

The repository includes a small meter library and a display that uses it. From the repository root, run

```sh
cargo branchline preflight examples/dial/original examples/dial/candidate \
  --downstream examples/dial/display --vary panel --migrate --out work/meter
```

The default display keeps working. With `panel` enabled, the release adds a second `level` method to a trait bound. Rust cannot choose between the two candidates. **Exit 1 is expected** even when a repair is available. Open `work/meter/index.html`. The report links the failing client to an ordinary Cargo project, a smaller Rust call when reduction succeeded, and the source rollback search.

The candidate also calls the new method in its own `over_limit` function. Undoing the trait change alone makes the library fail to compile, so the downstream result for that choice remains unresolved. Reverting both changes restores the two display builds. Branchline checks the combined diff and its reversal. It cannot prove that both edits are indispensable.

The original comparison can be replayed without Branchline.

```sh
cd work/meter/check/witnesses/0000
cargo check --manifest-path before/Cargo.toml --offline --locked --lib --no-default-features --features panel
cargo check --manifest-path after/Cargo.toml --offline --locked --lib --no-default-features --features panel
```

Expect the first command to pass and the second to fail with E0034. See the witness README for the smaller reproduction. To verify the complete experiment on a trusted machine, return to the repository root and run

```sh
python3 -B evaluation/isolate/preflight.py work/meter --replay
```

Python 3.12 or later, Git, a compatible Rust toolchain and cached dependencies are required. Without `--replay` the verifier checks the records, source coordinates and patch round trip without compiling the client. With it, the verifier also builds the exported evidence, repeats conclusive search trials and checks the original, patched and reversed candidate in fresh targets. The verifier has a finite enumeration limit. Keep the product of all Boolean assignments, consumers, targets and revisions below one million for the independent exhaustive check.

## Use your own library

```sh
# Compare a fetched base revision to the current package.
cargo branchline preflight --from origin/main

# Check two package directories with a precise support policy.
cargo branchline preflight old new --vary json,fast --support '!fast || json'

# Protect several libraries against the same candidate.
cargo branchline preflight old new --downstream ../screen --downstream ../archive \
  --vary panel,compression --trace-budget 96

# Check an exact expression under each of two feature requests.
cargo branchline preflight old new --vary fast \
  --caller 'let _: u8 = api::read();' --discover
```

`--out` chooses a new directory. Otherwise the command prints a fresh path under `.branchline/`. Git baselines use the committed tree at the same package path, including the manifest. The candidate includes eligible working files, including untracked ones. Use two explicit paths for moved packages. The result is a **private working directory** containing copies of the inputs, Cargo diagnostics and potentially unpublished code. Review it before sharing. Run only trusted inputs in an isolated environment. Cargo can run dependency build scripts and procedural macros. The command does not sandbox builds.

| Input | What is compiled |
|---|---|
| No explicit client | Proposed Rust calls from expanded rustdoc on nightly or unexpanded Rust declarations on stable. `--syntax` selects the latter explicitly. |
| `--caller CODE` | A Rust function body using the dependency as `api`. Repeat for additional bodies. `--discover` includes automatic proposals too. |
| `--downstream DIR` | The complete library of a consumer with a direct, active, normal crates.io dependency. Repeat for other trusted libraries. Use this mode separately from generated calls. |

Both sides must be package-root libraries with the same package name, `Cargo.toml` and `src/lib.rs`. The snapshot contract is described in [source isolation](isolate.md). Normal dependencies must come from a registry. A trusted top-level `build.rs` requires `--allow-build-script`. Proc-macro roots, external path dependencies, symlinked trees and custom build layouts are outside this mode. Use [plan generation](plans.md#start-from-cargo-manifests) for workspace inventories and multiple targets. For a particular application's exact old and new lockfile resolutions, use [diagnose](diagnose.md).

### What the flags mean

- `--vary a,b` enumerates the requested feature combinations, up to eight variables. `--support` accepts !, &&, || and parentheses. `--features a,b` fixes features on. Defaults stay enabled unless `--no-default-features` is supplied. Select one target with `--target TRIPLE`.
- With generated calls, features are forwarded to the library. A fixed upstream feature does not become a local `cfg` variable in the caller. A supplied caller using `#[cfg(feature="fast")]` needs `fast` in `--vary`.
- With whole packages, flags apply to **clients**. A varying flag that another client does not declare stays off for that client. Fixed flags must exist in every client. The client manifest chooses the upstream dependency's features and default settings.
- Cargo resolves a fresh harness with `[patch.crates-io]`. Branchline verifies the selected package path and direct edge through filtered metadata and the locked normal dependency tree. A requirement that excludes a release, a missing optional edge or missing build inputs yields an unresolved comparison. A successful build against another version does not count.
- `--max-checks` bounds the initial comparison, audits and witness work (512 by default). `--max-witnesses` defaults to eight. A potential regression without its confirmation remains unresolved. Each generated witness receives up to `--trace-budget` checks (default eight). Whole downstream packages share a separate joint search budget (default 64). A proposed patch gets three extra validation checks for each protected configuration. Discovery and Cargo resolution commands are separate costs.
- A preflight covers at most 256 caller configurations and 64 explicitly supplied calls or clients. A family includes only the enumerated requests, compiler, environment and target. It does not cover downstream binaries, tests, run-time changes, or every possible Rust program.

## Interpreting the result

| Exit | Meaning |
|---:|---|
| 0 | At least one previously working request stayed working. There were no confirmed losses or unresolved comparisons in the checked family. |
| 1 | A baseline pass became a confirmed downstream compiler failure. Inspect both the failures and the unresolved count. |
| 2 | The invocation or inputs were invalid, or the operation failed. |
| 3 | Coverage is incomplete, no caller was proposed, or no baseline success supports a clear result. |
| 4 | Compiler observations disagreed. A combined patch is withheld. |

Discovery generates hypotheses. A public method can shadow an extension method. An extra trait implementation can make an older inference ambiguous. Parsing source alone can miss macros, re-exports, generic code and `cfg` branches. Nightly discovery also has bounded rules. A generated failing caller establishes that code with this shape can break. To establish an impact on a specific published package, test the package itself.

### Deciding which edits to undo

Every protected configuration passed on at least one endpoint. Protection includes **newly working** callers. A caller that fails on both is reported separately. Unresolved comparisons or incomplete discovery block the combined patch. The original failure is still a release regression if a rollback is found.

For generated callers, Branchline isolates each confirmed witness using the [declaration search](isolate.md) and tests the union of verified edits on the complete candidate. It makes no minimality claim for that union.

For complete client packages, the search starts with the compiler's primary error locations. It ranks changed declarations and tries combinations across all sites. A new diagnostic exposed by a trial can suggest another change. The search uses the candidate manifest and non-library inputs throughout. Each check starts from the candidate's harness lock. An observed client failure disproves that choice. An unbuildable intermediate library leaves that trial inconclusive unless another protected client provides a concrete failure.

A verified `combined.patch` has passed every protected build. It is applied in a private copy. Reversing it must restore the source bytes, original outcomes and matching compiler evidence. For whole clients the verifier also checks the complete set of recorded downstream errors, including file, location and trait names. Review the diff for intended changes. A compile check says nothing about run-time behavior.

- **Inclusion-minimal rollback** means every strict subset of the chosen edits has its own observed downstream blocker. No monotonicity assumption is used. Another solution could use fewer edits.
- **Incompatible builds** can be proved only when the search has a blocker for every selection of the modeled edits. A minimal group also requires a concrete choice satisfying the remainder after omitting each member. This leaves open repairs outside those source choices.
- **Unresolved** can reflect an exhausted budget, an invalid hybrid, or a missing control. Untested choices receive no verdict.

`preflight.json` records the original comparison, links to witnesses and per-caller traces, or a joint search ledger. Edit and run numbers in the ledger are zero-based array indices. An empty list of undone edits means the proposal as submitted. Open the HTML offline to read these results without interpreting indices.

## Keep the release and update a client

`--migrate` asks for a second kind of patch. A file named `migration-000.patch` belongs in the first affected downstream checkout with input index 000. The index follows the order of `--downstream` arguments. A `combined.patch` belongs in the proposed library. Treat these as separate options. The CLI never applies either to the supplied trees.

In the display example the migration selects the existing extension trait at the call site. It keeps the new library method available.

```diff
-    sensor.level()
+    DisplayLevel::level(&sensor)
```

Branchline constructs a proposal in two cases.

- **Two traits offer the same method.** A reduced call identifies the local extension trait. The compiler must supply a matching qualification on a simple receiver. The current rule handles a single zero-argument lookup per witness.
- **A directly qualified function disappeared.** Branchline can redirect affected calls to a private module in that client file. It can copy a small, public, top-level function from the old library, with explicit imports of surviving public types or helpers. It checks simple positive feature gates against the baseline dependency. Macros, unsafe blocks, ambiguous declarations, missing locations and unsupported attributes can prevent a proposal. At most 128 sites and 16 adapters are considered per client.

**Review the source license, attribution, feature gates and behavior.** The second rule can copy third-party implementation code. The report records the original byte range, imports and locations for review. Compiler success alone cannot show that a different function or imported type preserves behavior.

Each proposal is tested separately in a private copy of its client. For every requested setting, Branchline compiles the original, patched and reversed client against both releases, six extra checks per setting. A verified patch must build everywhere in that client matrix. The controls must also reproduce the original outcomes, including all recorded compiler errors, the active dependency and the same lock bytes. Incomplete comparisons withhold these migrations. A failed patch check does not change the original release verdict.

Inspect the corresponding diff and confirm it applies from the correct package directory. For example, from the project root after the demo, run

```sh
git apply --no-index --check --directory=examples/dial/display work/meter/migration-000.patch
```

The [historical migration experiment](../evaluation/isolate/README.md#can-the-client-keep-the-new-library) tests a serializer against old and new releases and runs executable output checks. Those checks belong to the experiment. The CLI never runs client application code as a behavior test.

## Gate a trusted pull request

Fetch the base commit, install Rust, Python 3.12+ and Git, and warm the Cargo cache for the inputs first. In a trusted checkout containing the action, a workflow step can use

```yaml
- name: Protect downstream libraries
  id: release
  uses: ./preflight
  with:
    library: crates/meter
    from: ${{ github.event.pull_request.base.sha }}
    downstream: |
      ../screen
      ../archive
    vary: panel,compression
    output: work/release
```

The example needs the named package roots and a fetched baseline. From another repository replace `./preflight` with `nazeeh111/Branchline/preflight@<reviewed-commit>`. Pin a revision containing this action. Use `baseline` for a directory instead of `from`. Omit `downstream` for automatic discovery or supply `callers`, one complete Rust body per line. `discovery: add` adds discovery to explicit callers. `discovery: syntax` forces the source scan.

The [action](../preflight/action.yml) verifies the records and emits `exit-code`, `regressions`, `unresolved`, `verified-patch`, `minimal` and `verified-migrations`. Set `migrate: 'true'` to request downstream source edits. It fails on every nonzero CLI code, even when a proposed rollback passed. Only a summary goes to the step summary. The action does not upload source trees, apply a patch or push a commit. Keep untrusted PR code away from credentials and privileged runners.
