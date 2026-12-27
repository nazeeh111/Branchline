# v1.0.16 → v1.0.26

From this directory, the first command should pass. The second should produce `E0061`.

```sh
cargo check --manifest-path before/Cargo.toml --locked --offline --lib --no-default-features
cargo check --manifest-path after/Cargo.toml --locked --offline --lib --no-default-features
```

The manifests refer to the original checkout paths. Keep both source trees and the Cargo cache available.
