# What broke, and how we checked

A **regression** in this study means that the same downstream library configuration passed on the baseline and failed on the candidate with a reproducible compiler diagnostic. An **intervention** changes one piece of candidate syntax in a copy. The same test must fail before the edit, pass after it and fail again on restoration. This tests whether the edit matters for the witness. Other edits may fix the same failure.

## Nine builds broken by a patch release

Branchline checked the published archives, including the yanked `prost-types` 0.11.7. It kept the manifests and Rust sources of both downstreams unchanged. For `prost-reflect` the three requested switches were `serde`, `derive` and `text-format`. That gives eight on/off combinations. `protoc-gen-prost` has a single configuration here.

| Unmodified downstream | 0.11.6 | 0.11.7 | 0.11.8 |
|---|---:|---:|---:|
| [protoc-gen-prost 0.2.1](plans/protoc-gen-prost.json) | 1 pass | 1 fail | 1 pass |
| [prost-reflect 0.10.2](plans/prost-reflect.json) | 8 pass | 8 fail | 8 pass |

The [published archive](results/history/README.md) contains the reports, exact Cargo locks and both sizes of reproduction. The [verified run](https://github.com/nazeeh111/Branchline/actions/runs/52181425174) checked 27 whole builds and produced nine paired witnesses. The verifier checked that Cargo selected the intended direct dependency, that the registry packages in each old/new witness lock agreed and that each ordinary Cargo replay produced the expected diagnostic. Every E0603 failure reduced to this import.

```rust
use prost_types::compiler;
```

Restoring `pub` on the candidate module fixed each complete downstream project. The independent Python verifier repeated the edits from the saved source ranges. Restoring the private declaration brought back the failure. These are known historical regressions. The [protoc-gen-prost issue](https://github.com/neoeinstein/protoc-gen-prost/issues/54) identifies the import, the [prost-reflect issue](https://github.com/andrewhickman/prost-reflect/issues/28) records the affected release, and the [upstream fix](https://github.com/tokio-rs/prost/pull/824) restores visibility. The test uses a modern compiler and a fresh registry resolution. It recovers this incident without reconstructing every dependency version used in 2023.

## Two source-compatibility hazards from additive changes

These examples came from running discovery on [release pairs](seeds) without supplying downstream bodies. The discovery rules are purpose-built heuristics. These examples helped develop the rules and are not a held-out test of discovery accuracy. Each generated program below passed on the baseline and failed on the candidate. Neither example establishes that a deployed project actually depended on that inference.

### bytes 1.4.0 to 1.5.0

```rust
use api::BufMut;
let mut buf = &mut [Default::default(); 8][..];
buf.put_u8(1);
```

Here `api` is Cargo's alias for bytes. Rust could infer the slice element type on 1.4.0. [Adding another BufMut implementation](https://github.com/tokio-rs/bytes/pull/597) for a mutable slice of `MaybeUninit<u8>` leaves more than one possible element type. The [generated project](findings/bytes/check/witnesses/0000) fails with E0790 on the recorded compiler. The [intervention](findings/bytes/check/witnesses/0000/replay.json) removes the implementation at `src/buf/buf_mut.rs` lines 1422–1455. The second public path to this trait generated a second witness for the same change. Count this as one cause.

### once_cell 1.20.2 to 1.21.0

```rust
let _ = |value: &api::race::OnceBox<u32>| {
    let _: &api::race::OnceBox<u32> = value.clone();
};
```

The older version clones a reference. That can produce a warning about a redundant clone. The [new Clone implementation](https://github.com/matklad/once_cell/pull/275) selects an owned value instead, so the annotation fails with E0308. The [intervention](findings/once_cell/check/witnesses/0000/replay.json) removes the implementation at `src/race.rs` lines 443–450. See the [ordinary Cargo projects](findings/once_cell/check/witnesses/0000).

The [bounded issue search](results/issue-search.json) found no matching report in either upstream repository for these two specific examples. Public issue search misses private reports, external discussions and other wording. Priority is unknown. The separate [cargo-semver-checks 0.52.0 control](findings/api-lints.json) passed its enabled default-feature API checks for both pairs. It answers a different question.

## Controls, unresolved cases and limitations

| Pair | Result | Evidence |
|---|---|---|
| arrayvec 0.7.4 to 0.7.6 | The generated client fails under `std` with E0282. Removing `AsRef<Path>` restores inference. | [Intervention](findings/arrayvec/check/witnesses/0000/replay.json) · [known issue](https://github.com/bluss/arrayvec/issues/276) · [change](https://github.com/bluss/arrayvec/pull/218) |
| semver 1.0.16 to 1.0.26 | The optional `--shadow` search invents a downstream extension method. The new inherent method takes precedence, leading to E0061. This scenario is speculative. | [Client](findings/semver/check/witnesses/0000/after/src/lib.rs) |
| itoa 0.4.8 to 1.0.1 | A major version removed two exports and the assumed copy behavior of a buffer. | [Three witnesses](findings/itoa/check/summary.md) |
| base64 0.21.7 to 0.22.0 | Rust 1.100 nightly rejects an old `cargo-clippy` configuration in the baseline, leaving the comparison unresolved. With the tested 1.79.0 release, the baseline passes and the candidate reports E0308 on a variant used as a value. | [Unresolved](findings/base64/check/summary.md) · [older compiler](findings/base64/legacy/witnesses/0000/replay.json) |
| ryu 1.0.13 to 1.0.20 | The rule set generated no candidate. No compatibility conclusion follows. | [Discovery log](findings/ryu/discovery.json) |

## A control for upgrade policy

The unmodified `serde_json` 1.0.145 library passed [eight builds](findings/unchanged/report.json) against itoa 1.0.1 and 1.0.15. With a deliberately widened version requirement in [separate copies](prepare_downstream.py), upgrading itoa 0.4.8 to 1.0.1 broke [both tested configurations](findings/migration/summary.md) of `serde_json` 1.0.39. Both configurations of 1.0.72 passed. The reduced reproduction calls [one missing function](findings/migration/witnesses/0000/minimal/after/src/lib.rs). The original version requirement would have blocked this migration. It is excluded from claims about supported upgrades.

## Reproduce the automatic search

[Run 52181424978](https://github.com/nazeeh111/Branchline/actions/runs/52181424978) used `nightly-2026-09-01` on Linux, commit `0dfb098f3`. The separate legacy base64 check used stable 1.79.0, commit `129f3b996`. The [recorded compiler versions](findings/toolchains.json) and [complete workflow](../.github/workflows/discovery.yml) cover every step. The [original ZIP](https://github.com/nazeeh111/Branchline/releases/download/v0.1.0/branchline-0.1.0-discovery.zip) has SHA-256 `727012b1c0a930c7ec4ba2eb29c24789de9b9c5adbff77e6efd04c4a5c60de28`.

```sh
export RUSTUP_TOOLCHAIN=nightly-2026-09-01
rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal
rustc -Vv
python3 evaluation/fetch.py bytes
cargo build --locked --bin branchline
target/debug/branchline discover evaluation/seeds/bytes.json --out work/bytes
code=0
target/debug/branchline check work/bytes/plan.json --attribute --audit --out work/bytes/check || code=$?
test "$code" = 1
python3 evaluation/verify.py work/bytes/check --replay-edits
```

For the legacy comparison, fetch `base64`, install `1.79.0` with rustup and set `RUSTUP_TOOLCHAIN=1.79.0` for both `target/debug/branchline check evaluation/findings/base64/plan.json --direct --out work/legacy` and `python3 evaluation/verify.py work/legacy --replay`. Expect exit 1 from the check. The driver executable can stay compiled on the newer toolchain.

For a saved report, replace `work/bytes/check` in the last command with `evaluation/findings/bytes/check` after fetching the sources. To inspect a report without running Cargo, omit `--replay-edits`. The [evaluation instructions](README.md) cover the other controls.
