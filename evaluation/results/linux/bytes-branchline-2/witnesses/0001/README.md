# v1.4.0 → v1.5.0

From this directory, the first command should pass. The second should produce `E0790`.

```sh
cargo check --manifest-path before/Cargo.toml --locked --offline --lib --no-default-features --features std,encode
cargo check --manifest-path after/Cargo.toml --locked --offline --lib --no-default-features --features std,encode
```

The manifests refer to the original checkout paths. Keep both source trees and the Cargo cache available.
