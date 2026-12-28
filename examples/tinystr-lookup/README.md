# A hash-map lookup that stops compiling

Both Cargo projects use [one unchanged client](lib.rs) and crates.io packages with committed locks. The only direct dependency changes from tinystr 0.8.0 to 0.8.1. This example was constructed from a generated probe. It identifies a possible source break without assuming an existing application was affected.

From this directory, use Rust 1.94.0 to run the following commands separately. The first passes, the second fails with E0277, and the third passes.

```sh
cargo +1.94.0 test --locked --manifest-path before/Cargo.toml
cargo +1.94.0 check --locked --manifest-path after/Cargo.toml
cargo +1.94.0 test --locked --manifest-path after/Cargo.toml --features explicit_types
```

The map has keys of type `TinyAsciiStr<16>`. [HashMap::get](https://doc.rust-lang.org/std/collections/struct.HashMap.html#method.get) can use a borrowed key type. [Adding Borrow for str](https://github.com/unicode-org/icu4x/pull/6179) lets the compiler consider another key type. The error appears in an expression that never spells `Borrow`.

```rust
// The compiler used to infer which type to parse.
table.get(&text.parse().ok()?).copied()
// This keeps the original key type explicit.
table.get(&text.parse::<Code>().ok()?).copied()
```

[Branchline's intervention](../../evaluation/intervals/results/tinystr/first/d001-infer-lookup/witnesses/0000/replay.json) removed just the added implementation in a temporary copy. The same client then passed. Restoring the implementation restored the diagnostic. [The registry-only run](https://github.com/nazeeh111/Branchline/actions/runs/52384146645) checked both forms and ran the example tests on each successful combination.
