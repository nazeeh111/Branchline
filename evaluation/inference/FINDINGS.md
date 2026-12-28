# Ten Rust programs that compiled without a warning before an upgrade

[The new rules](../../src/discover/inference.rs) supplied both types and expressions from rustdoc, starting with just two checkouts per package. [The study](https://github.com/nazeeh111/Branchline/actions/runs/52359531140) ran the development build at [8152457](https://github.com/nazeeh111/Branchline/commit/8152457cb85da2b0165611214b843119118ce903) on Rust 1.94.0. All ten confirmed clients compiled without a downstream warning on the old release. Each failed on the new release with identical client bytes. The combination of two public paths to the same tracing type, and multiple expressions for the same API change, makes these **ten example programs, not ten distinct bugs**.

The [follow-up history](../intervals/README.md) localized these changes, tested a map lookup and verified explicit type choices across 121 published versions.

## Evidence from the new packages

| Newly selected package | Generated failure | API lints | Candidate edit verified |
|---|---|---|---|
| [tinystr 0.8.0 → 0.8.2](results/tinystr/receipt.json) | Ambiguous borrow of TinyAsciiStr | Passed | [Remove Borrow for str](results/tinystr/check/witnesses/0000/replay.json) |
| [serde_bytes 0.11.4 → 0.11.19](results/serde_bytes/receipt.json) | Ambiguous input to From for ByteBuf | Flagged | [Remove From for Vec of bytes](results/serde_bytes/check/witnesses/0000/replay.json) |
| [tracing-core 0.1.9 → 0.1.36](results/tracing-core/receipt.json) | Two public paths to Level lose inference in a comparison with parsed text | Flagged | Deleting the impl prevented tracing-core itself from compiling |

The [tinystr client](results/tinystr/check/witnesses/0000/before/src/lib.rs) asks the compiler to infer the type returned by `Borrow::borrow`. The earlier version has the reflexive implementation. The [added implementation](https://github.com/unicode-org/icu4x/pull/6179) makes `str` another option. The new version produces E0283. With only that impl removed from a copy, the client compiles again. Restoring it restores the diagnostic. The independent API check passed 208 active lints and skipped 71. This is a possible source-compatibility hazard in a generated client. Public users may write more explicit code.

## New rules on the earlier sample

| Package | Regressions | API lints | What was verified |
|---|---:|---|---|
| [bstr 1.0.0 → 1.12.1](results/bstr/receipt.json) | 3 | Passed | Borrow on BStr and BorrowMut on BStr and BString. [One of the three removals](results/bstr/check/witnesses/0001/replay.json) passed. |
| [thin-vec 0.2.0 → 0.2.14](results/thin-vec/receipt.json) | 1 | Passed | From could no longer infer the input to Default. No single edit was verified. |
| [uuid 1.0.0 → 1.19.0](results/uuid/receipt.json) | 2 | Passed | [Removing one PartialEq implementation](results/uuid/check/witnesses/0000/replay.json) fixed both default and parsed comparisons. |

**UUID is a rediscovery.** The public reports [#786](https://github.com/uuid-rs/uuid/issues/786), [#787](https://github.com/uuid-rs/uuid/issues/787) and [#803](https://github.com/uuid-rs/uuid/issues/803) cover this implementation and associated inference problems. The [bstr additions](https://github.com/BurntSushi/bstr/pull/157) and [serde_bytes conversions](https://github.com/serde-rs/bytes/pull/51) were deliberate. Public source changes and downstream effects are different questions.

On 2026-12-28 I searched GitHub issue titles, bodies and comments for E0283 and E0284 in the six project repositories, then searched the relevant trait and type combinations and looked for matching change discussions. [An earlier tinystr break](https://github.com/unicode-org/icu4x/issues/2428) involved 0.6.x, and [the TinyAsciiStr hash report](https://github.com/unicode-org/icu4x/issues/9015) concerns a different property. [The bstr issue](https://github.com/BurntSushi/bstr/issues/14) concerns a different method call. I found no exact match for the tinystr, bstr, thin-vec, serde_bytes or tracing-core programs in this bounded search. Different wording or reports elsewhere could conceal a match. The results do not establish first discovery, a policy violation, or an outage for an existing user.

## Account for every selected pair

| Sample | Selected pairs | Pairs with proposals | Programs | Regressed | Already failing | Unknown program | Verified edits |
|---|---:|---:|---:|---:|---:|---:|---:|
| Additional libraries | 79 | 6 | 11 | 4 | 7 | 0 | 2 |
| Earlier libraries | 59 | 5 | 10 | 6 | 3 | 1 | 3 |

There were 42 independent Cargo audits and zero audit disagreements. Across both samples 126 pairs had no proposal from these rules. Discovery itself was incomplete for [derive_more](results/derive_more/discovery/discovery.json), whose default features include no derive. The [http baseline](results/http/check/report.json) failed inside the library, leaving its proposed client unresolved. Neither supplies a passing compatibility result.

The [ledger](RESULTS.md) also retains the hypotheses that already failed. [The protocol](README.md) distinguishes an inference rule, an independently reproducible client error, a source intervention and the separate cargo-semver-checks 0.52.0 outcome. The API comparison only describes the full release pair. A flagged pair need not have been flagged for this client error.
