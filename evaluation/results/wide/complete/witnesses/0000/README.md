# v0.7.4 → v0.7.6

From this directory, the first command should pass. The second should produce `E0282`.

```sh
cargo check --manifest-path before/Cargo.toml --locked --offline --lib --no-default-features --features std,text
cargo check --manifest-path after/Cargo.toml --locked --offline --lib --no-default-features --features std,text
```

The manifests refer to the original checkout paths. Keep both source trees and the Cargo cache available.
