# Verified build coverage

Each trial checked every assignment. Times are median child CPU seconds over 3 trials. Each ratio is the median paired throughput ratio.

| Plan | Builds | New breaks | Branchline | hack | vs hack | workspace | vs workspace |
|---|---:|---:|---:|---:|---:|---:|---:|
| arrayvec | 512 | 64 | 0.77 | 26.24 | 33.95× | 10.54 | 13.64× |
| bytes | 256 | 64 | 1.54 | 14.63 | 9.42× | 6.53 | 4.24× |
| once_cell-clean | 128 | 32 | 0.49 | 7.18 | 14.82× | 3.18 | 6.50× |
| once_cell | 128 | 16 | 0.58 | 7.36 | 12.74× | 3.34 | 5.79× |
| itoa | 1024 | 448 | 0.84 | 57.08 | 67.79× | 25.85 | 30.57× |
| compatible | 896 | 160 | 2.80 | 47.99 | 17.17× | 20.18 | 7.20× |
| primary | 1920 | 608 | 3.64 | 104.94 | 28.81× | 46.36 | 12.61× |

The compatible subset includes arrayvec, bytes and once_cell-clean. The primary total adds the itoa major migration. The mixed once_cell control is separate. Builds count both sides of each assignment. New breaks count assignment pairs.
