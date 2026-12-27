# Branchline · arrayvec

Baseline `v0.7.4`. Each row partitions the supported feature assignments for one consumer and target.

| Candidate | Consumer | Target | Retained | Regressed | Repaired | Failing on both | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|
| v0.7.6 | d000-as-ref-inference | host | 0 | 1 | 0 | 0 | 0 |

## v0.7.6 / d000-as-ref-inference / host

- `E0282` under `std` · [1 assignments](witnesses/0000/README.md)
  - Verified by intervention at src/array_string.rs lines 506–511 (remove impl AsRef < Path > for ArrayString < CAP >)

## Evidence

9 checks including reduction and replay. 2 independent audit checks, 0 disagreements, 0 skipped audits. Query guard IDs refer to `report.json`. The `@n` notation abbreviates long expressions.


A retained result concerns only the declared consumer, compiler environment and `cargo check --lib`. It says nothing about linking, runtime behavior or unmodeled downstream code.
