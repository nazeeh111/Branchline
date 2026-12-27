# Branchline · once_cell

Baseline `v1.20.2`. Each row partitions the supported feature assignments for one consumer and target.

| Candidate | Consumer | Target | Retained | Regressed | Repaired | Failing on both | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|
| v1.21.0 | consumer | host | 16 | 16 | 0 | 32 | 0 |

## v1.21.0 / consumer / host

- `E0308` under `(alias && !synchronous)` · [16 assignments](witnesses/0000/README.md)

## Evidence

10 checks including reduction and replay. 0 independent audit checks, 0 disagreements, 0 skipped audits. Query guard IDs refer to `report.json`. The `@n` notation abbreviates long expressions.


A retained result concerns only the declared consumer, compiler environment and `cargo check --lib`. It says nothing about linking, runtime behavior or unmodeled downstream code.
