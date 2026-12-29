# When a dependency stops supplying a feature

A library can compile for years because another crate happens to enable a feature it needs. Cargo [combines feature requests](https://doc.rust-lang.org/cargo/reference/features.html#feature-unification) for a shared dependency, subject to [resolver and build-unit rules](https://doc.rust-lang.org/cargo/reference/resolver.html#feature-resolver-version-2). The practical question is whether an explicit request makes **this same client** work with **both** releases.

Try the [three-flag queue](../examples/feature-loss/README.md) or inspect the [published crate results](../evaluation/unification/FINDINGS.md). The CLI needs no list of suspected dependencies.

```sh
branchline check plan.json --share-features --repair --out work/report
```

If a regression is confirmed, this still exits 1. Read `summary.md` and open `report.html`. Each verified request is under `comparisons[].witnesses[].feature_repair` in `report.json`. The witness contains separate, ordinary Cargo projects. Branchline leaves your original manifests, lockfiles and Rust files alone.

## Interpreting a request

For a client using `nix` 0.26.4, the decisive request in one Wayland comparison was equivalent to the following line in the reproduction root.

```toml
[dependencies]
nix = { version = "=0.26.4", default-features = false, features = ["fs", "poll"] }
```

The tested manifest uses a dependency alias. The exact version keeps the experiment controlled. For a long-term client change, review which crate uses the API and declare the needed features on that dependency. Check that the request reaches the right version and target. Test other supported versions, the project's actual lockfile and its runtime behavior before adopting it.

## Evidence required for a recommendation

| Witness directory | Required observation |
|---|---|
| `before` | Original client compiles with the baseline |
| `after` | The same client fails with the candidate |
| `feature-after` | Candidate passes with the explicit request |
| `feature-before` | Baseline passes with the request and the same observed features as before |
| `feature-minus-i` | For a joint request, removing feature number `i` causes a compiler failure in the client |

Use the commands in the witness README to keep the target, default-feature setting and forwarded client flags identical. Running the manifest with Cargo defaults can exercise a different client. For the queue example, run both of these commands from the witness directory. The first should emit `E0433` and the second should pass.

```sh
cargo check --locked --offline --lib --no-default-features --features wire --manifest-path after/Cargo.toml
cargo check --locked --offline --lib --no-default-features --features wire --manifest-path feature-after/Cargo.toml
```

A final fresh check removes the whole request from the candidate. It must recover the original diagnostic, lockfile and observed features. The original `after` project is the withdrawal control for a single feature. For a joint request, omission checks can fail at different sites. Each flag is necessary **with the other selected flags fixed**. This does not establish that no different or smaller combination works.

Each intervention starts from its own original lockfile. The candidate may reactivate optional registry packages already present in the baseline with the same version, source and checksum. Every existing package identity must remain. The root dependencies and graph edges can change. Inspect `reactivated` for the inventory change and `checks` for the candidate, baseline and withdrawal run indices in that order. The comparison also checks the patched dependency edge, resolved release features and client features.

From a source checkout, check the evidence and repeat the builds using Cargo.

```sh
python3 evaluation/verify.py work/report --replay --replay-edits
```

Keep the report and original checkouts available. Review the source or isolate execution before replaying someone else's builds. Cargo may run build scripts or procedural macros.

## Where the search stops

[Selection](../src/project.rs) combines metadata with the normal dependency tree for the chosen target. The tree walks two edges from the generated wrapper, through the selected client to its **direct normal dependencies**. A transitive dependency behind a re-export can be out of reach even if its version is unchanged. For example, the `ghapi` case needed a request on `reqwest` behind `ireq`. That intervention came from a [separate experiment](../evaluation/unification/FINDINGS.md#six-more-failures-in-locked-comparisons).

[The search](../src/feature_repair.rs) requires an unambiguous version from crates.io, a matching compiled artifact and identical active client features across the comparison. It skips procedural macros, ambiguous units and changed dependency versions. This prevents a merged host and target observation from masquerading as an applicable request. A valid intervention on another release of a dependency can still go undiscovered.

For each eligible dependency the search considers up to eight lost, representable feature names in sorted order. It tries single flags first, postponing `default`. It then tries the combined set. After a successful deletion it restarts the omission checks. Feature conditions can contain negation, so a failing full set does not rule out a passing subset. It does not combine requests to multiple dependencies.

The candidate search caches at most 32 distinct probes per witness and also respects `--max-checks`. It reserves checks for the baseline and withdrawal. Missing evidence, exhausted budgets or ambiguous observations can leave a confirmed regression without a recommendation. A missing repair never clears the regression. A recommendation establishes sufficiency for the recorded check. It does not assign blame, prove a unique cause, or guarantee that the new features have no other effects.

The [independent validator](../evaluation/feature_repair.py) reads the saved artifacts. [Single-flag](../evaluation/test_feature_repair.py) and [joint](../evaluation/test_joint_features.py) tests mutate the evidence and require rejection.
