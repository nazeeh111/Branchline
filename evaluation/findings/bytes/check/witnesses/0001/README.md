# v1.4.0 → v1.5.0

From this directory, the first command should pass. The second should produce `E0790`.

```sh
cargo check --manifest-path before/Cargo.toml --locked --offline --lib --no-default-features
cargo check --manifest-path after/Cargo.toml --locked --offline --lib --no-default-features
```

The manifests refer to the original checkout paths. Keep both source trees and the Cargo cache available.
