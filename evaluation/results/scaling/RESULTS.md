# Exhaustive configuration throughput

Each row uses 3 paired runs. Rates count both sides. Regression counts use pairs. Times are median child CPU seconds. Ratios are medians of paired rate ratios.

| Workload | Verdicts | Broken pairs | CPU seconds | Verdicts per CPU-hour | vs cargo-hack | vs workspace | vs rustc |
|---|---:|---:|---:|---:|---:|---:|---:|
| fixed-arrayvec | 512 | 64 | 0.621 | 2,965,929 | 32.76× | 11.40× | 10.21× |
| fixed-bytes | 256 | 64 | 1.298 | 710,168 | 9.13× | 3.69× | 3.41× |
| fixed-once_cell-clean | 128 | 32 | 0.399 | 1,155,542 | 14.69× | 5.87× | 5.50× |
| fixed-once_cell | 128 | 16 | 0.456 | 1,010,307 | 12.83× | 5.43× | 4.98× |
| fixed-itoa | 1,024 | 448 | 0.636 | 5,799,272 | 67.38× | 26.71× | 24.38× |
| arrayvec-4 | 32 | 4 | 0.631 | 182,486 | 2.68× | 1.34× | 1.29× |
| bytes-4 | 32 | 8 | 1.271 | 90,654 | 1.59× | 0.93× | 0.93× |
| once_cell-clean-4 | 32 | 8 | 0.378 | 304,960 | 4.11× | 1.79× | 1.69× |
| arrayvec-6 | 128 | 16 | 0.628 | 733,329 | 8.34× | 3.18× | 2.97× |
| bytes-6 | 128 | 32 | 1.272 | 362,394 | 4.75× | 2.08× | 1.98× |
| once_cell-clean-6 | 128 | 32 | 0.400 | 1,151,821 | 14.92× | 5.95× | 5.47× |
| arrayvec-8 | 512 | 64 | 0.641 | 2,874,668 | 31.46× | 11.12× | 9.62× |
| bytes-8 | 512 | 128 | 1.276 | 1,444,754 | 17.27× | 6.75× | 6.23× |
| once_cell-clean-8 | 512 | 128 | 0.388 | 4,745,012 | 58.07× | 23.48× | 19.83× |
| arrayvec-10 | 2,048 | 256 | 0.646 | 11,404,794 | 130.15× | 47.57× | 38.57× |
| bytes-10 | 2,048 | 512 | 1.297 | 5,686,612 | 69.89× | 28.31× | 23.65× |
| once_cell-clean-10 | 2,048 | 512 | 0.377 | 19,533,908 | 235.46× | 102.87× | 82.36× |
| compatible | 896 | 160 | 2.317 | 1,392,355 | 16.31× | 6.20× | 5.53× |
| primary | 1,920 | 608 | 2.994 | 2,308,260 | 27.87× | 10.84× | 9.77× |
| width-4 | 96 | 20 | 2.277 | 151,786 | 2.30× | 1.18× | 1.16× |
| width-6 | 384 | 80 | 2.282 | 605,751 | 7.52× | 3.09× | 2.87× |
| width-8 | 1,536 | 320 | 2.298 | 2,406,763 | 28.06× | 10.73× | 9.64× |
| width-10 | 6,144 | 1,280 | 2.332 | 9,486,382 | 114.37× | 45.70× | 37.29× |

The fixed compatible aggregate includes arrayvec, bytes and once_cell-clean. The fixed primary aggregate also includes the itoa major migration. The mixed once_cell case is separate. Each width combines only the three compatible pairs. No width is pooled with another or with the fixed trial.
