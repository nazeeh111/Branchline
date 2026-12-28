# A 48-feature stress test

A [generated arrayvec client](../../plans/arrayvec-wide.json) has one fixed obligation and 47 individually gated obligations. An additional flag requests `std` from each library. All flags participate. The supported family has 2⁴⁸ assignments. These are combinations of a constructed API exercise, not a count of deployed clients.

The [Linux run](https://github.com/nazeeh111/Branchline/actions/runs/52270821494) used the pinned arrayvec 0.7.4 and 0.7.6 trees and Rust 1.94.0. [Its receipt](linux.json) distinguishes symbolic counts from executions. The complete report used six Cargo checks and two rustc refinements, including the ordinary witness pair. The [checker](../../certificate.py) then reconstructs the projection from the plan and recorded compiler outcomes. Conditional on the item isolation model, `std && text` describes the failing region. The change affects the inferred target of `ArrayString::as_ref`. See [the known incident](https://github.com/bluss/arrayvec/issues/276).

| Mode | Retained assignments | Confirmed region | Unresolved comparisons |
|---|---:|---:|---:|
| Complete | 3 × 2⁴⁶ | 2⁴⁶ | 0 |
| One upstream context | 2⁴⁷ | 0 | 2⁴⁷ |
| No witness budget | 3 × 2⁴⁶ | 0 | 2⁴⁶ |
| No compilation budget | 0 | 0 | 2⁴⁸ |

The complete model counts 281,474,976,710,656 pairs. Exactly 70,368,744,177,664 contain both flags. An ordinary Cargo control separately compiled a fixed sample of 256 assignments per release. All 256 old builds passed. Eighty-seven new builds produced the expected failure. There were no disagreements in those 512 checks. Only this sample and the selected replays were checked individually. None of the wide-family results enter the CPU comparison.

### Host records

The four checked-in reports, [per-mask sample](sample.json) and [summary](summary.json) come from a separate run on Apple Silicon with rustc 1.100.0-nightly and [engine 4fda878](https://github.com/nazeeh111/Branchline/tree/4fda87819b7dc6944a6124205d7a6ddb28e7828c). The [Linux receipt](linux.json) used [38bcce2](https://github.com/nazeeh111/Branchline/tree/38bcce21110d497170a721a0a133ee6af7064ba0). Both hosts used the same input and sample masks. All four structural counts and the 87 sampled failures agree. Raw report hashes differ with toolchain, timings and paths. This is a cross-check of one sample, not twice the number of distinct assignments.

Run `python3 evaluation/wide.py evaluation/results/wide` to recheck the local records without a compiler or network connection. To reconstruct an offline report from any saved result, use `branchline render evaluation/results/wide/complete --out wide.html`.

## What the second checker establishes

The [set interpreter](../../family_sets.py) compiles Boolean formulas using Python's parser on a restricted token alphabet. It packs eight low bits into truth tables and uses the opposite variable order for decisions over the remaining bits. It interprets the supplied Rust decision graph in this representation. It reconstructs support, activation, context coverage, query guards, ordinary witness regions, exact counts and minimum assignments. A reported failure on a batch needs an isolated confirming item. A reported success needs every active demand covered. Missing contexts remain unresolved.

This checks the recorded derivation. It assumes a truthful record of compiler executions, an immutable environment and the [isolation conditions](../../../docs/design.md). The checker only accepts uninstrumented, isolated probe plans in its stated subset. The finite [verifier](../../verify.py) handles the other modes. Neither method proves general Rust compatibility. Both implementations can hit resource limits on difficult formulas.

## Reproduce

Run from the repository root with Python 3.12 and Rust 1.94.0. The control sampler builds trusted sources offline after fetching the pinned crate archives.

```sh
python3 evaluation/test_certificate.py
cargo build --locked --bin branchline
python3 evaluation/fetch.py arrayvec
python3 evaluation/wide.py work/wide --binary target/debug/branchline --sample
python3 evaluation/certificate.py work/wide/complete --plan evaluation/plans/arrayvec-wide.json --replay
python3 evaluation/wide.py work/wide
```

The control includes both extremes, every one-bit change from each extreme, and additional deterministic masks. The tests compare 720 sets with enumerated truth assignments and cross-check 15 smaller historical reports. Thirteen deliberately corrupted records exercise rejection paths. A first development input omitted two mutable bindings and failed on the baseline. Those bindings were corrected before the complete runs. A separate test initially counted only half of a disjoint high-bit example. Its expected count now comes from direct enumeration of all three participating bits.
