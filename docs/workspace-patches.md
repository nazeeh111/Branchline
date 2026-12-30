# Keep the update and check a patch

Run in a trusted Git workspace after updating dependencies, with Cargo 1.97 or later, Git and both release selections available offline.

```sh
cargo branchline diagnose --patch --audit --out investigation
```

A failing update still exits **1** when a repair works. The current source has not been patched. Open `investigation/index.html`, inspect the recorded compiler error and switch from **Current files** to **With patch**. The **Recorded builds** rows show both outcomes. Where the patch is available, expand **Review the patch and controls** to see the actual Git diff. Check the proposed feature requests, version requirements, affected targets and unresolved selections before adopting it.

To check the diff without editing any file, use the exact `git apply --check` command printed by Branchline. It also handles a workspace below the repository root. For a workspace at the repository root with the output above, the equivalent command is `git apply --check investigation/workspace.patch`.

Use [`--from` or `--base-lock`](diagnose.md) to supply a different known-good lockfile. Add `--all-targets`, `--features`, `--target` or `--all-features` to select the build. Use `--online` for registry downloads. The patch option is for complete workspace checks. Two-file mode and `--client` already produce independent Cargo reproductions.

## What is verified

1. **Start from a reproduced failure.** The workspace must pass on the old lock and fail with the update. Both observations must agree with clean checks. If a library can be isolated, a successful intervention in that empty project gets priority. Local source failures can also lead to a proposal without an isolated example.
2. **Find the declaration.** The runner considers features that disappeared from compiled libraries and source gates on matching operations. It requires the target’s normal Cargo feature tree and a corresponding compiler artifact. It follows dependency paths to a workspace member, prefers a nearer member and checks that a declared dependency refers to the intended release. A feature name in a diagnostic alone is insufficient.
3. **Edit a private copy.** Cargo edits the member manifest. Existing requirements, aliases, defaults, and unrelated dependency declarations must keep their parsed meaning. A needed transitive package can become a direct dependency pinned to the exact selected version with defaults disabled. Review such a pin, particularly in a library. The selected registry names, versions and checksums must agree exactly with the original update.
4. **Check the complete build.** A successful probe must compile with the selected flags. For a joint request, removing any single requested feature must make the full workspace fail again. A prior release check can already have the same feature through another dependency. The omission tests concern the full update. These are local necessity checks. Other working patches can exist.
5. **Test the actual diff.** A fresh copy has to reproduce the original error. Git applies the generated diff. The result must match the edited files byte for byte, pass cleanly, and retain the baseline workspace target and feature inventory. Reversing the patch must restore the copied bytes and the exact original compiler evidence. The application sources and registry packages remain unchanged.
6. **Look for new regressions.** For each original release selection with a known verdict, test the same edited manifests with its own locked package inventory. A newly added dependency may require Cargo to rewrite a local lock entry. Any change to the registry selection leaves that check unresolved. Only the full update receives the entire generated diff. A confirmed new failure in a previously passing selection withholds that candidate, even if both endpoints pass. The search can then try other proposals.

A different release can be required by a new exact dependency pin. If that release is absent, the older configuration goes in `patch.validation.incompatible`. Its result remains unresolved. If the runner cannot confirm another previously passing selection for a different reason, that candidate is withheld. A direct `compile_error!` with an identifiable source span counts as a compiler failure even without a numeric code.

The report stores the original results independently of the patch. In `diagnosis.json`, `patch.verified` means the diff passed on the **full update** with the controls above. For an accepted patch, inspect `patch.validation.trials` and `patch.validation.coverage` for the other selections. Unchecked or incompatible selections remain unresolved. The original release gate is separate from the computed gate for the edited manifests. Rejected edits with an observed new failure have a counterexample under `patch.rejected`. No rejected patch file is offered.

## Limits

- The search orders a limited set of features by observed loss and source evidence. It tries single requests, grouped requests and a combination across up to four packages. It can miss alternatives, mutually exclusive flags and other placements. Optional, target-specific or ambiguous declarations can prevent a recommendation. A missing patch does not prove that no repair exists.
- `--repair-budget` bounds distinct probes per search. Positive values are required with `--patch`. Final clean confirmations, Git replay and checks of the edited manifests use additional builds. `--budget` bounds the original release selections. The report keeps the unvisited region. Verification time can grow with the number of distinct resolutions.
- Copying is limited to 96 MiB including file overhead and a depth below 64. The private copy includes ordinary uncommitted files. It omits the report directory, version control directories, root `target`, `.branchline`, `node_modules`, standard environment files and Cargo home files other than local configuration. A symlink, special file or local package outside the workspace can prevent a patch. Keep the original sources and build environment fixed. Builds must be deterministic and relocatable. This is not a sandbox. Build scripts and procedural macros are executable code.
- The outcome concerns compilation. The intention of a feature change, runtime behavior, API compatibility and a library's preferred version range still require review. The diff can contain comments and source paths. Inspect it before sharing.

## Evidence

- [Five published libraries as dependencies](https://github.com/nazeeh111/Branchline/actions/runs/52704776552) include a two-package change in Bombay, two required flags in Wayland and upgrade-only fixes for Cairo and ghapi. The harness runs stock Cargo in other containers and verifies both application and reversal of the diff.
- [Four client source trees](https://github.com/nazeeh111/Branchline/actions/runs/52704776591) exercise a different path. Branchline edits three authors' existing Serde declarations. The Pavex migration produced no verified feature patch. [The duo-auth diff](../examples/duo-auth/workspace.patch) matches the manifest in [the original commit](https://github.com/ZentriaMC/duo-auth-rs/blob/be9d4106ced0218914293bda3b7aa65da9478998/Cargo.toml).
- The [workspace tests](../evaluation/diagnose/patch.py) cover uncommitted files, a renamed dependency inherited from a virtual workspace, two packages needing three features together, a repair that breaks a different member and a proposal that passes both endpoints but breaks a previously passing combination. Repeat these tests with `cargo build --locked --bin branchline` and `python3 -B evaluation/diagnose/patch.py target/debug/branchline`.
