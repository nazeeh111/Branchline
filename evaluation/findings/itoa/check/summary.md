# Branchline · itoa

Baseline `v0.4.8`. Each row partitions the supported feature assignments for one consumer and target.

| Candidate | Consumer | Target | Retained | Regressed | Repaired | Failing on both | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|
| v1.0.1 | d000-copy-removed | host | 0 | 1 | 0 | 0 | 0 |
| v1.0.1 | d001-export-removed | host | 0 | 1 | 0 | 0 | 0 |
| v1.0.1 | d002-export-removed | host | 0 | 1 | 0 | 0 | 0 |

## v1.0.1 / d000-copy-removed / host

- `E0382` under `true` · [1 assignments](witnesses/0000/README.md)

## v1.0.1 / d001-export-removed / host

- `E0432` under `true` · [1 assignments](witnesses/0001/README.md)

## v1.0.1 / d002-export-removed / host

- `E0432` under `true` · [1 assignments](witnesses/0002/README.md)

## Evidence

18 checks including reduction and replay. 6 independent audit checks, 0 disagreements, 0 skipped audits. Query guard IDs refer to `report.json`. The `@n` notation abbreviates long expressions.


A retained result concerns only the declared consumer, compiler environment and `cargo check --lib`. It says nothing about linking, runtime behavior or unmodeled downstream code.
