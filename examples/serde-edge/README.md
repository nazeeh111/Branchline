# When another dependency hides the break

The three manifests share a [one-line consumer](lib.rs). They pin serde_bytes 0.11.17, 0.11.18 and 0.11.19 from crates.io. Run each command separately with Rust 1.94.0.

```sh
cargo +1.94.0 check --locked --manifest-path before/Cargo.toml
cargo +1.94.0 check --locked --manifest-path after/Cargo.toml
cargo +1.94.0 check --locked --manifest-path after/Cargo.toml --features companion
cargo +1.94.0 check --locked --manifest-path fixed/Cargo.toml
```

Only the second should fail. In 0.11.18, the manifest forwarded the standard-library feature to serde while the active dependency was serde_core. The compiler could not find methods on `Visitor`. The `companion` feature enables `serde_core/std` from another edge of the graph. Cargo's feature unification lets the unchanged release compile.

The [upstream fix](https://github.com/serde-rs/bytes/pull/58) changes the feature forwarding. [The controlled experiment](../../evaluation/intervals/results/serde_bytes/feature-edges.json) also checks `alloc`, a bare configuration, each individual manifest edit and reversion. [Registry checks](https://github.com/nazeeh111/Branchline/actions/runs/52384146645) verify twelve builds of this example with stock Cargo.
