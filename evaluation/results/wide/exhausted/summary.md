# Branchline · arrayvec

Baseline `v0.7.4`. Each row partitions the supported feature assignments for one consumer and target.

| Candidate | Consumer | Target | Retained | Regressed | Repaired | Failing on both | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|
| v0.7.6 | consumer | host | 0 | 0 | 0 | 0 | 281474976710656 |

## v0.7.6 / consumer / host

- Unresolved under `true`. 0 assignments lack a confirmed paired replay.

## Evidence

0 checks including reduction and replay. 0 independent audit checks, 0 disagreements, 0 skipped audits. Query guard IDs refer to `report.json`. The `@n` notation abbreviates long expressions.

### Reasons for incomplete checks

    check budget exhausted

A retained result concerns only the declared consumer, compiler environment and `cargo check --lib`. It says nothing about linking, runtime behavior or unmodeled downstream code.
