# Seeing an inference change before a client breaks

[The run](https://github.com/nazeeh111/Branchline/actions/runs/52270821397) tested [revision 38bcce2](https://github.com/nazeeh111/Branchline/tree/38bcce21110d497170a721a0a133ee6af7064ba0) with the optional pinned driver. All original clients compiled. The [six receipts](summary.json) record two plans under fresh, incremental and zero-witness settings. Each mode separately audited all 44 original builds. The original verdicts and coverage counts exclude every extra type experiment.

## An unchanged call to Clone

The [once_cell client](../../plans/once_cell-observed.json) leaves the result of `value.clone()` unconstrained. In 1.20.2 rustc selects `Clone::clone` on a reference and produces a reference. In 1.21.0 a new implementation on `OnceBox` lets it clone the value instead. Both resolution lists in the receipt contain only `std::clone::Clone::clone`. The runner checks these labels against the two original type-check tables. The result changes from a reference to an algebraic data type, recorded as `ref` and `adt`.

With `alias` enabled, both settings of `inspect` show this change. With `inspect` alone, the tracked calls have unchanged categories. With both flags off, the client has no comparable calls. Both versions pass all four configurations. A generated probe places the old requirement around the original call.

```rust
let _ = |value: &api::race::OnceBox<u32>| {
    let _alias = ::core::convert::identity::<&_>(value.clone());
};
```

This extra program passes on the old version and fails with `E0308` on the new one. [The earlier discovery experiment](../../FINDINGS.md) reaches the same case from a new trait implementation. The type observer starts with an expression that still builds and uses the compiler’s inferred result.

## One compiler answer with different client conditions

[The Pulse plan](../../../examples/pulse/observed.json) places the same query behind two policies. The candidate narrows `slot()` on compact builds. The driver sees `u16` become `u8` under `compact && metrics` for the recorder and `compact && live` for the panel. The preserving revision has no such change.

| Candidate and client | Retained | At least one comparable call | Changed category | No comparable call |
|---|---:|---:|---:|---:|
| narrow, recorder | 8 | 4 | 2 | 4 |
| narrow, panel | 4 | 4 | 2 | 0 |
| preserve, recorder | 8 | 4 | 0 | 4 |
| preserve, panel | 4 | 4 | 0 | 0 |
| once_cell 1.21.0, consumer | 4 | 3 | 2 | 1 |

A change in the table belongs to the original assignment. A failing extra program is tested at one minimum assignment per recorded change. The reports keep these propositions separate. Setting `--max-witnesses 0` suppresses the extra programs and retains the observed conditions. The independent checker rejects omitted changes, altered categories, incorrect conditions and modified type requirements.

## Run locally

Follow the [driver instructions](../../../compiler/README.md) to build the extension and CLI with `nightly-2026-03-05`. From the repository root use the following commands.

```sh
export RUSTUP_TOOLCHAIN=nightly-2026-03-05 CARGO_INCREMENTAL=0
python3 evaluation/fetch.py once_cell
python3 evaluation/observed_cases.py work/observations --binary target/debug/branchline --driver target/branchline-driver
target/debug/branchline explain work/observations/once_cell-fresh v1.21.0 consumer host alias
python3 evaluation/observed_cases.py work/observations
```

The last command independently reconstructs conditions and validates the generated clients’ evidence. Use `python3 evaluation/verify.py work/observations/once_cell-fresh --replay` to recompile a trusted saved example. Elapsed times change raw report hashes. Only comparable, successful, isolated method calls are eligible. Unobserved calls, other expressions, changes within a category and runtime behavior are outside the analysis.
