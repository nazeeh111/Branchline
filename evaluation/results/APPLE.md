# Apple Silicon cross-check

The release-profile binary used the engine at [c4ccf55](https://github.com/nazeeh111/Branchline/tree/c4ccf5583f74daa4a659fe9ef541aa86b912766c). The compiler was rustc 1.100.0-nightly on macOS ARM64. The three methods ran separately on a loaded host. Treat these as a hardware cross-check. The [primary Linux trial](linux/RESULTS.md) rotated the methods together.

Every assignment matched both controls. Times are median child CPU seconds across three fresh target directories. Aggregate totals sum the medians of the individual plans. Ratios divide the control time by Branchline time for equal coverage. The compatible group covers arrayvec, bytes and once_cell-clean. Primary adds the itoa major migration. The mixed once_cell control is separate.

| Plan | Builds | Branchline | cargo-hack | Batched Cargo | vs cargo-hack | vs batched |
|---|---:|---:|---:|---:|---:|---:|
| arrayvec | 512 | 3.93 | 102.26 | 38.12 | 26.03× | 9.70× |
| bytes | 256 | 7.67 | 54.45 | 22.89 | 7.10× | 2.98× |
| once_cell-clean | 128 | 2.43 | 26.44 | 12.24 | 10.89× | 5.04× |
| once_cell | 128 | 2.69 | 29.11 | 13.50 | 10.82× | 5.02× |
| itoa | 1,024 | 3.66 | 203.65 | 85.83 | 55.61× | 23.44× |
| compatible | 896 | 14.03 | 183.15 | 73.24 | 13.06× | 5.22× |
| primary | 1,920 | 17.69 | 386.80 | 159.08 | 21.87× | 8.99× |

All included runs set CARGO_INCREMENTAL=0. For cargo-hack, use trials 1–3 for itoa and 2–4 elsewhere. The four earlier cargo-hack pilots used incremental compilation. They agreed on outcomes and are excluded from timings. Recompute with `python3 evaluation/apple.py`. The local build used the pinned crate sources with an offline registry replacement. The recorded binary SHA-256 is `673a75a62b8aa208bd7a01daf9795d1bf14a2f5e39568922153d50ac411e846b`.
