# Diagnose the update that broke a build

After `cargo update`, leave your current files in place. Run this in the trusted Git workspace with **Cargo 1.97 or later**.

```sh
branchline diagnose --audit
```

Branchline compares the lockfile stored in `HEAD` against your working `Cargo.lock`. It runs the same current sources and manifests with different selections. It prints minimal failing sets, working rollbacks and a local `index.html` path. A release group can include packages that change together. Choosing a version in the report reads the already recorded result. No command runs in the browser.

For a pull request with both commits locally available, or a copy of a known good lockfile, choose either of these forms.

```sh
branchline diagnose --from origin/main --out work/pr
branchline diagnose --base-lock last-good/Cargo.lock --out work/local
```

To look for a Git diff after a failing update, use [the full-workspace patch option](workspace-patches.md) with `--patch --audit`. The original exit status is preserved.

### What happens to the checkout

Branchline locates the workspace root and reads the selected Git blob without switching branches. Each tested lockfile has a separate path. A deliberately invalid scratch lock verifies that Cargo honors [the resolver override](https://doc.rust-lang.org/cargo/reference/config.html#resolverlockfile-path) before any mixed resolution is attempted. An older Cargo that ignores it yields an unresolved result. All Cargo commands that resolve or build a project receive an explicit private lockfile path. This takes precedence over a global `resolver.lockfile-path` in Cargo configuration. Endpoint metadata and all compiled checks use `--locked`. The current lockfile and root manifest are checked for changes. Output defaults to a new folder under `.branchline`. Use a fresh `--out` outside the checkout if you want no report files there.

The scope is `cargo check --workspace --keep-going`. Add `--all-targets`, `--all-features`, `--no-default-features`, `--features a,b` or `--target TRIPLE` for an explicit check. Workspace metadata requests all features to inventory optional packages in the lockfile. Only the check uses the selected feature scope. The CLI uses its own target directory and clears compiler wrappers, environment Rust flags and the environment's default build target. It uses the working Cargo configuration. Keep source, configuration, environment and tools fixed. This is a compilation diagnosis. Tests do not run.

You must already have both lockfiles. The default mode is offline. If needed, populate your Cargo cache or specify `--online` to allow registry access. Cargo can execute arbitrary build scripts and procedural macros. Run untrusted projects in isolation. The runner does not sandbox them, protect other files from them or detect every environment change.

### Understanding a rollback

A failing update may consist of two individually safe changes. Conversely, a later change can mask an earlier failure. The report keeps either situation. When a smaller rollback passed, it shows the exact saved `Cargo.lock` together with a command for testing that selection in the original workspace. This does not edit your lockfile. The command is a POSIX shell command that uses the original report location. It sets the same compiler environment and puts build output under the saved case. For a clean replay, choose a new empty directory in the command’s `CARGO_TARGET_DIR` assignment. The workspace must still select the recorded compiler and Cargo versions.

The result is about the declared group boundaries, not a minimum over every possible package or every new release in the registry. If several changed packages are inseparable in the inferred graph, the version picker lists all the packages moving together.

### Reducing a failing dependency

If the updated workspace fails with a coded compiler error in an unchanged registry library, Branchline tries to reproduce the first eligible diagnostic in a new empty project. It requires the same Cargo and rustc versions, client, error code, package-relative file, line, column and full primary diagnostic message before confirming the reproduction. The reduced project uses the client's defaults. A fix tested in the isolated project still needs a full workspace check.

To check a named, unchanged registry library directly, give two files or directories in order. This mode does not need a Git repository or the workspace lockfile override. With single-client projects it can infer the library.

```sh
branchline diagnose old/Cargo.lock new/Cargo.lock --client reader@1.2.3 --audit
branchline diagnose --from HEAD~1 --client reader --out work/reader
```

This projects the named library into a fresh, empty Rust 2021 wrapper and checks it as a dependency using `cargo check --lib`. Only registry coordinates already present in each original lock are allowed. Other application dependencies can disappear. The result only covers that library and its chosen flags. Full workspace and isolated results can differ if another dependency supplies a needed feature.

## Try a real interaction

Extract the Cargo cases ZIP, or export a case from the CLI. The exported before and after lockfiles have an identical empty client. Use Linux x86-64 with Rust 1.92.0 for the recorded experiment. The final command needs cached dependencies or explicit network access. Use an isolated environment with no secrets.

```sh
branchline reproduce bombay-grid --out grid
rustup toolchain install 1.92.0 --profile minimal
RUSTUP_TOOLCHAIN=1.92.0 branchline diagnose grid/before-before grid/after-after \
    --online --audit --out diagnosis
```

**Expect exit 1.** Open `diagnosis/index.html`. Turn either update off. The library passes. Keep both updates and select **With request** to inspect the separate passing feature intervention. Withdrawing it restores the failure. The two mixed lockfiles are withheld from the diagnosis. They were independently constructed in the [four-build experiment](../evaluation/unification/FINDINGS.md).

| Version selection | Observed direct requester of `serde/derive` | Result |
|---|---|---|
| Both older | `serde_with` 3.6.0 and `url` 2.5.7 | Pass |
| New `serde_with` | `url` 2.5.7 | Pass |
| New `url` | `serde_with` 3.6.0 | Pass |
| Both newer | None | Fail |

The [larger client experiment](../evaluation/diagnose/COHORT.md) and [duo-auth example](../examples/duo-auth/README.md) show why activation changes alone cannot establish a regression.

## How evidence is collected

- **Resolution.** The [partitioner](../src/upgrades/axes.rs) follows dependencies from the client or all local packages. It selects changed version names at the first changed point on each path, then joins groups with overlapping changed subgraphs. Unassigned changes fall back to a single conservative group. The graph can include optional or target-inactive edges. The grouping makes no claim of minimal resolver coupling.
- **Checking a selection.** Cargo resolves a proposed mixed lock in private storage. Every selected registry package name, version and checksum must match exactly. The runner starts a locked build and requires a complete Cargo event stream. A coded primary Rust error in the chosen scope can establish failure. Tool errors, failed resolution and unsupported or missing observations are unresolved. The baseline, every failure and both workspace endpoints get a clean confirmation. `--audit` adds a fresh comparison to all other completed builds.
- **Minimality.** The [search](../src/upgrades/search.rs) starts at both endpoints and prioritizes possible causes and repairs. Every verdict concerns only its own combination. To certify a failing set, it requires a passing baseline and a verified pass for **every proper subset**. To certify a rollback, it requires the complete update to fail, the selected rollback to pass and every proper subset of those reversions to fail. This is inclusion minimality. There can be several solutions of different sizes. Missing subsets leave a candidate unproved.
- **Forward fixes.** In isolated mode, a feature loss must be visible in the normal target tree and the corresponding library artifact. [Source hints](../src/upgrades/hints.rs) also find features governing named declarations, implementations or methods in a changed dependency. A name in an error alone is insufficient. The [search](../src/upgrades/repair.rs) tests individual requests, combined requests and pairs on a single package, then tries deletions. A candidate must preserve registry identities and the client's active flags. It must pass independently and withdrawing it must recover the original failure. For joint recommendations every single omission must fail. A changed package version can support an update-only recommendation. No behavior or unique cause is proved.
- **Attribution.** The [requester check](../src/upgrades/providers.rs) compares the immediate nodes of Cargo's inverted feature tree to the compiled feature. Missing or conflicting evidence leaves the source unresolved. A listed requester is a package or feature node, not an assertion of upstream fault.

### Budgets and limits

The default `--budget 64` bounds distinct selections, including the endpoints. Increase it to at most 4,096. The representation supports up to 60 release groups. The remaining sets are represented symbolically, with their sizes preserved exactly in the viewer. `--repair-budget 16` bounds distinct candidate probes. Set it to zero to skip the optional reduction and feature search. A single selection can require metadata, tree inspection, compilation and clean controls. Budgets count selections or probes, not processes. `--timeout 300` is a per-process duration in seconds.

The reader accepts Cargo-generated version 3 and 4 lockfiles with crates.io packages and local paths. Git dependencies, alternative registries, ambiguous client versions and unrepresentable inputs need separate handling. A manifest incompatible with either locked endpoint can prevent the comparison. The analysis does not restore old manifests or declare an unchecked selection successful.

| Exit | Meaning |
|---|---|
| 0 | Passing baseline, complete coverage and no failure |
| 1 | Passing baseline and one or more confirmed failing selections, possibly only an intermediate combination |
| 2 | Invalid command, unsupported input format or setup error |
| 3 | Baseline failed or coverage incomplete, with no confirmed regression |

Keep `diagnosis.json`, the saved cases and the same toolchain. Review reports before sharing. Workspace commands contain local paths. For a two-lockfile report, verify the evidence without invoking Rust, then optionally replay trusted projects with fresh Cargo targets.

```sh
python3 -B evaluation/diagnose/verify_locked.py diagnosis
python3 -B evaluation/diagnose/verify_locked.py diagnosis --replay
```

The Python replay needs the recorded rustc version, target, Cargo cache and source configuration. Its offline checks cover the decision nodes, selected packages, outcome counts, minimality and repair controls. Saved records cannot prove they came from an honest compiler. Re-execution supplies an independent check.

## Check a pull request

For repositories that commit `Cargo.lock`, use the [workspace action](../workspace/action.yml) when that file changes. It builds the CLI and checks the pull request's current source with both the baseline and proposed lockfiles. The exact base commit must be available locally. Use a trusted checkout on an isolated runner, without secrets or write permissions. Select a toolchain with Cargo 1.97 or later and Python 3.12 or later.

```yaml
name: Dependency upgrades
on:
  pull_request:
    paths: [Cargo.lock]
permissions:
  contents: read
jobs:
  diagnose:
    runs-on: ubuntu-24.04
    env:
      RUSTUP_TOOLCHAIN: 1.97.0
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          fetch-depth: 0
          persist-credentials: false
      - run: rustup toolchain install 1.97.0 --profile minimal
      - uses: nazeeh111/Branchline/workspace@v0.7.0
        with:
          from: ${{ github.event.pull_request.base.sha }}
          online: 'true'
          patch: 'true'
          all-targets: 'true'
          budget: '64'
      - if: always()
        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9
        with:
          name: lockfile-diagnosis
          path: branchline-diagnosis
          if-no-files-found: warn
```

This example permits registry downloads. For preloaded dependencies omit `online`. The action audits every checked selection by default. The job fails on confirmed regressions, incomplete coverage and invalid comparisons, including a lockfile edit with no registry versions to compare. Its summary lists counts and up to ten minimal updates and rollbacks of each kind. The `exit-code` and `unresolved` outputs let a later step distinguish the outcomes. If the two lockfiles cannot be resolved there is no count of unresolved combinations.

The optional `patch-verified` output identifies an accepted full-update diff. `patch-unresolved` counts unresolved selections with the edited manifests. The uploaded HTML is read-only. Replay commands use paths from the original checkout and report location. To reproduce on another machine, check out the same source, select the same toolchain and rerun `branchline diagnose --from BASE --audit` with the same scope. The [integration test](../.github/workflows/workspace-action.yml) checks both the expected failed gate and all three rollback choices.
