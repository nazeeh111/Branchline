# Branchline · itoa

Baseline `v0.4.8`. Each row partitions the supported feature assignments for one consumer and target.

| Candidate | Consumer | Target | Retained | Regressed | Repaired | Failing on both | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|
| v1.0.1 | serde_json-1.0.39 | host | 0 | 2 | 0 | 0 | 0 |
| v1.0.1 | serde_json-1.0.72 | host | 2 | 0 | 0 | 0 | 0 |

## v1.0.1 / serde_json-1.0.39 / host

- `E0425` under `!raw_value` · [1 assignments](witnesses/0000/README.md)
- `E0425` under `raw_value` · [1 assignments](witnesses/0001/README.md)

## Evidence

16 checks including reduction and replay. 0 independent audit checks, 0 disagreements, 0 skipped audits. Query guard IDs refer to `report.json`. The `@n` notation abbreviates long expressions.


A retained result concerns only the declared consumer, compiler environment and `cargo check --lib`. It says nothing about linking, runtime behavior or unmodeled downstream code.
