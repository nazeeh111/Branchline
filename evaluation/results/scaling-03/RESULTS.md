# Exhaustive configuration throughput

Each row uses 3 paired runs. Rates count both sides. Regression counts use pairs. Times are median child CPU seconds. Ratios are medians of paired rate ratios.

| Workload | Verdicts | Broken pairs | CPU seconds | Verdicts per CPU-hour | vs cargo-hack | vs workspace | vs rustc |
|---|---:|---:|---:|---:|---:|---:|---:|
| fixed-arrayvec | 512 | 64 | 0.658 | 2,802,349 | 38.19× | 14.70× | 11.66× |
| fixed-bytes | 256 | 64 | 1.353 | 681,380 | 10.34× | 4.52× | 3.98× |
| fixed-once_cell-clean | 128 | 32 | 0.425 | 1,083,560 | 16.00× | 7.34× | 6.19× |
| fixed-once_cell | 128 | 16 | 0.516 | 892,971 | 12.55× | 5.82× | 4.83× |
| fixed-itoa | 1,024 | 448 | 0.750 | 4,912,652 | 73.33× | 32.20× | 26.51× |
| arrayvec-4 | 32 | 4 | 0.617 | 186,607 | 2.89× | 1.52× | 1.37× |
| bytes-4 | 32 | 8 | 1.234 | 93,355 | 1.71× | 0.98× | 0.93× |
| once_cell-clean-4 | 32 | 8 | 0.396 | 291,228 | 4.65× | 2.07× | 1.86× |
| arrayvec-6 | 128 | 16 | 0.638 | 722,457 | 9.58× | 3.91× | 3.39× |
| bytes-6 | 128 | 32 | 1.204 | 382,571 | 5.51× | 2.59× | 2.25× |
| once_cell-clean-6 | 128 | 32 | 0.400 | 1,152,006 | 16.00× | 6.90× | 6.19× |
| arrayvec-8 | 512 | 64 | 0.629 | 2,932,160 | 36.09× | 14.48× | 12.00× |
| bytes-8 | 512 | 128 | 1.288 | 1,431,201 | 19.75× | 8.65× | 7.33× |
| once_cell-clean-8 | 512 | 128 | 0.406 | 4,542,396 | 62.43× | 27.41× | 23.27× |
| arrayvec-10 | 2,048 | 256 | 0.630 | 11,699,941 | 149.92× | 65.52× | 46.07× |
| bytes-10 | 2,048 | 512 | 1.291 | 5,709,878 | 81.27× | 37.44× | 28.75× |
| once_cell-clean-10 | 2,048 | 512 | 0.403 | 18,295,969 | 259.35× | 127.69× | 91.60× |
| compatible | 896 | 160 | 2.445 | 1,319,199 | 18.82× | 7.86× | 6.60× |
| primary | 1,920 | 608 | 3.203 | 2,158,064 | 31.71× | 13.61× | 11.21× |
| width-4 | 96 | 20 | 2.242 | 154,145 | 2.54× | 1.35× | 1.21× |
| width-6 | 384 | 80 | 2.242 | 616,509 | 8.49× | 3.72× | 3.26× |
| width-8 | 1,536 | 320 | 2.305 | 2,398,691 | 31.84× | 13.73× | 11.26× |
| width-10 | 6,144 | 1,280 | 2.320 | 9,534,027 | 133.06× | 60.87× | 44.66× |

The fixed compatible aggregate includes arrayvec, bytes and once_cell-clean. The fixed primary aggregate also includes the itoa major migration. The mixed once_cell case is separate. Each width combines only the three compatible pairs. No width is pooled with another or with the fixed trial.
