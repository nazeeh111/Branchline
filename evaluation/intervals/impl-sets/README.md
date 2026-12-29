# When removing one impl leaves the question open

The first [release-interval study](../README.md) established six source interventions for eleven failing programs. A [follow-up](https://github.com/nazeeh111/Branchline/actions/runs/52406622049) kept the exact failing clients, adjacent versions, explicit controls and compiler diagnostics. It reproduced all six single edits. Removing and then selectively restoring new implementations established five more joint interventions. All eleven generated programs now have a tested source intervention. Several programs probe the same library change.

| Earlier unexplained program | Lines removed together at the first failing release | Restoring just this line’s impl reproduced the same downstream error |
|---|---|---|
| [bstr 1.5.0](https://github.com/BurntSushi/bstr/blob/1.5.0/src/impls.rs#L676-L695), borrow of `BStr` | 676, 690 | 676 |
| [bstr 1.5.0](https://github.com/BurntSushi/bstr/blob/1.5.0/src/impls.rs#L165-L177), mutable borrow of `BString` | 165, 172 | Either 165 or 172 |
| [thin-vec 0.2.10](https://github.com/mozilla/thin-vec/blob/v0.2.10/src/lib.rs#L1953-L2088), conversion of a default value | 1953, 1968, 1984, 1999, 2019, 2074 | Any of 1953, 1968, 1984, 1999 or 2019 |
| [tracing-core 0.1.12](https://github.com/tokio-rs/tracing/blob/tracing-core-0.1.12/tracing-core/src/metadata.rs#L654-L725), comparison with parsed text through each of two public paths | 654, 695 | 654 for both |

Line numbers refer to the published crate file, including outer attributes in the selected syntax range. Repository source links give context. A deleted block with no successful independent restoration receives no individual credit. The table counts ten restoration experiments, including the two public paths to the same tracing type.

## Why single removals can fail

Some traits depend on another implementation. Deleting `PartialEq` while keeping the corresponding `PartialOrd` can leave the upstream crate unable to type check. Other impls can each independently cause an ambiguity. Removing one conversion leaves another available. For thin-vec, five additions were independently sufficient within this intervention. One at a time, with the other five additions removed, each of the five brought back the original client error.

## Protocol

[The implementation](../../../src/cause/impl_set.rs) proposes two to eight new impls in one file for one nominal receiver and changed trait. It can include matching `BorrowMut` or `PartialOrd` dependencies. The search is bounded and cannot find every relevant set.

The unmodified copy must first reproduce the original downstream diagnostic. The joint removal must let the client compile. Restoring the original candidate must reproduce the same error again. Branchline then keeps one impl at a time and removes the rest. It requires at least one individual restoration to bring back that error, with matching feature requests, resolved dependency features, lockfile and client identity. An upstream compilation failure cannot satisfy this requirement. The ordinary [Python replayer](../../replay.py) applies the recorded byte ranges independently and repeats every credited experiment with Cargo in a fresh target directory.

These experiments establish effects for the original failing input and the stated edits. They do not show that the group is globally minimal or that deleting public functionality is an appropriate fix.

[Recorded results](results.json) · [Run and artifact identities](receipt.json) · [Reproduction workflow](../../../.github/workflows/impl-sets.yml)

Run `python3 evaluation/paired_checks.py` to check the archived summaries and original single-edit identities. To regenerate the full controls with Rust 1.94.0 on Linux and the locked source packages, use a fresh checkout with the new CLI.

```sh
export RUSTUP_TOOLCHAIN=1.94.0 CARGO_INCREMENTAL=0
cargo build --locked --bin branchline
python3 evaluation/intervals/impl_sets.py evaluation/intervals/fresh --binary target/debug/branchline
python3 evaluation/intervals/impl_sets.py evaluation/intervals/fresh
```
