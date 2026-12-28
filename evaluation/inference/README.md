# Trait inference experiment

[What broke](FINDINGS.md) · [All cases](RESULTS.md) · [Run and receipt hashes](runs.json)

**Question.** Can an additive implementation make a previously warning-free downstream expression ambiguous? The initial [held-out study](../holdout/FINDINGS.md) found only a reference-cloning pattern with a baseline warning. This experiment tests other kinds of inference. It keeps the earlier 59 pairs separate from a second disjoint list of [93 library names](spec.json) selected before examining their discovery output.

## Protocol fixed before the run

- Apply the [same version rule](../holdout/README.md#selection) to the new names and the same [registry snapshot](https://github.com/rust-lang/crates.io-index/tree/4a70fd703b7f5ed3b6b5b1fa505f1cd9bc9be5a4). Freeze Cargo's default-feature dependency graph per pair before discovery. Record exclusions and incomplete runs. Both lists are convenience samples.
- Invoke `discover --inference` on each two-version seed without any client bodies or extension traits. Limit the follow-up checker to generated proposals with `infer-` rule identifiers. Rustdoc can nominate an expression just because it found an extra impl. Neither the number of impls nor the name of a trait is evidence of a break.
- Generate equality, parsing, ordering, conversion, borrowing, indexing, extension and collection constraints as applicable. For example, a comparison against `Default::default()` can be constrained by the sole comparison implementation. Adding another right-hand type may leave the compiler without a unique choice. Discard no failed or inapplicable hypothesis from the accounting.
- Use nightly-2026-09-01 for discovery and Rust 1.94.0 for ordinary builds, with default features on x86-64 Linux. Check all proposed clients with independent audits. Replay each regression twice with ordinary Cargo through the build gate and the independent replayer. Recheck the original baseline with default lint settings. Count downstream warnings separately. Include source edits only when the intervention passes and the diagnostic returns after restoration.
- Run cargo-semver-checks 0.52.0 on each positive pair using the same default-feature rustdoc data. A clean comparison is a pair-level lint result. It does not establish novelty, a violation of the crate's support policy or breakage in an installed program.
- Do not pool this post-study work into the original held-out discovery or throughput claims. Distinguish the earlier cases used for exploration, previously untested targets, expressions, release pairs and source changes.

Recompute the new selection with `python3 evaluation/holdout/select_pairs.py --inference`. The checked-in lock preserves the selected crate hashes if the registry snapshot is no longer reachable.

## Resolving exact-version conflicts

[The first graph preparation](https://github.com/nazeeh111/Branchline/actions/runs/52356424954) stopped when the two derive_more releases required different exact versions of derive_more-impl. This happened before discovery. For any pair with this Cargo version conflict, resolve the two roots separately. Use the union of both checksummed vendor directories during each offline comparison. Keep all selected releases, identify split locks with `-r0` and `-r1`, and preserve the actual resolved dependency choices in the Cargo witnesses.

## Reproduce

[The resolution run](https://github.com/nazeeh111/Branchline/actions/runs/52357770014) produced 82 locks for the 79 additional eligible pairs. The split pairs are derive_more, thiserror and zerocopy. The remaining 59 use the [earlier locks](../holdout/locks). [Eight hosted jobs](https://github.com/nazeeh111/Branchline/actions/runs/52359531140) executed the trial. The committed text records retain plans, diagnostics, dependencies and projects. The derive_more discovery error includes the public CI workspace path.

Run `python3 evaluation/inference/ledger.py` with Python 3.12+ to check every saved record offline. To generate fresh results use a checkout of [8152457](https://github.com/nazeeh111/Branchline/tree/8152457cb85da2b0165611214b843119118ce903) for the measured implementation. The [workflow](../../.github/workflows/inference.yml) pins both compilers and the API control on Linux. Use an isolated machine for third-party build scripts. From the root run

```sh
export RUSTUP_TOOLCHAIN=1.94.0
cargo build --locked --bin branchline
python3 evaluation/inference/trial.py work/inference --binary target/debug/branchline --case tinystr
python3 evaluation/inference/trial.py work/inference --case tinystr
```

Omit both `--case tinystr` flags to execute all 138 comparisons. Use a new output path. The runner writes a registry cache limited to checksummed packages per release pair. The generated Cargo projects can be run without Branchline once their source archives and dependencies are available. For instance, after the tinystr run use `cargo check --locked --manifest-path work/inference/tinystr/check/witnesses/0000/before/Cargo.toml` and then replace `before` with `after`. Expect E0283 on the second side.
