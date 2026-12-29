# Four checks distinguish sixteen proposals

The [controlled family](../revisions/README.md) has a baseline and sixteen alternative implementations of a small Rust library. Each revision has 32 supported downstream configurations across two clients. Among 136 unordered pairs of revisions, 135 disagree on at least one build. The baseline and `p00` have the same recorded outcomes. Four configurations distinguish all 135 pairs, and no smaller set works.

| Collector build | First relevant change | Error on eight alternatives |
|---|---|---|
| `borrow` | Token loses Copy | E0382, use after move |
| `window` | Array length changes | E0308, mismatched types |
| `compact,metrics` | Count returns a different integer type | E0308, mismatched types |
| `compact,window,archive` | Function becomes private to the configuration | E0425, missing function |

The last build includes `window` because the support policy requires it whenever `archive` is on. The four flags defining changes in the generator vary independently. The tests give every distinct revision outcome vector its own four-bit pattern. Three binary results can encode at most eight distinct vectors.

## Check the result

[The four selected tests and every pair](suite.json) · [68 ordinary Cargo records](checks.json) · [Measurement identity](receipt.json) · [Clean Linux reproduction](https://github.com/nazeeh111/Branchline/actions/runs/52410128937)

The local run used the full, independently audited [v0.3.0 compiler trace](https://github.com/nazeeh111/Branchline/releases/download/v0.3.0/branchline-0.3.0-cache-series.zip) as input. On an Apple Silicon Mac, a separate renderer emitted 68 fresh downstream builds with Cargo wrappers disabled. Of those, 36 passed and 32 failed, matching the independent mutation model. The [Linux job](../../../.github/workflows/separation.yml) regenerated the family on Rust 1.94.0, checked all 544 assignments and repeated the 68 fresh builds. It also checked every exported plan using `--direct`. The selected cases, outcomes and count of smaller subsets agreed.

The [reference checker](../../separation.py) constructs all 32 possible columns as ordinary sets of revision pairs. It tries every subset of zero, one, two and three columns, including duplicate outcomes on different clients. None of those 5,489 subsets covers all 135 distinctions. [The independent offline checker](../../paired_checks.py) reconstructs the expected client source, feature requests, diagnostic codes and the full pair inventory. To rerun it from this checkout, use `python3 evaluation/paired_checks.py`.

To repeat the study on trusted local sources, start from the repository root.

```sh
cargo build --locked --bin branchline
python3 evaluation/revisions.py work/series --inputs-only
code=0
target/debug/branchline check work/series/plan.json --family-cache --audit \
  --max-checks 5000 --max-witnesses 256 --out work/series/analysis || code=$?
test "$code" = 1
target/debug/branchline suite work/series/analysis --plans work/selected
python3 evaluation/separation.py target/debug/branchline --study work/series \
  --report work/series/analysis --save work/series/selection --recheck-plans
```

## What the minimum means

The minimum is for **distinguishing the recorded alternatives by a known pass versus a known failure**. It does not certify a future patch, diagnose every independent cause or retain the full regression set for every revision. This is a retrospective choice of tests. The 544 original build classifications remain necessary evidence. There is no claim of an eightfold speedup in the original study.

On the [serde_bytes history](../../intervals/results/serde_bytes/check/report.json) the same procedure identifies 44 pairs with known differences, 61 with equal outcomes everywhere and 15 unresolved pairs involving 0.11.18. On the [48-flag study](../wide/README.md), the full evidence gives one discriminating configuration, `std,text`. The exhausted run gives no check and one unresolved pair.
