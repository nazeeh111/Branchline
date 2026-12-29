# A queue that relies on someone else's Serde feature

The [queue](consumer/src/lib.rs) only derives `Deserialize` in its `wire` build. Its [manifest](consumer/Cargo.toml) requests Serde, but only enables `serde/derive` itself when `explicit` is selected. The `bundle` feature enables both flags. [Settings 1.0.0](original/Cargo.toml) also requests the derive feature. [Settings 1.0.1](candidate/Cargo.toml) drops that request.

From the repository root, use a fresh output directory. Branchline checks offline by default. The CLI build brings the pinned Serde and its derive dependencies into the Cargo cache.

```sh
cargo build --locked --bin branchline
code=0
target/debug/branchline check examples/feature-loss/plan.json \
  --share-features --repair --audit --out work/queue || code=$?
test "$code" = 1
python3 evaluation/verify.py work/queue --replay --replay-edits
```

Only **`wire` on, `explicit` off, `bundle` off** regresses. All eight baseline requests pass. Seven candidate requests pass. The complete audit checks the assignments that shared their primary build with another request.

Compare the failing and restored cases with plain Cargo. The first command should fail at the derive and the second should succeed.

```sh
w=work/queue/witnesses/0000
cargo check --offline --locked --lib --no-default-features --features wire --manifest-path "$w/after/Cargo.toml"
cargo check --offline --locked --lib --no-default-features --features wire --manifest-path "$w/feature-after/Cargo.toml"
```

The intervention enables `derive` on Serde 1.0.228. A queue maintainer could add `serde/derive` to the queue's `wire` feature and recheck the whole family. The [evidence contract](../../docs/feature-repairs.md) describes the extra controls.
