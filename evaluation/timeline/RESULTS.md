# First observed transitions

Each interval starts with a passing client. The next release fails with E0308. Counts include all numbered releases in the interval, including four yanked archives.

| Library | Versions | Clients | Last pass | First failure | Failed original builds | Audits |
|---|---:|---:|---|---|---:|---:|
| [bstr](results/bstr/receipt.json) | 22 | 8 | 1.8.0 | 1.9.0 | 80 / 176 | 352 |
| [indexmap](results/indexmap/receipt.json) | 27 | 2 | 2.5.0 | 2.6.0 | 26 / 54 | 108 |
| [memchr](results/memchr/receipt.json) | 20 | 3 | 2.5.0 | 2.6.0 | 36 / 60 | 120 |
| [rustc-hash](results/rustc-hash/receipt.json) | 3 | 1 | 2.0.0 | 2.1.0 | 2 / 3 | 6 |
| [slab](results/slab/receipt.json) | 9 | 1 | 0.4.4 | 0.4.5 | 7 / 9 | 18 |
| [thin-vec](results/thin-vec/receipt.json) | 15 | 1 | 0.2.9 | 0.2.10 | 5 / 15 | 30 |
| [winnow](results/winnow/receipt.json) | 15 | 1 | 0.7.1 | 0.7.2 | 13 / 15 | 30 |

All 332 uses of the direct reference passed. Each original baseline emitted the `noop_method_call` lint. [Protocol and interpretation](README.md).
