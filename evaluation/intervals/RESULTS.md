# First failing releases

The inferred and explicit versions of each program ran on every numbered release in the study interval. The table counts the inferred version only in the failure column. A source edit is credited only after an independent replay at the adjacent boundary.

| Library | Versions | Clients | Last pass | First failure | Failing inferred | Unresolved builds | Verified edits |
|---|---:|---:|---|---|---:|---:|---:|
| [bstr](results/bstr/receipt.json) | 22 | 3 | v1.4.0 | v1.5.0 | 48 | 0 | 1 |
| [serde_bytes](results/serde_bytes/receipt.json) | 16 | 1 | v0.11.14 | v0.11.15 | 4 | 2 | 1 |
| [thin-vec](results/thin-vec/receipt.json) | 15 | 1 | v0.2.9 | v0.2.10 | 5 | 0 | 0 |
| [tinystr](results/tinystr/receipt.json) | 3 | 2 | v0.8.0 | v0.8.1 | 4 | 0 | 2 |
| [tracing-core](results/tracing-core/receipt.json) | 28 | 2 | v0.1.11 | v0.1.12 | 50 | 0 | 0 |
| [uuid](results/uuid/receipt.json) | 37 | 2 | v1.11.1 | v1.12.0 | 26 | 0 | 2 |

All 232 explicit variants that reached the consumer compiled. One inferred and one explicit build were blocked before consumer compilation. The [study notes](README.md) explain the gap, separate registry checks and limits of this result.
