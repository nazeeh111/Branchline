# Branchline · itoa

Baseline `v0.4.8`. Each row partitions the supported feature assignments for one consumer and target.

| Candidate | Consumer | Target | Retained | Regressed | Repaired | Failing on both | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|
| v1.0.1 | consumer | host | 64 | 448 | 0 | 0 | 0 |

## v1.0.1 / consumer / host

- `E0425` under `stream` · [256 assignments](witnesses/0000/README.md)
- `E0425` under `formatter` · [256 assignments](witnesses/0001/README.md)
- `E0382` under `copy` · [256 assignments](witnesses/0002/README.md)

## Evidence

17 checks including reduction and replay. 0 independent audit checks, 0 disagreements, 0 skipped audits. Query guard IDs refer to `report.json`. The `@n` notation abbreviates long expressions.


A retained result concerns only the declared consumer, compiler environment and `cargo check --lib`. It says nothing about linking, runtime behavior or unmodeled downstream code.
