# Branchline · pulse-demo

Baseline `published`. Each row partitions the supported feature assignments for one consumer and target.

| Candidate | Consumer | Target | Retained | Regressed | Repaired | Failing on both | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|
| narrow | recorder | host | 21 | 3 | 0 | 0 | 0 |
| narrow | viewer | host | 16 | 0 | 0 | 0 | 0 |
| preserve | recorder | host | 24 | 0 | 0 | 0 | 0 |
| preserve | viewer | host | 16 | 0 | 0 | 0 | 0 |

## narrow / recorder / host

- `E0308` under `(compact && (metrics && ((archive && (live && !debug)) || (!archive && !debug))))` · [3 assignments](witnesses/0000/README.md)

## Evidence

134 checks including reduction and replay. 120 independent audit checks, 0 disagreements, 0 skipped audits. Query guard IDs refer to `report.json`. The `@n` notation abbreviates long expressions.


A retained result concerns only the declared consumer, compiler environment and `cargo check --lib`. It says nothing about linking, runtime behavior or unmodeled downstream code.
