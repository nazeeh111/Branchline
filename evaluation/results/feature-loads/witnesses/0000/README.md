# published → narrow

From this directory, the first command should pass. The second should produce `E0308`.

```sh
cargo check --manifest-path before/Cargo.toml --locked --offline --lib --no-default-features --features compact,metrics
cargo check --manifest-path after/Cargo.toml --locked --offline --lib --no-default-features --features compact,metrics
```

The manifests refer to the original checkout paths. Keep both source trees and the Cargo cache available.
