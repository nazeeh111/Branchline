# Branchline · semver

Baseline `v1.0.16`. Each row partitions the supported feature assignments for one consumer and target.

| Candidate | Consumer | Target | Retained | Regressed | Repaired | Failing on both | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|
| v1.0.26 | d000-inherent-shadow | host | 0 | 1 | 0 | 0 | 0 |

## v1.0.26 / d000-inherent-shadow / host

- `E0061` under `true` · [1 assignments](witnesses/0000/README.md)

## Evidence

4 checks including reduction and replay. 0 independent audit checks, 0 disagreements, 0 skipped audits. Query guard IDs refer to `report.json`. The `@n` notation abbreviates long expressions.


A retained result concerns only the declared consumer, compiler environment and `cargo check --lib`. It says nothing about linking, runtime behavior or unmodeled downstream code.
