# Branchline · pulse-demo

Baseline `published`. Each row partitions the supported feature assignments for one consumer and target.

| Candidate | Consumer | Target | Retained | Regressed | Repaired | Failing on both | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|
| narrow | recorder | host | 8 | 0 | 0 | 0 | 0 |
| narrow | panel | host | 4 | 0 | 0 | 0 | 0 |
| preserve | recorder | host | 8 | 0 | 0 | 0 | 0 |
| preserve | panel | host | 4 | 0 | 0 | 0 | 0 |

## narrow / recorder / host

Among retained assignments, 4 had comparable method results and 4 had none. 2 showed a change in result category. Both original builds passed.

- `slot` changed from `u16` to `u8` under `(compact && metrics)`.
  - [Generated client](witnesses/observed-0000/README.md) requires the earlier category. Its candidate failed with `E0308`.

## narrow / panel / host

Among retained assignments, 4 had comparable method results and 0 had none. 2 showed a change in result category. Both original builds passed.

- `slot` changed from `u16` to `u8` under `(compact && live)`.
  - [Generated client](witnesses/observed-0001/README.md) requires the earlier category. Its candidate failed with `E0308`.

## preserve / recorder / host

Among retained assignments, 4 had comparable method results and 4 had none. 0 showed a change in result category. Both original builds passed.


## preserve / panel / host

Among retained assignments, 4 had comparable method results and 0 had none. 0 showed a change in result category. Both original builds passed.


## Evidence

46 checks including reduction and replay. 36 independent audit checks, 0 disagreements, 0 skipped audits. Query guard IDs refer to `report.json`. The `@n` notation abbreviates long expressions.


A retained result concerns only the declared consumer, compiler environment and `cargo check --lib`. It says nothing about linking, runtime behavior or unmodeled downstream code.
