# Branchline 0.3.0

[Release assets](https://github.com/nazeeh111/Branchline/releases/tag/v0.3.0) · [Offline demonstration](https://github.com/nazeeh111/Branchline/releases/download/v0.3.0/branchline-0.3.0-demo.zip) · [Study identities](studies.json) · [Paired measurements](throughput.json)

## Try it without building anything

Extract the demo ZIP. Open `queries.html` for a real compiler trace. Run 2, node 296 shows a type check that rustc loaded from disk. The recorder and viewer consumers each need it for eight assignments. Follow the link to run 0 to see the earlier computation. Choose a cell, switch to the borrow check or inspect an adjacent compiler dependency. `report/report.html` shows the release verdicts and `dial/report.html` shows a tested downstream patch.

For the CLI, download the `.tar.gz` for your CPU and operating system. Linux binaries target glibc. The Arm Mac archive is `aarch64-apple-darwin`. The Intel Mac archive is `x86_64-apple-darwin`. The macOS files have GitHub build provenance and have not been notarized by Apple. Verify the file before extracting it. In the extracted folder, run the following.

```sh
export PATH="$PWD/bin:$PATH"
branchline trace evaluation/results/dependencies 2 296
branchline trace evaluation/results/dependencies --html queries.html
```

Reading a trace needs no compiler. To check your own trusted projects, install Rust with Cargo. The default wrapper works on stable. Recording native queries requires the [pinned nightly driver](../../compiler/README.md), which must be compiled for the active sysroot. The packages include its source and build script. See [the plan format](../../docs/plans.md) and the bundled `START.md`.

## What changed

- [The inference search](../../evaluation/inference/FINDINGS.md) looks for downstream type arguments that become ambiguous when a library gains an implementation. A second generated plan tests an explicit type choice where available.
- [History](../../evaluation/intervals/README.md) follows adjacent releases in the declared order. It bounds the first failure when an intervening release is unresolved. Use [frontier](../../docs/frontier.md) to compare unordered proposals.
- [Compiler queries](../../docs/query-graph.md) can be traced to consumer guards, provider calls, recorded dependencies and adjacent compiler sessions. The optional `--family-cache` lets rustc revalidate across changes to dependency features or function selections. Try `--audit` alongside it.
- The CLI accepts deeper rustdoc documents with a depth limit. [Follow-up checks](../../evaluation/holdout/INTERVENTIONS.md) distinguish individual Clone edits from necessary joint interventions.

This release remains experimental. Its unit is a library check under declared inputs. No result covers an unmodeled downstream application, runtime behavior, linking or a different compiler. Cargo can execute code during a build. Use trusted sources and inspect generated reports before sharing.

## Independent measurements

The [four-arm study](https://github.com/nazeeh111/Branchline/actions/runs/52396446123) ran 17 generated workloads three times on x86-64 Linux with Rust 1.94.0. Each arm covered 30,624 configuration verdicts including repeated trials. Every assignment was compared to the three controls. The counters below are medians of paired throughput ratios. A verdict is one selected build on one release.

| Workload | Verdicts per trial | Broken pairs | vs cargo-hack | vs batched Cargo | vs direct rustc |
|---|---:|---:|---:|---:|---:|
| Compatible releases at the original widths | 896 | 160 | 18.82× | 7.86× | 6.60× |
| Including the itoa major migration | 1,920 | 608 | 31.71× | 13.61× | 11.21× |
| Four flags | 96 | 20 | 2.54× | 1.35× | 1.21× |
| Six flags | 384 | 80 | 8.49× | 3.72× | 3.26× |
| Eight flags | 1,536 | 320 | 31.84× | 13.73× | 11.26× |
| Ten flags | 6,144 | 1,280 | 133.06× | 60.87× | 44.66× |

In the ten-flag group the direct-rustc ratio ranged from 44.58× to 46.50×. All three single-width trials at eight and ten flags exceeded 10× against all three controls. The original compatible group did not. The [previous run](../../evaluation/results/scaling/README.md) also missed 10× against direct rustc at eight flags. Runner variation makes the threshold workload-dependent. The [protocol](../../evaluation/SCALING.md) uses the default stable wrapper and leaves discovery and independent checking outside the timed interval. It does not measure whole-project throughput.

The separate [instrumented trial](https://github.com/nazeeh111/Branchline/actions/runs/52396481172) reproduced all [five cache comparisons](../../evaluation/results/cache/README.md). Each mode matched 1,560 ordinary Cargo builds. The number of successful owner type checks was unchanged at 229. Provider calls fell from 152 to 125. Of the 104 disk loads with the family cache, 43 were paired with the preceding successful batch across different resolved feature sets. The [dependency graph trial](https://github.com/nazeeh111/Branchline/actions/runs/52396464618) checked the two revision orders independently.

## Verify downloads

Compare a file to `SHA256SUMS` from the release. On macOS replace `sha256sum` with `shasum -a 256`. Use GitHub CLI for build provenance on the four binary archives and demo ZIP. The seven evidence ZIPs have separate workflow digests and record checks. From a clone with the release tag, use a fresh destination and Python 3.12 or newer.

```sh
set -eu
commit=$(git rev-parse 'v0.3.0^{commit}')
gh release download v0.3.0 --repo nazeeh111/Branchline --dir dist/v0.3.0
(
  cd dist/v0.3.0
  sha256sum --check SHA256SUMS
  for file in *.tar.gz *-demo.zip
  do
    gh attestation verify "$file" --repo nazeeh111/Branchline \
      --source-digest "$commit" --deny-self-hosted-runners \
      --signer-workflow nazeeh111/Branchline/.github/workflows/release.yml
  done
)
git worktree add --detach dist/verify-0.3.0 v0.3.0
python3 dist/verify-0.3.0/scripts/distribution.py release "$commit" dist/v0.3.0
git worktree remove dist/verify-0.3.0
```

The offline verifier reads archives without executing their contents. It checks the host binaries, compiler sources, example, hashes, provider records and every timing row. The original study archives were produced at [3303c64](https://github.com/nazeeh111/Branchline/commit/3303c64787c50adc9d8c3bb76b2ce17066968168) with the same compiler and CLI source. The [source workflows](../../.github/workflows) also regenerate the studies. Raw self-profiles may include system paths and are excluded from the archives. The selected per-owner profile events are included.

| Archive suffix | Contents |
|---|---|
| `-sweep.zip` | 51 timing records, complete per-assignment controls, reports and witnesses |
| `-graph.zip` | Pulse, 16 proposals in both orders, reachable dependency graphs and provider events |
| `-cache-{case}.zip` | One paired fixed and family cache run for each of arrayvec, bytes, once_cell-clean, Pulse and the 16-proposal series |

The [existing v0.2.0 evidence](../v0.2.0/README.md) remains available for the earlier study, published downstream projects and the 48-flag symbolic experiment.
