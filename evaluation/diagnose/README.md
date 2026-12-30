# Which combinations of dependency upgrades fail?

Start with [the workflow for a broken build](../../docs/diagnose.md). The [offline diagnosis archive](https://github.com/nazeeh111/Branchline/releases/download/v0.7.0/branchline-0.7.0-diagnoses.zip) contains a version picker, compiler evidence and ordinary Cargo projects for each comparison. Extract the ZIP and open `index.html`. Compiling third-party code requires an isolated environment and the recorded compiler and dependencies.

## What was withheld

We compiled the CLI with an **empty case catalog**. It received the two endpoint lockfiles, target and access to a read-only set of dependencies. It could not consult the reference outcomes or the intermediate lockfiles. The [comparison harness](study.py) separately checks the proposed package versions, checksums, coverage, diagnostic sites and intervention controls. Two independent campaigns recorded 19 comparisons each. The first campaign tested the [historical catalog](https://github.com/nazeeh111/Branchline/actions/runs/52551033706) and [six additional cases](https://github.com/nazeeh111/Branchline/actions/runs/52551921040). The follow-up repeated [the catalog](https://github.com/nazeeh111/Branchline/actions/runs/52561827447) and [the six new checks](https://github.com/nazeeh111/Branchline/actions/runs/52561827512) with the intervention search enabled.

| Question | Observation |
|---|---|
| Did the campaigns agree? | All 40 release selections agreed on coverage, status and recorded client diagnostics. |
| How many comparisons failed? | 13 of 19, covering 12 distinct affected clients. Six comparisons retained compilation. |
| How many interventions worked? | 11 comparisons across 10 broken clients. Nine passed on both endpoints. The Cairo and ghapi requests were checked on the upgrade only. |
| Can the results be rebuilt? | The second campaign contains 40 version selections and 24 additional request and omission controls, each with an ordinary Cargo project. |

These are selected examples. Bombay contributes multiple comparisons, including a passing earlier graph, a later failure and the two-switch test. Neither a loss of a shared feature nor a changed package name establishes breakage. The two remaining affected clients, rasi-mio and pavex_session_memory_store, have no verified automatic feature intervention in these records.

### The last request for a feature

In [Bombay](../unification/FINDINGS.md) two unrelated dependencies each requested Serde's derive macros. The newer version of either dependency dropped its request. The other older package kept the build working until both changed. The [independent feature-tree check](https://github.com/nazeeh111/Branchline/actions/runs/52639592144) obtained the requesters for each selection. We preserve the [observations](requesters.json) separately from the original trials. Provider rows are joined only for matching studies. The later duo-auth discovery and publication-date reconstruction used different graphs and remain separate.

In the [additional client screen](COHORT.md), 40 of 57 clients retained the shared flag, five lacked a library target and six remained unresolved. Six lost the flag. Five of those still compiled. [Duo-auth](../../examples/duo-auth/README.md) failed on the later graph and in an independent [February 2024 reconstruction](https://github.com/nazeeh111/Branchline/actions/runs/52553508726). A direct request for `serde/derive` repaired the build. The original repository and issue searches described in the example found no matching report. This is evidence for an apparently overlooked interaction. It cannot establish novelty, the prevalence of the breakage, an outage or an upstream compatibility obligation.

### Does automatic reduction survive a workspace check?

A [separate experiment](https://github.com/nazeeh111/Branchline/actions/runs/52666480106) on Rust 1.97.0 uses one-member application workspaces depending on five unchanged libraries. The applications are controlled harnesses. They are distinct from upstream application repositories. The [runner](published.py) builds in network-disabled containers, then puts each independent reference lock into an ordinary private project and starts Cargo in a new container. A match requires the full primary error message, package-relative path, code, line and column and the expected library package.

| Workspace dependency | Selections | Request verified in the reduced project |
|---|---:|---|
| bombay | 4 | `serde/derive` |
| duo-auth | 2 | `serde/derive` |
| wayland-client | 2 | `nix/fs` and `nix/poll` together |
| cairo-lang-casm | 2 | `cairo-lang-utils/parity-scale-codec` and `cairo-lang-utils/schemars` together |
| ghapi | 2 | `reqwest/form` |

Every workspace verdict matched independent Cargo. The reduction recovered the failing library and diagnostic in all five cases. The [patch study](#applying-the-patches) tests these suggestions on the complete harnesses. The [fixture](workspace.py) also checks a dirty checkout with two overlapping failure conditions, three minimal rollback choices, a masking change, an invalid baseline, a separately configured lockfile and optional dependencies.

## Recheck the results

For the saved evidence use Python 3.12 or later from the repository root. These commands do not build dependencies.

```sh
python3 -B evaluation/diagnose/verify_locked.py
python3 -B evaluation/unification/audit.py
python3 -B evaluation/unification/catalog.py
```

The [checker](verify_locked.py) reconstructs the decision diagram, counts its classifications, recomputes all proper-subset obligations and compares the lockfile inventory, feature requests and controls. See [initial inputs](archive-runs.json), [follow-up inputs](repair-runs.json) and the [archive reader](archive.py). These checks concern saved evidence. They cannot certify the truth of historical measurements without trusting the original producer or rerunning compilation.

With Cargo 1.97 or later, a trusted local build can exercise the fixture without a public registry once Branchline itself is built.

```sh
cargo build --locked --bin branchline
python3 -B evaluation/diagnose/workspace.py target/debug/branchline
python3 -B evaluation/diagnose/fixture.py target/debug/branchline
```

For independent compilation of the exported projects, use the matching Linux rustc and Cargo versions and a populated offline Cargo cache. For example, from the repository root after extracting the diagnoses ZIP into `work` and caching the case's dependencies, run the following in isolation.

```sh
RUSTUP_TOOLCHAIN=1.92.0 python3 -B evaluation/diagnose/verify_locked.py \
  work/branchline-0.7.0-diagnoses/bombay-grid --replay
```

The [historical workflow](../../.github/workflows/diagnose.yml) and [workspace workflow](../../.github/workflows/workspace.yml) contain the fresh collection commands, toolchains, pinned image and isolation settings. The frozen raw evidence in this repository remains available independently of the retention time for workflow artifacts.

## Applying the patches

[Four direct source checks](https://github.com/nazeeh111/Branchline/actions/runs/52704776591) and [five application checks](https://github.com/nazeeh111/Branchline/actions/runs/52704776552) tested eight complete workspace diffs. The two studies overlap in duo-auth. The nine reports cover 20 original selections. Among the eight accepted patches, the edited manifests repaired eight failing selections and preserved eight passing ones. Two older selections were incompatible with a new exact pin. Their patched outcomes are unresolved. The control where no patch was found contributes two original selections only.

| Project under test | Intervention | Outcome |
|---|---|---|
| duo-auth, utapi-rs, axum_rate_limiter source | Add `derive` to the existing Serde declaration | Both versions pass. All three updated locks stay byte-identical. |
| pavex_session_memory_store source | No verified intervention | Original migration failure retained |
| Bombay application | Add a request for `serde/derive` | All four combinations pass |
| duo-auth application | Add a request for `serde/derive` | Both versions pass |
| Wayland application | Request `nix/fs` and `nix/poll` | Both versions pass. Omitting either flag fails on the update. |
| Cairo and ghapi applications | Request two features on cairo-lang-utils or one on reqwest | Both full updates pass. The earlier lockfiles lack the exact releases requested. |

The [source runner](client_source.py) selected the affected clients without optional or development dependencies in the study index. It verified Cargo's vendor checksums, removed the empty wrapper and moved the unchanged client to the root. The other registry releases and checksums were fixed. Three cases use the authors' original manifests, and Pavex uses the registry-normalized manifest. The duo-auth manifest and failing Rust file also match Git blobs from [the upstream commit](https://github.com/ZentriaMC/duo-auth-rs/tree/be9d4106ced0218914293bda3b7aa65da9478998). These builds use Rust 1.97.0 with historical package selections. The earlier reconstruction uses Rust 1.76.0.

The [application runner](published.py) starts from a one-member Cargo project with one unchanged library dependency. In both studies a second container with no Branchline binary independently applies the patch, checks it with ordinary locked Cargo, and reverses it. The [local test](patch.py) includes a negative control in which both endpoints pass with a proposed edit but a previously healthy interior selection breaks. Other controls include a second workspace member, a build script reading the visible lockfile, a code-free diagnostic from `compile_error!`, a shared build directory and a 54-switch browser example.

Run `python3 -B evaluation/diagnose/verified_patches.py` to reconstruct the decision tables, package inventories, omitted feature checks and exact withdrawal evidence from the [raw reports](patches.json.xz). See the [input identifiers and checksums](patch-inputs.json) and [workspace patch contract](../../docs/workspace-patches.md). The downloadable HTML hides paths that were local to the runner. Use the original workflows for fresh builds.
