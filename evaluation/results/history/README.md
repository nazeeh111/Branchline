# Published downstream Cargo evidence

The [Linux run](https://github.com/nazeeh111/Branchline/actions/runs/52161100106) used [commit 916c625](https://github.com/nazeeh111/Branchline/commit/916c625ffcc7ef18427a28a5ac972badbe8f4670) and Rust 1.94.0. The original ZIP, including offline report pages, has SHA-256 `1a27a51ac26300b2e5793dbf4643a95edc6dda3ee1b140a12ffe383ef4707465`. The files here omit the generated HTML. The CLI can render it again.

| Consumer | Direct builds | Regressions on 0.11.7 | Regressions on 0.11.8 | One reduced project |
|---|---:|---:|---:|---|
| [protoc-gen-prost](protoc-gen-prost/summary.md) | 3 | 1 | 0 | [import](protoc-gen-prost/witnesses/0000/minimal/after/src/lib.rs) |
| [prost-reflect](prost-reflect/summary.md) | 24 | 8 | 0 | [import](prost-reflect/witnesses/0000/minimal/after/src/lib.rs) |

From the repository root the first command verifies the records offline. The others fetch the upstream inputs, populate Cargo's cache from the saved locks, and independently rebuild the old and new downstreams and each reduction. Use a trusted checkout.

```sh
python3 evaluation/history.py evaluation/results/history
python3 evaluation/fetch.py prost-types prost-reflect protoc-gen-prost
for manifest in evaluation/results/history/*/witnesses/*/{before,after}/Cargo.toml; do
  cargo fetch --locked --manifest-path "$manifest"
done
python3 evaluation/history.py evaluation/results/history --replay
```

The archived manifests use relative paths. Keep this directory in place. See [the study](../../FINDINGS.md) for scope and [the procedure](../../README.md#check-a-known-patch-regression-with-published-downstreams) for a fresh experiment.
