# A returned reference becomes an owned iterator

The [selection and protocol](https://github.com/nazeeh111/Branchline/commit/6970b23d2217d63f3952f5244a1e4934293173d1) were public before discovery. [Cargo resolved the dependency graphs](https://github.com/nazeeh111/Branchline/actions/runs/52302809472) first. [Four Linux jobs](https://github.com/nazeeh111/Branchline/actions/runs/52306776088) ran the already released v0.2.0 binary on 59 library pairs with no supplied client bodies. All 59 records, including the zero-probe cases, are in [the ledger](RESULTS.md).

**The released program generated 21 clients across ten pairs.** Seventeen clients regressed, three kept compiling and one already failed on the baseline. The 42 separate Cargo audits agreed with the recorded classifications. Forty-eight other pairs generated no client at all. [typenum](results/typenum/discovery/discovery.json) exceeded the rustdoc JSON parser's recursion limit. These last 49 pairs supply no evidence of compatibility.

A [separate history study](../timeline/README.md) localized these changes across 111 library versions. All 17 original baselines warned about the no-op clone. The direct-reference variant passed all 332 checks.

## Try the memchr failure

This is the entire type constraint in one [generated consumer](results/memchr/check/witnesses/0000/before/src/lib.rs). Cargo calls the dependency `api`.

```rust
let _ = |value: &api::Memchr<'static>| {
    let _: &api::Memchr<'static> = value.clone();
};
```

On memchr 2.3.0 the compiler can duplicate the reference. On 2.7.6 it clones the iterator and reports E0308 because the destination still requires a reference. If the intent is to keep borrowing, using `value` directly expresses that intent. A no-op clone on a reference can already trigger a [rustc warning](https://doc.rust-lang.org/rustc/lints/listing/warn-by-default.html#noop-method-call). The study checks default Cargo settings. A project that rejects warnings may already reject the baseline.

To run just this example, use a fresh checkout with Python 3.12+, Cargo and Rust 1.94.0. Both releases here have no default registry dependencies. The Python command fetches only the two checksum-pinned crate archives. The final Cargo invocation should return a compiler error.

```sh
PYTHONPATH=evaluation/holdout python3 -c 'from dependencies import PAIRS, materialize
for release in PAIRS["memchr"]: materialize(release, None)'
case=evaluation/holdout/results/memchr/check/witnesses/0000
cargo +1.94.0 check --offline --locked --manifest-path "$case/before/Cargo.toml"
cargo +1.94.0 check --offline --locked --manifest-path "$case/after/Cargo.toml"
```

## What the two methods saw

| Tested releases | E0308 clients | API control | Source intervention verified by v0.2.0 |
|---|---:|---|---|
| [bstr 1.0.0 → 1.12.1](results/bstr/receipt.json) | 8 | Passed | None |
| [indexmap 2.0.0 → 2.12.1](results/indexmap/receipt.json) | 2 | Passed | None |
| [memchr 2.3.0 → 2.7.6](results/memchr/receipt.json) | 3 | Passed | None |
| [rustc-hash 2.0.0 → 2.1.1](results/rustc-hash/receipt.json) | 1 | Passed | None |
| [slab 0.4.3 → 0.4.11](results/slab/receipt.json) | 1 | Flagged | [Iter](results/slab/check/witnesses/0000/replay.json) |
| [thin-vec 0.2.0 → 0.2.14](results/thin-vec/receipt.json) | 1 | Passed | [IntoIter](results/thin-vec/check/witnesses/0000/replay.json) |
| [winnow 0.7.0 → 0.7.14](results/winnow/receipt.json) | 1 | Flagged | None |

All 17 witnesses exercise the **same class of method resolution change**. Multiple types can change in one commit. These counts measure generated programs, not distinct defects or affected users. On slab and thin-vec, removing the new implementation in a copy made the failing program compile. Reinstating it brought back the same diagnostic. The binary did not verify a causal edit for the other 15 clients.

cargo-semver-checks 0.52.0 ran 208 active lints on each of the seven default-feature rustdoc pairs and skipped 71. Five release comparisons passed, accounting for 15 of the 17 clients. The other two each triggered a major-change check. The evidence records the pair-level outcome. It does not establish which particular witness an API lint could predict. There is no cross-tool timing comparison here.

A [post-study development experiment](INTERVENTIONS.md) then verified interventions for all 17 programs. Five needed additional edits to containing types and one needed a joint Clone and Copy change.

## Prior reports and scope

The language behavior is [known](https://github.com/rust-lang/rust/issues/43236). Projects deliberately added Clone to support real use cases. Relevant public discussions include [memchr #102](https://github.com/BurntSushi/memchr/pull/102), [bstr #174](https://github.com/BurntSushi/bstr/pull/174), [indexmap #348](https://github.com/indexmap-rs/indexmap/pull/348), [rustc-hash #52](https://github.com/rust-lang/rustc-hash/pull/52), [slab #110](https://github.com/tokio-rs/slab/pull/110) and [winnow #739](https://github.com/winnow-rs/winnow/issues/739).

On 2026-12-28 a bounded GitHub issue search in those six repositories and [mozilla/thin-vec](https://github.com/mozilla/thin-vec) found no matching issue for `"clone" "E0308"`, `"noop_method_call"` or `"clone" "expected reference"` in titles, bodies and comments. A separate search for `clone` in issue and pull request titles recovered the earlier work above. Search results depend on indexing and wording. This is evidence of a gap in this API lint run and a limited search, with no claim of first discovery or impact on unmodified downstream projects.
