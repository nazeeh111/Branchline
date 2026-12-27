# v0.4.8 → v1.0.1

From this directory, the first command should pass. The second should produce `E0425`.

```sh
cargo check --manifest-path before/Cargo.toml --locked --offline --lib --no-default-features --features formatter
cargo check --manifest-path after/Cargo.toml --locked --offline --lib --no-default-features --features formatter
```

The manifests refer to the original checkout paths. Keep both source trees and the Cargo cache available.
