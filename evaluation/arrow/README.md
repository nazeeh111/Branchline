# When a new trait method breaks Apache Arrow

Chrono 0.4.40 added a default `Datelike::quarter` method. The published `arrow-arith` 54.2.0 already defined `ChronoDateExt::quarter`. A generic function with both bounds could no longer resolve `d.quarter()`. Apache Arrow [documented the conflict](https://github.com/apache/arrow-rs/issues/7196) and [bounded the dependency for the patch release](https://github.com/apache/arrow-rs/pull/7210).

We chose this **known incident after publishing Branchline v0.1.0**. It is a check of the released program on a new case. It contributes no observations to the speedup or novelty claims.

## The published executable

[The pinned run](https://github.com/nazeeh111/Branchline/actions/runs/52247585245) downloaded the [Linux x86-64 release](https://github.com/nazeeh111/Branchline/releases/tag/v0.1.0), verified the archive against [SHA256SUMS](../../releases/v0.1.0/SHA256SUMS) and ran it unchanged. The [receipt](released.json) records the executable digest, compiler, selected dependency edges, failure site, per-side status and independent verification.

| Unmodified arrow-arith | Published Chrono requirement | 0.4.39 | 0.4.40 | Comparison |
|---|---|---|---|---|
| 54.2.0 | `0.4.34` | Pass | E0034 | Regression |
| 54.2.1 | `>= 0.4.34, < 0.4.40` | Pass | Excluded | Unresolved |
| 54.3.0 | `0.4.40` | Excluded | Pass | Unresolved |

“Excluded” means Cargo did not select the proposed normal dependency. It cannot tell us whether a manually altered client would compile. The third row demonstrates a working candidate, with no valid comparison to the baseline.

The first row produced an ordinary Cargo witness. A separate Python verifier replayed the two sides from fresh target directories and matched the downstream compiler diagnostic at `temporal.rs:92`. The vendor pool fixes `arrow-array`, `arrow-buffer`, `arrow-data` and `arrow-schema` to the corresponding client release. The two locks differ in Windows support packages. On the tested Linux target all 33 registry package names, versions and enabled feature sets agreed. The check concerns the library build on one target.

## Reproduce

Use a clean checkout, Python 3.12, Rust 1.94.0, the [v0.1.0 binary](https://github.com/nazeeh111/Branchline/releases/tag/v0.1.0) and an empty output path. Run from the repository root. Cargo executes trusted upstream build code.

```sh
export RUSTUP_TOOLCHAIN=1.94.0 CARGO_INCREMENTAL=0
python3 evaluation/arrow.py --binary /path/to/bin/branchline --out work/arrow
```

[Five crate checksums](inputs.json) pin the original packages. Each of [three plans](plan-54.2.0.json) points to the released sources. Two [seed locks per plan](locks) prepare a temporary directory of registry packages. The first download needs network access. All comparisons and replays use that directory offline. The runner verifies input files again before it writes `work/arrow/receipt.json`. Repeating the experiment can change raw report hashes due to elapsed times.

The [workflow](../../.github/workflows/arrow.yml) also uploads raw reports and Cargo witnesses for 30 days. The inputs, locks and receipt remain here. Older runs without locked seeds served to establish those inputs.
