# Verified build coverage

Each trial checked every assignment. Times are median child CPU seconds over 3 trials. Each ratio is the median paired throughput ratio.

| Plan | Builds | New breaks | Branchline | hack | vs hack | workspace | vs workspace |
|---|---:|---:|---:|---:|---:|---:|---:|
| arrayvec | 512 | 64 | 0.96 | 27.39 | 28.52× | 10.64 | 11.18× |
| bytes | 256 | 64 | 1.82 | 15.04 | 8.16× | 6.65 | 3.61× |
| once_cell-clean | 128 | 32 | 0.60 | 7.43 | 12.16× | 3.22 | 5.35× |
| once_cell | 128 | 16 | 0.71 | 7.60 | 10.47× | 3.39 | 4.75× |
| itoa | 1024 | 448 | 1.07 | 57.14 | 53.54× | 25.96 | 24.08× |
| compatible | 896 | 160 | 3.39 | 49.89 | 14.63× | 20.55 | 6.06× |
| primary | 1920 | 608 | 4.44 | 107.11 | 23.98× | 46.61 | 10.45× |

The compatible subset includes arrayvec, bytes and once_cell-clean. The primary total adds the itoa major migration. The mixed once_cell control is separate. Builds count both sides of each assignment. New breaks count assignment pairs.
