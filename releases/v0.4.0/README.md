# Branchline 0.4.0

[Release](https://github.com/nazeeh111/Branchline/releases/tag/v0.4.0) · [Demo](https://github.com/nazeeh111/Branchline/releases/download/v0.4.0/branchline-0.4.0-demo.zip) · [Study provenance](studies.json) · [Generated comparisons](throughput.json) · [Whole libraries](projects.json)

## Open the examples offline

Extract the demo ZIP with its directory structure intact. No tools are required to read the HTML reports.

| Open | Inspect |
|---|---|
| `report/report.html` | A slot type change breaks three supported configurations of the recorder |
| `queries.html` | A type check loaded from an earlier compiler session, with the consumer conditions on its dependencies |
| `typed/queries.html` | Two observed type-check results of the same method expression |
| `typed/report.html` | All original builds pass, and two extra clients demonstrate the changed type |
| `selected/suite.json` | The single test needed to distinguish the two outcomes in this example |
| `dial/report.html` | A failing method lookup with a downstream patch verified on both releases |

## Install the CLI and driver

Choose the `.tar.gz` for Linux with glibc 2.39 or later, or for macOS, and match your processor. Both Linux CLI binaries and their driver launchers reference `GLIBC_2.39`. Check with `getconf GNU_LIBC_VERSION`. For an older host, build from the tag with `cargo build --release --locked --bins` and follow the [local driver instructions](../../compiler/README.md). `aarch64` is Arm64 and `x86_64` is the Intel or AMD architecture. The macOS packages have GitHub build provenance but no Apple notarization. Verify the archive before extracting it. Keep `bin` and `libexec` together. From its top-level directory, run the following.

```sh
export PATH="$PWD/bin:$PATH"
branchline --version
branchline trace evaluation/results/dependencies 2 296
cargo branchline check examples/pulse/plan.json --out first
```

The last command needs Rust and Cargo. Exit 1 is the expected regression. Inspect `first/report.html` and run `branchline suite first --plans selected`. For your own trusted projects, start with [the plan guide](../../docs/plans.md). Cargo can execute build scripts and procedural macros.

To collect native results, install only the pinned runtime and use the bundled driver.

```sh
rustup toolchain install nightly-2026-03-05 --profile minimal
(
  export RUSTUP_TOOLCHAIN=nightly-2026-03-05
  branchline check examples/pulse/observed.json --out typed --audit \
    --driver bin/branchline-driver --trace-queries --observe-types --family-cache
)
branchline values typed 0
branchline trace typed 0 --html observed.html
```

The [relocation test](https://github.com/nazeeh111/Branchline/actions/runs/52423823816) built the extension on both architectures of each OS and moved the binaries. The [package validation](https://github.com/nazeeh111/Branchline/actions/runs/52425807142) repeated the exercise from each extracted archive against a second, minimal toolchain. The launcher rejects an unexpected compiler version or host. Only source builds of the driver need the [compiler development components](../../compiler/README.md). The experiment checks these exact toolchains. Other operating systems and toolchains can differ.

## New evidence

- [Guarded results](../../evaluation/results/query-values/README.md) record what the compiler actually returned on successful generated items. A controlled literal edit changed the computation while retaining the type-check result fingerprint. A type edit changed the answer for the same query key. A failed analysis had no positive receipt. The [replication](https://github.com/nazeeh111/Branchline/actions/runs/52425342470) reproduced the earlier counts and value tables. Fingerprints are evidence within these compiler runs. Comparing them cannot certify semantic equivalence.
- [Distinguishing tests](../../evaluation/results/separation/README.md) compare a known pass and failure for one build across revisions. [Four tests covered every observable distinction](https://github.com/nazeeh111/Branchline/actions/runs/52425350461) between 17 alternatives. None of 5,489 smaller sets could do so. The suite requires the original observations and provides no guarantee for a future unseen proposal.
- [Attribution](../../evaluation/intervals/impl-sets/README.md) now tests a set of related implementations together, then adds them back individually where possible. [Six single edits and five groups](https://github.com/nazeeh111/Branchline/actions/runs/52425358675) explain the eleven tested inference examples under controlled changes. Ten individual restorations reproduced errors. A successful edit shows sufficiency for the observed example. It need not be unique.

## Independent measurements

The two studies use different workloads. A ratio above one favors Branchline. Each value is a median of three paired ratios of verdicts per child CPU-hour for the same coverage. The numerator is held fixed within each comparison, so the ratio is the control's CPU time divided by Branchline's. Both studies use Rust 1.94.0 on x86-64 Linux. They measure the stable wrapper with its normal analysis and witness work. Archive preparation, discovery and independent checks are outside the timer.

### Whole downstream libraries

The [full run](https://github.com/nazeeh111/Branchline/actions/runs/52429958455) used the [unmodified clients and pinned inputs](../../evaluation/projects/README.md). Cargo resolved each request before timing to supply a strong control that only compiles distinct groups. Branchline receives no precomputed partition. An effective build counts the resolved client and API feature sets within one workload and dependency revision. Two workloads use the same syn version.

| Library and flags | Requests | Effective | Checks by Branchline | vs cargo-hack | vs grouped Cargo |
|---|---:|---:|---:|---:|---:|
| syn, defaults on | 256 | 8 | 8 | 2.36× | 0.93× |
| syn, defaults off | 32 | 32 | 32 | 0.86× | 0.85× |
| serde_json | 32 | 16 | 16 | 0.97× | 0.89× |
| prost-reflect | 24 | 24 | 56 | 0.73× | 0.73× |

Each arm covered 344 requests per trial and 1,032 including repeats. The four cases contained 80 effective builds per trial. With syn defaults on, 256 requests reduced to eight builds and Branchline reached 2.36× cargo-hack’s throughput. Grouped Cargo was faster in all four workloads. The prost-reflect controls and Branchline each gave zero, eight and zero failures in version order. The only error code was E0603. The full pipeline performed 56 Cargo checks for 24 representatives. The controls and Branchline also differ in lock preparation, resolution and reporting, so this experiment does not isolate the cost of witness generation.

The [first measurement](projects-initial.json) used [the same compiler](https://github.com/nazeeh111/Branchline/actions/runs/52425332571). It identified failures by schedule order and error code. Following review we reran the entire study with verbose Cargo output in all arms to bind each failed client to the actual compiler flags and selected metadata file. The later run also rejects a wrong recovery history even if the total failure count stays the same. The table uses the later protocol. The earlier timings remain available to show the effect of changing the collection protocol and runner.

### Generated downstream programs

The [scaling comparison](https://github.com/nazeeh111/Branchline/actions/runs/52425325174) used 17 workloads and 51 paired timings for 30,624 verdicts per arm including repeated trials. The [protocol](../../evaluation/SCALING.md) compares every mask to cargo-hack, a two-job workspace and direct rustc reusing Cargo-prepared metadata. One verdict is one requested build at one revision. One regression concerns a pair.

| Generated workload | Verdicts per trial | Broken pairs | vs cargo-hack | vs batched Cargo | vs direct rustc |
|---|---:|---:|---:|---:|---:|
| Original compatible pairs | 896 | 160 | 17.36× | 7.30× | 6.08× |
| Including the itoa major migration | 1,920 | 608 | 29.46× | 12.93× | 10.51× |
| 4 flags per compatible pair | 96 | 20 | 2.42× | 1.27× | 1.19× |
| 6 flags | 384 | 80 | 7.85× | 3.47× | 3.06× |
| 8 flags | 1,536 | 320 | 30.04× | 12.90× | 10.70× |
| 10 flags | 6,144 | 1,280 | 122.85× | 55.88× | 41.42× |

At ten flags every trial exceeded 10× against each control. The ratio against direct rustc ranged from 41.22× to 42.20×. The original compatible widths reached 6.08× by that comparison. The clients in this experiment share isolated guarded bodies. Do not apply these rates to complete library builds. Compare [0.3.0](../v0.3.0/README.md#independent-measurements) and [0.2.0](../v0.2.0/README.md#raw-evidence) for earlier trials.

## Verify downloads

Use GitHub CLI to check provenance on the four binary bundles and demo, then Python 3.12 or newer to verify the experiment archives. In a clone, use a fresh folder and the verifier from this tag. On macOS replace `sha256sum --check` with `shasum -a 256 -c`.

```sh
set -eu
commit=$(git rev-parse 'v0.4.0^{commit}')
gh release download v0.4.0 --repo nazeeh111/Branchline --dir dist/v0.4.0
(
  cd dist/v0.4.0
  sha256sum --check SHA256SUMS
  for file in *.tar.gz *-demo.zip
  do
    gh attestation verify "$file" --repo nazeeh111/Branchline \
      --source-digest "$commit" --deny-self-hosted-runners \
      --signer-workflow nazeeh111/Branchline/.github/workflows/release.yml
  done
)
git worktree add --detach dist/verify-0.4.0 v0.4.0
python3 dist/verify-0.4.0/scripts/distribution.py release "$commit" dist/v0.4.0
git worktree remove dist/verify-0.4.0
```

The offline verifier never executes code from downloaded archives. It checks architecture headers and embedded sources, reconstructs all reported workloads and checks the published summaries. The 13 research ZIPs come from the source runs in [studies.json](studies.json). These have pinned workflow and file digests, separate from the five attested packages. Compare the [base study source](https://github.com/nazeeh111/Branchline/commit/076a1c2e734190afd5ded6d0607cf027971b6e61) and [enhanced project controls](https://github.com/nazeeh111/Branchline/commit/21d053556656dc8da1d111111137fdfdc1d87d74). Both use the same compiler extension and CLI sources.

| Archive suffix | Contents |
|---|---|
| `-sweep.zip` | All paired timings, per-assignment control evidence, reports and witnesses for generated programs |
| `-project-*.zip` | Four library comparisons with compilation evidence, lockfiles and active dependency paths |
| `-values.zip` | Native fingerprints, provider records and graphs for the working, failing and unexecuted examples |
| `-suite.zip` | The 16 proposed patches, baseline, full analysis, selected tests and independent replay results |
| `-impl-*.zip` | Six historical libraries with first failing expressions and tested interventions |

This release is experimental. It covers `cargo check --lib` on declared inputs. Unknown configurations stay visible. A clean result gives no guarantees for runtime behavior, tests, linking, unexamined downstream code or a different toolchain.
