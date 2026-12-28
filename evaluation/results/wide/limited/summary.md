# Branchline · arrayvec

Baseline `v0.7.4`. Each row partitions the supported feature assignments for one consumer and target.

| Candidate | Consumer | Target | Retained | Regressed | Repaired | Failing on both | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|
| v0.7.6 | consumer | host | 140737488355328 | 0 | 0 | 0 | 140737488355328 |

## v0.7.6 / consumer / host

- Unresolved under `std`. 0 assignments lack a confirmed paired replay.

## Evidence

2 checks including reduction and replay. 0 independent audit checks, 0 disagreements, 0 skipped audits. Query guard IDs refer to `report.json`. The `@n` notation abbreviates long expressions.

### Reasons for incomplete checks

    dependency context limit reached

A retained result concerns only the declared consumer, compiler environment and `cargo check --lib`. It says nothing about linking, runtime behavior or unmodeled downstream code.
