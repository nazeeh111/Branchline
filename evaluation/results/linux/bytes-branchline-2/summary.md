# Branchline · bytes

Baseline `v1.4.0`. Each row partitions the supported feature assignments for one consumer and target.

| Candidate | Consumer | Target | Retained | Regressed | Repaired | Failing on both | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|
| v1.5.0 | consumer | host | 64 | 64 | 0 | 0 | 0 |

## v1.5.0 / consumer / host

- `E0790` under `(!std && encode)` · [32 assignments](witnesses/0000/README.md)
- `E0790` under `(std && encode)` · [32 assignments](witnesses/0001/README.md)

## Evidence

20 checks including reduction and replay. 0 independent audit checks, 0 disagreements, 0 skipped audits. Query guard IDs refer to `report.json`. The `@n` notation abbreviates long expressions.


A retained result concerns only the declared consumer, compiler environment and `cargo check --lib`. It says nothing about linking, runtime behavior or unmodeled downstream code.
