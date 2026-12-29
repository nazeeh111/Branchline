# Generated type constraint

Both original builds passed. This extra program requires the earlier result category at one method call. The first command should pass and the second should produce `E0308`. Keep the original API checkouts available.

```sh
cargo check --manifest-path before/Cargo.toml --locked --offline --lib --no-default-features --features compact,metrics
cargo check --manifest-path after/Cargo.toml --locked --offline --lib --no-default-features --features compact,metrics
```
