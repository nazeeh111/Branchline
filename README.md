# Branchline

**Which downstream builds will this Rust release break?** Give Branchline a baseline, candidate checkouts and a support policy. It returns the exact feature conditions for observed or inferred build failures, a separate list of unresolved cases, and small projects you can check with ordinary Cargo.

[Try the example](#try-the-example) · [Write a plan](docs/plans.md) · [Correctness and design](docs/design.md) · [Reproduce the evaluation](evaluation/README.md)

Branchline is an experimental Rust compiler extension and CLI. It uses Cargo's compiler-wrapper interface. Stable Rust works for checks. Automatic API discovery and query profiling need nightly. Use trusted code, since Cargo can run build scripts and procedural macros.

## A real example

In a generated consumer of `arrayvec`, `ArrayString::<16>::new().as_ref().len()` builds on 0.7.4. On 0.7.6 an extra `AsRef<Path>` implementation makes the receiver ambiguous when `std` is enabled. The [known upstream report](https://github.com/bluss/arrayvec/issues/276) describes the same inference problem.

| [Consumer plan](evaluation/plans/arrayvec.json) | Baseline | Candidate |
|---|---:|---:|
| Supported assignments | 256 | 256 |
| Builds that pass | 256 | 192 |
| Builds that fail | 0 | 64 |
| Failure condition | never | `std && text` |

Here `std` is forwarded to the library. `text` activates the downstream call. The other six flags enable distinct downstream code. The [independent Cargo control](evaluation/results/arrayvec-cargo-1.json) and [cargo-hack sweep](evaluation/results/arrayvec-hack-1.json) check every assignment. These are constructed downstream configurations, not a census of projects on crates.io.

## Try the example

With Rust 1.82 or later, start in the repository root.

```sh
cargo build --locked --bin branchline
target/debug/branchline check examples/pulse/plan.json --out .branchline/demo
```

**Exit 1 is expected.** One candidate narrows a return type. It breaks three of the recorder's 24 supported configurations. The viewer and the second candidate remain compatible. Inspect the exact case and reproduce it without Branchline.

```sh
target/debug/branchline explain .branchline/demo narrow recorder host compact metrics
cargo check --offline --locked --manifest-path .branchline/demo/witnesses/0000/before/Cargo.toml
cargo check --offline --locked --manifest-path .branchline/demo/witnesses/0000/after/Cargo.toml
```

The last command should emit `E0308`. Omit `--out` on subsequent checks to get a fresh directory. The [example plan](examples/pulse/plan.json) compares three revisions and two consumers. Run `cargo install --locked --path .` to install `branchline` and `cargo branchline` locally.

## What is checked

- **Guarded Rust functions** share type-check work across local feature assignments and consumers. A reduced decision diagram tracks when each result applies.
- **Whole downstream libraries** run through Cargo. Branchline checks the resolved dependency edge before accepting a result. Macros and other unmodeled interactions take a direct path.
- **Suspected regressions** need a passing baseline and matching compiler failure in ordinary Cargo. `--attribute` tests individual edits in a disposable copy. `--audit` compares modeled verdicts with separate builds.
- **Output** includes `summary.md`, `report.json`, SARIF and Cargo witnesses. It separates retained, regressed, repaired, already failing and unresolved builds.

The unit of compatibility is `cargo check --lib` under the declared policy. A clean result does not establish runtime, linking, test, MSRV or ecosystem-wide compatibility. The [design notes](docs/design.md) specify the assumptions behind reuse.

## CI and contributing

The [CI workflow](.github/workflows/ci.yml) tests the engine, runs the demo and independently checks its evidence. A [composite action](action.yml) is available for other repositories. See [plan and CI instructions](docs/plans.md#ci).

```sh
cargo fmt --all -- --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
```

For a bug report, include the compiler version, the smallest plan you can share and what ordinary Cargo did. Review reports for private paths and source before posting. See [security guidance](SECURITY.md).

Licensed under [MIT](LICENSE-MIT) or [Apache 2.0](LICENSE-APACHE), at your option.
