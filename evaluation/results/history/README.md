# Published downstream evidence

The [verified run](https://github.com/nazeeh111/Branchline/actions/runs/52181425174) used [commit 6331aba](https://github.com/nazeeh111/Branchline/commit/6331aba5a28cbd537830318ee427133e99019818) and Rust 1.94.0 on Linux. The [original ZIP](https://github.com/nazeeh111/Branchline/releases/download/v0.1.0/branchline-0.1.0-history.zip), including offline report pages, has SHA-256 `a216cd01296bed221f15af0b865f65cdff9cd0febcd3952b1eafd44e8cf6c031`. The files here omit the generated HTML. The CLI can render it again.

| Consumer | Direct builds | Regressions on 0.11.7 | Regressions on 0.11.8 | One reduced project |
|---|---:|---:|---:|---|
| [protoc-gen-prost](protoc-gen-prost/summary.md) | 3 | 1 | 0 | [import](protoc-gen-prost/witnesses/0000/minimal/after/src/lib.rs) |
| [prost-reflect](prost-reflect/summary.md) | 24 | 8 | 0 | [import](prost-reflect/witnesses/0000/minimal/after/src/lib.rs) |

The first command verifies the records offline. The others fetch the upstream inputs and populate Cargo's cache from the saved locks. With `--replay` this study rebuilds every pair, every single-statement reduction and every verified source edit on a copy using ordinary Cargo. Use a trusted checkout. Start in the repository root with Bash.

```sh
python3 evaluation/history.py evaluation/results/history
python3 evaluation/fetch.py prost-types prost-reflect protoc-gen-prost
for manifest in evaluation/results/history/*/witnesses/*/{before,after}/Cargo.toml; do
  cargo fetch --locked --manifest-path "$manifest"
done
python3 evaluation/history.py evaluation/results/history --replay
```

The archived manifests use relative paths. Keep this directory in place. See [the study](../../FINDINGS.md) for scope and [the procedure](../../README.md#check-a-known-patch-regression-with-published-downstreams) for a fresh experiment.

## Why a preliminary archive was rejected

An earlier reduction of `protoc-gen-prost` enabled default features and `std` even though the original project requested neither. The failure happened on both feature sets. The older intervention tested a smaller program, so its success could not establish a repair of the full project. The revised study requires the same resolved upstream features in the reduction, tests each edit on the complete original downstream, and independently repeats that edit from saved byte ranges. The [earlier ZIP](https://github.com/nazeeh111/Branchline/releases/download/v0.1.0/branchline-0.1.0-rejected-history.zip) is preserved as an explicitly rejected control. It contributes no findings or timings to the release.
