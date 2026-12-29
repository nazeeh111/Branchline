# Exhaustive configuration throughput

Each row uses 3 paired runs. Rates count both sides. Regression counts use pairs. Times are median child CPU seconds. Ratios are medians of paired rate ratios.

| Workload | Verdicts | Broken pairs | CPU seconds | Verdicts per CPU-hour | vs cargo-hack | vs workspace | vs rustc |
|---|---:|---:|---:|---:|---:|---:|---:|
| fixed-arrayvec | 512 | 64 | 0.848 | 2,172,360 | 34.77× | 13.76× | 11.11× |
| fixed-bytes | 256 | 64 | 1.720 | 535,772 | 9.42× | 4.24× | 3.67× |
| fixed-once_cell-clean | 128 | 32 | 0.522 | 882,446 | 15.39× | 6.73× | 5.90× |
| fixed-once_cell | 128 | 16 | 0.621 | 742,456 | 13.28× | 6.02× | 5.33× |
| fixed-itoa | 1,024 | 448 | 0.874 | 4,216,860 | 72.89× | 32.98× | 26.19× |
| arrayvec-4 | 32 | 4 | 0.851 | 135,294 | 2.77× | 1.40× | 1.31× |
| bytes-4 | 32 | 8 | 1.739 | 66,243 | 1.66× | 0.98× | 0.94× |
| once_cell-clean-4 | 32 | 8 | 0.516 | 223,083 | 4.36× | 2.00× | 1.83× |
| arrayvec-6 | 128 | 16 | 0.865 | 532,438 | 9.02× | 3.73× | 3.22× |
| bytes-6 | 128 | 32 | 1.772 | 260,083 | 4.98× | 2.37× | 2.11× |
| once_cell-clean-6 | 128 | 32 | 0.517 | 891,215 | 15.64× | 6.82× | 6.04× |
| arrayvec-8 | 512 | 64 | 0.869 | 2,119,944 | 34.61× | 13.72× | 11.23× |
| bytes-8 | 512 | 128 | 1.723 | 1,069,563 | 18.52× | 8.08× | 6.85× |
| once_cell-clean-8 | 512 | 128 | 0.516 | 3,573,194 | 61.73× | 27.58× | 22.76× |
| arrayvec-10 | 2,048 | 256 | 0.865 | 8,526,721 | 139.81× | 59.12× | 42.51× |
| bytes-10 | 2,048 | 512 | 1.718 | 4,291,554 | 74.83× | 34.76× | 26.41× |
| once_cell-clean-10 | 2,048 | 512 | 0.517 | 14,264,763 | 246.88× | 124.53× | 90.09× |
| compatible | 896 | 160 | 3.091 | 1,043,614 | 17.36× | 7.30× | 6.08× |
| primary | 1,920 | 608 | 3.961 | 1,745,073 | 29.46× | 12.93× | 10.51× |
| width-4 | 96 | 20 | 3.103 | 111,360 | 2.42× | 1.27× | 1.19× |
| width-6 | 384 | 80 | 3.154 | 438,267 | 7.85× | 3.47× | 3.06× |
| width-8 | 1,536 | 320 | 3.100 | 1,783,468 | 30.04× | 12.90× | 10.70× |
| width-10 | 6,144 | 1,280 | 3.141 | 7,042,423 | 122.85× | 55.88× | 41.42× |

The fixed compatible aggregate includes arrayvec, bytes and once_cell-clean. The fixed primary aggregate also includes the itoa major migration. The mixed once_cell case is separate. Each width combines only the three compatible pairs. No width is pooled with another or with the fixed trial.
