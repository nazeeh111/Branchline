# When one removed derive breaks the library

This is a **post-study development rerun**. The seven positive packages and the parser failure were already known. The frozen [v0.2.0 results](FINDINGS.md) remain the discovery evidence. The [development run](https://github.com/nazeeh111/Branchline/actions/runs/52331288685) used [d956bb5](https://github.com/nazeeh111/Branchline/commit/d956bb5f8cafcc718dd1ec4bc3123d7b1ca772c1) with the same default features, Cargo dependency locks and compilers.

All 17 witnesses retained the same E0308 and passed independent Cargo replay. The released binary verified two causal edits. [An initial follow-up](https://github.com/nazeeh111/Branchline/actions/runs/52326627030) reached twelve by locating `#[derive(Clone)]`. Adding a control for containing types brought the total to 17.

| Source operation | Clients | Interpretation |
|---|---:|---|
| Remove a single explicit implementation or derived Clone | 11 | The client failed before the edit, passed after it and failed on restoration. |
| Remove Clone on the type and selected containing types | 5 | Removing just the related derives still produced the original client diagnostic. The combined edit fixed it. |
| Remove adjacent Clone and Copy together | 1 | [winnow Range](interventions/winnow/receipt.json) required a joint edit. This result identifies the tested set of changes. |

## A concrete dependency chain

In [bstr 1.12.1](interventions/bstr/receipt.json), the generated client for `Find` needs its original reference type. Removing the derived Clone on `Find` alone leaves other types in the library unable to derive Clone. A compiler error inside bstr cannot establish a downstream repair.

The [full experiment](interventions/bstr/check/witnesses/0002/replay.json) first retained the derive on `Find` while removing it from `Split` and `SplitN`. The client still failed in exactly the same way. Removing all three let the client pass. Restoring all three brought back the error. The negative control isolates the contribution of the primary edit within that group. It does not prove that this is the only possible fix.

The algorithm follows syntactic field type references through same-file structs and enums. It checks at most 16 related sites and declines ambiguous names. Aliases, macros, conditional declarations and cross-file dependencies can escape this search. The checks use private source copies. These edits test a hypothesis and can remove intended functionality. The [reference-preserving client](../timeline/README.md) is preferable when borrowing is the desired behavior.

## Deep types

The original [typenum result](results/typenum/discovery/discovery.json) stopped while parsing a deep rustdoc JSON object. The [rechecked result](interventions/typenum/discovery/discovery.json) visited the default context and proposed zero clients. This changes its discovery status to untested. No comparison is inferred. A bounded pre-scan and dedicated reader stack protect parsing, comparison and destruction of deep values. Documents over 2,048 nested containers remain unresolved.

## Repeat the checks

Run `python3 evaluation/holdout/test_followup.py` to check all recorded hashes, the seven case comparisons, the eighth discovery receipt, and twelve deliberately altered records or deletions. The [source workflow](../../.github/workflows/followup.yml) also executes the checks. From a checkout of the linked development revision with the [study prerequisites](README.md), run

```sh
export RUSTUP_TOOLCHAIN=1.94.0
cargo build --locked --bin branchline
python3 evaluation/holdout/followup.py work/interventions --binary target/debug/branchline
python3 evaluation/holdout/followup.py work/interventions
```

The first invocation reconstructs edits from recorded byte ranges, checks the dependency and diagnostic identities and runs the ordinary Cargo projects in fresh directories. The second validates the saved evidence. The [per-case hashes](interventions.json) cover the committed portable records.
