# Branchline

**Which downstream builds will this Rust release break?** Give Branchline a baseline, candidate checkouts and a support policy. It returns the exact feature conditions for observed or inferred build failures, a separate list of unresolved cases, and small projects you can check with ordinary Cargo.

[Try the example](#try-the-example) · [Write a plan](docs/plans.md) · [Historical breaks](evaluation/FINDINGS.md) · [Compiler queries](compiler/README.md) · [Design](docs/design.md) · [Evaluation](evaluation/README.md)

Branchline is an experimental Rust compiler extension and CLI. The default Cargo wrapper works on stable Rust. The optional nightly driver reads type-check and borrow-check results inside rustc. Automatic API discovery and query profiling also need nightly. Use trusted code, since Cargo can run build scripts and procedural macros.

## A patch release that broke two published crates

[Branchline reproduced a historical regression](evaluation/FINDINGS.md#nine-builds-broken-by-a-patch-release) in `prost-types` using the original `protoc-gen-prost` and `prost-reflect` packages. All nine tested configurations passed on 0.11.6, failed on 0.11.7 and passed again on 0.11.8. Each failure reduced to `use prost_types::compiler;`. Restoring the visibility of that module fixed each reproduction.

Discovery also generated [two less obvious failures](evaluation/FINDINGS.md#two-source-compatibility-hazards-from-additive-changes) in bytes and once_cell. In each case, adding a trait implementation changed what an existing Rust program meant.

## Reading the configuration map

In a generated consumer of `arrayvec`, `ArrayString::<16>::new().as_ref().len()` builds on 0.7.4. On 0.7.6 an extra `AsRef<Path>` implementation makes the receiver ambiguous when `std` is enabled. The [known upstream report](https://github.com/bluss/arrayvec/issues/276) describes the same inference problem.

| [Consumer plan](evaluation/plans/arrayvec.json) | Baseline | Candidate |
|---|---:|---:|
| Supported assignments | 256 | 256 |
| Builds that pass | 256 | 192 |
| Builds that fail | 0 | 64 |
| Failure condition | never | `std && text` |

Here `std` is forwarded to the library. `text` activates the downstream call. The other six flags enable distinct downstream code. The [independent Cargo control](evaluation/results/arrayvec-cargo-1.json) and [cargo-hack sweep](evaluation/results/arrayvec-hack-1.json) check every assignment. These are constructed downstream configurations, not a census of projects on crates.io.

![Offline report for arrayvec showing 64 regressed and 192 retained assignments, with the failing Rust statement and replay commands](docs/arrayvec.png)

Each square represents a downstream feature combination. The highlighted example has both `std` and `text` enabled. Turn either off to recover a build that passes.

## Try the example

With Rust 1.82 or later, start in the repository root.

```sh
cargo build --locked --bin branchline
target/debug/branchline check examples/pulse/plan.json --out .branchline/demo
```

**Exit 1 is expected.** One candidate narrows a return type. It breaks three of the recorder's 24 supported configurations. The viewer and the second candidate remain compatible. Open `.branchline/demo/report.html` to inspect the flags and nearest retained build. You can also query the report and reproduce the witness from the terminal.

```sh
target/debug/branchline explain .branchline/demo narrow recorder host compact metrics
cargo check --offline --locked --manifest-path .branchline/demo/witnesses/0000/before/Cargo.toml
cargo check --offline --locked --manifest-path .branchline/demo/witnesses/0000/after/Cargo.toml
```

The last command should emit `E0308`. Omit `--out` on subsequent checks to get a fresh directory. The [example plan](examples/pulse/plan.json) compares three revisions and two consumers. Run `cargo install --locked --path .` to install `branchline` and `cargo branchline` locally.

## Measured coverage

The [three-trial Linux evaluation](https://github.com/nazeeh111/Branchline/actions/runs/52145007681) matched every assignment against two exhaustive controls. It measured the engine at [bbc2d7d](https://github.com/nazeeh111/Branchline/tree/bbc2d7d15aeeaab71c2c4466e1953f1a49f86756) with fixed generated consumer plans. Timings include reduction and replay. They exclude discovery and the independent audit.

| Workload | Builds per trial | vs cargo-hack | vs batched Cargo |
|---|---:|---:|---:|
| Compatible-version pairs | 896 | 17.17× | 7.20× |
| Including the itoa major migration | 1,920 | 28.81× | 12.61× |

These are median paired rates of configurations verified per CPU-hour. The large itoa case contributes 1,024 of the 1,920 builds. On bytes alone the gain over batched Cargo was 4.24×. See [all workloads](evaluation/results/linux/RESULTS.md) and [per-trial CPU times](evaluation/results/linux/summary.json). The [Apple Silicon cross-check](evaluation/results/APPLE.md) measured 21.87× and 8.99× on the primary group with separately timed controls. These rates apply to the measured plans. Whole libraries can cost considerably more.

## What sharing looks like inside rustc

The [native driver experiment](compiler/README.md) made 41 guarded reads of 29 distinct compiler owners in successful batches. All 12 repeated requests returned the same type-check and borrow-check objects within their sessions. On the incremental pass, rustc loaded three type-check results from earlier revisions. Both modes matched all 120 ordinary Cargo checks. The throughput figures above use the stable wrapper with profiling disabled.

## What is checked

- **Guarded Rust functions** share type-check work across local feature assignments and consumers. A reduced decision diagram tracks when each result applies.
- **Whole downstream libraries** run through Cargo. Branchline checks the resolved dependency edge before accepting a result. Optional `--share-features` groups requests that Cargo already makes equivalent. Macros and other unmodeled interactions take a direct path.
- **Suspected regressions** need a passing baseline and matching compiler failure in ordinary Cargo. `--attribute` tests individual edits in a disposable copy. `--audit` compares modeled verdicts with separate builds.
- **Output** includes an offline HTML explorer, `summary.md`, `report.json`, SARIF and Cargo witnesses. It separates retained, regressed, repaired, already failing and unresolved builds.

The unit of compatibility is `cargo check --lib` under the declared policy. A clean result does not establish runtime, linking, test, MSRV or ecosystem-wide compatibility. The [design notes](docs/design.md) specify the assumptions behind reuse.

## CI and contributing

The [CI workflow](.github/workflows/ci.yml) tests the engine, runs the demo and independently checks its evidence. A [composite action](action.yml) is available for other repositories. See [plan and CI instructions](docs/plans.md#ci).

```sh
cargo fmt --all -- --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
```

For a bug report, include the compiler version, the smallest plan you can share and what ordinary Cargo did. Review reports for private paths and source before posting. See [security guidance](SECURITY.md).

The embedded [DM Sans](src/web/OFL.txt) subset uses the SIL Open Font License. Original project code is licensed under [MIT](LICENSE-MIT) or [Apache 2.0](LICENSE-APACHE), at your option.
