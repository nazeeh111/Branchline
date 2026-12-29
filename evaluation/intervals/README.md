# From an ambiguous expression to an exact release interval

[First failing releases](RESULTS.md) · [Run the tinystr example](../../examples/tinystr-lookup/README.md) · [Run the feature example](../../examples/serde-edge/README.md)

The [inference trial](../inference/FINDINGS.md) found ten generated expressions across six release pairs. This **follow-up** added a map lookup after observing the tinystr result. The eleven client histories include two paths to the same tracing type. The [Linux run](https://github.com/nazeeh111/Branchline/actions/runs/52383080305) used [b6fc2ed](https://github.com/nazeeh111/Branchline/commit/b6fc2edb2dc7701c8721470f0a64d7b28d5c4c8e). It ran every original expression and an explicit alternative across the [121 selected versions](versions.json), including two yanked archive versions for historical reconstruction.

| Build outcome | Inferred type | Explicit alternative |
|---|---:|---:|
| Compiled | 95 | 232 |
| Client error | 137 | 0 |
| Blocked before reaching the client | 1 | 1 |

All **466** classifications agreed with independent Cargo audits. One client on each side of the feature switch could not be classified. The explicit alternatives provide compiling examples. This study does not establish equivalence at runtime.

[A second attribution pass](impl-sets/README.md) held all eleven clients and release boundaries fixed. Grouped source edits with individual restorations explained the five programs that did not respond to a single deletion.

## Why the map lookup failed

A map keyed by `TinyAsciiStr<16>` accepts borrowed keys. On tinystr 0.8.0 the parsed type in `table.get(&text.parse().ok()?)` was determined by the only relevant borrow. In [0.8.1 the library implemented Borrow for str](https://github.com/unicode-org/icu4x/pull/6179). The unchanged program fails with E0277 on the tested compiler. Giving `parse` an explicit key type worked on 0.8.0, 0.8.1 and 0.8.2. [The recorded intervention](results/tinystr/first/d001-infer-lookup/witnesses/0000/replay.json) removes one implementation from 0.8.1, observes a passing client and restores the same error. The [independent example](../../examples/tinystr-lookup/README.md) uses registry dependencies and no compiler extension.

This is a synthesized downstream scenario. [The earlier search](../inference/FINDINGS.md) found no exact report of this inference failure. It cannot establish first discovery. The change to uuid 1.12.0 is already [documented upstream](https://github.com/uuid-rs/uuid/issues/786).

## One unresolved interval

serde_bytes 0.11.18 failed before either client could be checked. Its manifest forwarded `std` and `alloc` to the wrong dependency. The [earlier attempt](https://github.com/nazeeh111/Branchline/actions/runs/52377807215) rejected the incomplete observations. The verifier now checks the precise pair of blocked cells and recomputes both possible outcomes for each missing cell. It never infers a successful repair across that gap.

A separate [18-build control](results/serde_bytes/feature-edges.json) isolates the dependency with a one-line consumer. With `std` or `alloc` on 0.11.18, the library failed with E0407. With both disabled it built. Changing only the active forwarding edge in the published manifest made it pass, and restoring the original edge reproduced the failure with the same lock. Enabling the corresponding feature through a second dependency also made the build succeed. [The published fix](https://github.com/serde-rs/bytes/commit/f7e67cabd4e86a9a767a5a45fa517704bbd66fa6) shipped in 0.11.19.

## Repeat and verify

Run `python3 evaluation/intervals/summary.py` from the repository root for offline verification. Add `--binary target/debug/branchline` to independently re-run the CLI history command against every saved report. The [record hashes](runs.json) cover the stored plans, per-version verdicts, controls, first-crossing replays and full history output. The portable records omit intermediate witness folders. The [workflow](../../.github/workflows/intervals.yml) regenerates them and validates the edits in fresh copies.

For a fresh experiment use the linked checkout, x86-64 Linux, Python 3.12+, Rust 1.94.0 and nightly-2026-09-01. The [locked package sets](locks) were [resolved first](https://github.com/nazeeh111/Branchline/actions/runs/52366966829). Use an isolated environment for third-party builds.

```sh
export RUSTUP_TOOLCHAIN=1.94.0
cargo build --locked --bin branchline
python3 evaluation/intervals/recheck.py work/new-intervals --binary target/debug/branchline --case tinystr
python3 evaluation/intervals/recheck.py work/new-intervals --case tinystr
target/debug/branchline history work/new-intervals/tinystr/check
```

Omit both `--case tinystr` flags for all six libraries. Run `python3 evaluation/intervals/registry.py` for the [separate sixteen stock Cargo builds](https://github.com/nazeeh111/Branchline/actions/runs/52384146645) of the two standalone reproductions.
