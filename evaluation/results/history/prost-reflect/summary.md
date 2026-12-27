# Branchline · prost-types

Baseline `v0.11.6`. Each row partitions the supported feature assignments for one consumer and target.

| Candidate | Consumer | Target | Retained | Regressed | Repaired | Failing on both | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|
| v0.11.7 | prost-reflect-0.10.2 | host | 0 | 8 | 0 | 0 | 0 |
| v0.11.8 | prost-reflect-0.10.2 | host | 8 | 0 | 0 | 0 | 0 |

## v0.11.7 / prost-reflect-0.10.2 / host

- `E0603` under `(!serde && (!derive && !text-format))` · [1 assignments](witnesses/0000/README.md)
  - Verified by intervention at src/lib.rs lines 15–15 (restore mod compiler)
- `E0603` under `(serde && (!derive && !text-format))` · [1 assignments](witnesses/0001/README.md)
  - Verified by intervention at src/lib.rs lines 15–15 (restore mod compiler)
- `E0603` under `(!serde && (derive && !text-format))` · [1 assignments](witnesses/0002/README.md)
  - Verified by intervention at src/lib.rs lines 15–15 (restore mod compiler)
- `E0603` under `(!serde && (!derive && text-format))` · [1 assignments](witnesses/0003/README.md)
  - Verified by intervention at src/lib.rs lines 15–15 (restore mod compiler)
- `E0603` under `(serde && (derive && !text-format))` · [1 assignments](witnesses/0004/README.md)
  - Verified by intervention at src/lib.rs lines 15–15 (restore mod compiler)
- `E0603` under `(serde && (!derive && text-format))` · [1 assignments](witnesses/0005/README.md)
  - Verified by intervention at src/lib.rs lines 15–15 (restore mod compiler)
- `E0603` under `(!serde && (derive && text-format))` · [1 assignments](witnesses/0006/README.md)
  - Verified by intervention at src/lib.rs lines 15–15 (restore mod compiler)
- `E0603` under `(serde && (derive && text-format))` · [1 assignments](witnesses/0007/README.md)
  - Verified by intervention at src/lib.rs lines 15–15 (restore mod compiler)

## Evidence

80 checks including reduction and replay. 0 independent audit checks, 0 disagreements, 0 skipped audits. Query guard IDs refer to `report.json`. The `@n` notation abbreviates long expressions.


A retained result concerns only the declared consumer, compiler environment and `cargo check --lib`. It says nothing about linking, runtime behavior or unmodeled downstream code.
