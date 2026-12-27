# Reading a family of 16 proposed revisions

The [native experiment](https://github.com/nazeeh111/Branchline/actions/runs/52185222674) starts with a working Rust package and creates the sixteen ways to apply four edits. Each revision also changes the body of a type-stable function. The edits affect the type of a counter, a token’s `Copy` implementation, the length of an encoded array and the availability of an old function. Some changes apply only when `compact` is active. These are generated source variants. They test the mechanics needed to review a set of patches without making a claim about any AI model.

The [plan](plan.json) allows 24 configurations of a collector and eight of a viewer. With one baseline and 16 candidates the family contains 544 builds. The baseline contributes 32 of these and is compared with each of the 16 alternatives. Both modes found exactly 246 regressions and 266 retained builds in the resulting 512 comparisons. The incremental run checked all 544 builds again with ordinary Cargo. No outcome differed.

| In successful batches | Fresh state | Incremental |
|---|---:|---:|
| Reads requested by consumers | 216 | 216 |
| Distinct Rust function owners, summed across batches | 130 | 130 |
| Repeated reads returning the same objects | 86 | 86 |
| Type-check provider calls | 130 | 56 |
| Type-check results loaded by rustc | 0 | 74 |

These are compiler events. They do not measure speedup. A provider computes a result. A load recovers a result from earlier incremental state after rustc validates it. See the [measurement procedure](../../../compiler/README.md), [summaries](summary.json) and [candidate comparisons](frontier.json).

For example, `p01` and `p04` both break ten configurations. The first affects the counter under `compact`, and the other changes encoding with `compact` off. Neither regression set is a subset of the other. The `frontier` command correctly leaves them unordered. The independent [test program](../../revisions.py) computes the exact broken sets from the four edits and checks every pair of candidates, including the example assignment returned for each strict improvement.

One pilot client assigned a field to a wildcard after moving a value. Rust does not need to read that field, so removing `Copy` did not produce the predicted failure. The [corrected experiment](https://github.com/nazeeh111/Branchline/commit/328c071b4d1c5c42c600b18a188d0b291bfcbc86) calls `wrapping_add` on the field to force a read. The expected sets remained the same.

## Rebuild on Linux

From the repository root with rustup and Python 3.12 or newer, run the following.

```sh
export RUSTUP_TOOLCHAIN=nightly-2026-03-05
export CARGO_INCREMENTAL=0
rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal --component rustc-dev --component llvm-tools-preview
bash compiler/build.sh
cargo build --locked --release --bin branchline
python3 evaluation/revisions.py work/series --binary target/release/branchline --driver target/branchline-driver
target/release/branchline frontier work/series/incremental
```

For a smaller demonstration on stable Rust, use `python3 evaluation/revisions.py work/mini --inputs-only` and run `branchline check work/mini/plan.json --out work/mini/result`. The expected exit status is 1.

To verify the [recorded experiment](https://github.com/nazeeh111/Branchline/releases/download/v0.1.0/branchline-0.1.0-revisions.zip) without compiling anything, verify SHA-256 `e6a6ffd56fcb8def7117f64bc1e528a14955e511a6b6d147389e25d2dba8a94e`, unpack it in an empty directory and pass the directory to `python3 evaluation/revisions.py`. The ZIP contains the generated packages, reports, decoded events, candidate comparisons and Cargo witnesses. Raw self-profiles stay on the build machine.
