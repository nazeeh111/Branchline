# v0.11.6 → v0.11.7

From this directory, the first command should pass. The second should produce `E0603`.

```sh
cargo check --manifest-path before/Cargo.toml --locked --offline --lib --no-default-features --features serde,derive,text-format
cargo check --manifest-path after/Cargo.toml --locked --offline --lib --no-default-features --features serde,derive,text-format
```

The manifests refer to the original checkout paths. Keep both source trees and the Cargo cache available.

## Single-statement reproduction

The same diagnostic survives in these two small libraries.

```sh
cargo check --manifest-path minimal/before/Cargo.toml --locked --offline --lib --no-default-features --features serde,derive,text-format
cargo check --manifest-path minimal/after/Cargo.toml --locked --offline --lib --no-default-features --features serde,derive,text-format
```
