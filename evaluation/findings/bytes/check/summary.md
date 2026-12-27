# Branchline · bytes

Baseline `v1.4.0`. Each row partitions the supported feature assignments for one consumer and target.

| Candidate | Consumer | Target | Retained | Regressed | Repaired | Failing on both | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|
| v1.5.0 | d000-slice-impl-inference | host | 0 | 1 | 0 | 0 | 0 |
| v1.5.0 | d001-slice-impl-inference | host | 0 | 1 | 0 | 0 | 0 |

## v1.5.0 / d000-slice-impl-inference / host

- `E0790` under `true` · [1 assignments](witnesses/0000/README.md)
  - Verified by intervention at src/buf/buf_mut.rs lines 1422–1455 (remove impl BufMut for & mut [core :: mem :: MaybeUninit < u8 >])

## v1.5.0 / d001-slice-impl-inference / host

- `E0790` under `true` · [1 assignments](witnesses/0001/README.md)
  - Verified by intervention at src/buf/buf_mut.rs lines 1422–1455 (remove impl BufMut for & mut [core :: mem :: MaybeUninit < u8 >])

## Evidence

26 checks including reduction and replay. 4 independent audit checks, 0 disagreements, 0 skipped audits. Query guard IDs refer to `report.json`. The `@n` notation abbreviates long expressions.


A retained result concerns only the declared consumer, compiler environment and `cargo check --lib`. It says nothing about linking, runtime behavior or unmodeled downstream code.
