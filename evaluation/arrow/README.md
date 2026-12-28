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

## Automatic discovery and intervention

We then extended the analyzer on this case. [The follow-up run](https://github.com/nazeeh111/Branchline/actions/runs/52250638175) used [source revision 2d42c9c](https://github.com/nazeeh111/Branchline/tree/2d42c9c720b70675208acbaf2022dd105e9d518f). Its [receipt](investigation.json) distinguishes the unmodified client from the generated program. The new reducer is outside the v0.1.0 measurement above.

Given just [two Chrono trees and the clock feature](seed.json), `discover --shadow` generated six probes. Five broke, including repeated paths through re-exports. These are five test programs. The count cannot establish five distinct defects. One generated program exposed the `Datelike::quarter` conflict without reading Arrow.

Starting independently with the failing Arrow package, Branchline used rustc's two candidate names to build this standalone expression. Both this reduction and the original failed with `E0034` and the same pair of trait names on the new release. Both checked on the baseline.

```rust
let _ = {
    trait ChronoDateExt { fn quarter(&self); }
    fn check<Receiver: chrono::Datelike + ChronoDateExt>(value: Receiver) {
        let _ = value.quarter();
    }
};
```

Deleting the default method breaks Chrono itself. rustc reported two missing calls, in [formatting.rs](https://github.com/chronotope/chrono/blob/v0.4.40/src/format/formatting.rs#L188) and [parsed.rs](https://github.com/chronotope/chrono/blob/v0.4.40/src/format/parsed.rs#L723). Branchline renamed [the declaration](https://github.com/chronotope/chrono/blob/v0.4.40/src/traits.rs#L47) and just those calls in a temporary copy. Both Arrow and the generated client then compiled. Restoring the original names brought both failures back.

The verifier repeats the deletion, requires the exact set of missing-call spans, then recompiles the control, rename and restoration. The experiment establishes the effect of the coordinated change on these clients. A public method rename would itself break other uses and is not a recommended release fix.

## Reproduce

Use a clean checkout, Python 3.12, Rust 1.94.0, the [v0.1.0 binary](https://github.com/nazeeh111/Branchline/releases/tag/v0.1.0) and an empty output path. Run from the repository root. Cargo executes trusted upstream build code.

```sh
export RUSTUP_TOOLCHAIN=1.94.0 CARGO_INCREMENTAL=0
python3 evaluation/arrow.py --binary /path/to/bin/branchline --out work/arrow
```

[Five crate checksums](inputs.json) pin the original packages. Each of [three plans](plan-54.2.0.json) points to the released sources. Two [seed locks per plan](locks) prepare a temporary directory of registry packages. The first download needs network access. All comparisons and replays use that directory offline. The runner verifies input files again before it writes `work/arrow/receipt.json`. Repeating the experiment can change raw report hashes due to elapsed times.

To exercise the new source investigation in the same checkout, keep the two environment variables above and run the following commands.

```sh
rustup toolchain install nightly-2026-09-01 --profile minimal
cargo build --locked --bin branchline
python3 evaluation/arrow.py --binary target/debug/branchline --out work/investigate --investigate
```

Nightly produces the API descriptions. Rust 1.94.0 checks the generated plans and replays the witnesses.

The [workflow](../../.github/workflows/arrow.yml) also uploads raw reports and Cargo witnesses for 30 days. The inputs, locks and receipt remain here. Older runs without locked seeds served to establish those inputs.
