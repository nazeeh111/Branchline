# Branchline 0.5.0

[Release](https://github.com/nazeeh111/Branchline/releases/tag/v0.5.0) · [43 ordinary Cargo projects](https://github.com/nazeeh111/Branchline/releases/download/v0.5.0/branchline-0.5.0-cases.zip) · [Offline demo](https://github.com/nazeeh111/Branchline/releases/download/v0.5.0/branchline-0.5.0-demo.zip) · [Study provenance](studies.json)

## Start with the failing build

Extract the cases ZIP and open `index.html`. The explorer shows the compiler, locked versions, expected result and Cargo command for every project. Start with `bombay-grid`. The library passes with either dependency upgrade alone. Combining them removes the last request for Serde's derive macros. Only the fourth cell fails. The exported projects work without Branchline. See [the discovery and chronology](../../evaluation/unification/FINDINGS.md).

The 43 builds include 27 passes and 16 expected failures. They cover eleven broken clients, an earlier passing comparison and the interaction experiment. All were [replayed on Linux x86-64](https://github.com/nazeeh111/Branchline/actions/runs/52537298084) using the specified Rust versions. The HTML is offline. Compiling the dependencies needs a populated Cargo cache or a connection. Treat these projects as third-party code and isolate builds accordingly.

Extract the separate demo ZIP and open `report/report.html` for a small project with three broken configurations. `queries.html` shows how a compiler query serves different consumers. `typed/queries.html` shows a type change that still compiles. `dial/report.html` includes a checked source repair. `cases.html` also lets you browse the catalog. Use the cases ZIP or CLI for the actual files.

## Choose a binary

Download the `.tar.gz` matching your operating system and processor. Both Linux builds use a [pinned Debian build environment](../../scripts/build-linux.sh). The [archive check](../../scripts/distribution.py) rejects any bundled executable requiring a versioned glibc symbol newer than 2.36. Use a glibc Linux distribution with 2.36 or later. This symbol check alone cannot guarantee operation on every such system. The macOS builds have GitHub build provenance and no Apple notarization.

| Platform | Arm64 | Intel or AMD x86-64 |
|---|---|---|
| Linux | `aarch64-unknown-linux-gnu` | `x86_64-unknown-linux-gnu` |
| macOS | `aarch64-apple-darwin` | `x86_64-apple-darwin` |

Verify the download before extracting it. Keep `bin` and `libexec` together. In the extracted directory run the following.

```sh
export PATH="$PWD/bin:$PATH"
branchline --version
branchline reproduce --html cases.html
branchline reproduce bombay-grid --out bombay-grid
branchline trace evaluation/results/dependencies 2 296
```

For new analyses use Cargo and Rust. The default wrapper runs on stable. The [in-process driver](../../compiler/README.md#run-the-prebuilt-driver) needs the matching minimal nightly runtime. From source, use `cargo build --locked --release --bins` and the [local compiler instructions](../../compiler/README.md#run-the-compiler-experiment).

### Apple Silicon provenance

The [native Apple Silicon job](https://github.com/nazeeh111/Branchline/actions/runs/52540331362/job/162556191471) built all four executables, ran the installed commands and exercised the driver in a clean minimal nightly. The later distribution can use those exact executables with revised documentation and verification scripts. The package job [checks the source commit, native job, immutable artifact digest and compiler inputs](../../scripts/native_package.py) before it copies any executable. The GitHub attestation covers the final packaging step. For a repackaged native archive, `BUILD.txt` identifies that step and `NATIVE-SOURCE.json` records the original native build and executable hashes. [The pinned artifact](apple.json) binds the original workflow and digest.

## What changed

- `branchline reproduce` exports a selected case into a fresh directory. It writes source, manifests, lockfiles and commands without running the downloaded dependencies.
- `--repair` now [tries lost features](../../docs/feature-repairs.md). Seven of the eleven affected clients had automatically checked requests. Two other passing feature interventions came from follow-up experiments. Two clients have independently tested successor releases in the catalog. The CI gate still fails on every confirmed regression.
- `--trace-projects` and `branchline owners` let you follow real library functions through different configurations. The [scheduling experiment](../../compiler/SCHEDULING.md) compared fresh compiler state, one incremental cache per client and target, and the new `--locality` order. All three agreed with 344 ordinary checks each. Of 48,480 measured type checks, locality loaded 21,403 from disk, up from 13,445 with the original shared order. All 48,480 borrow checks still executed.
- Across four [paired trials](timing.json), locality reached 1.041× the original shared throughput and 0.522× the throughput of Cargo with precomputed groups. The earlier [generated-client comparison](../v0.4.0/README.md#generated-downstream-programs) has different inputs and a different engine path. The whole-library comparisons have yet to reach a tenfold gain.

## Verify the downloads

Use GitHub CLI, Git and Python 3.12 or later from a clone containing the release tag. Start with an empty destination. On macOS substitute `shasum -a 256 -c SHA256SUMS` for the checksum command.

```sh
set -eu
commit=$(git rev-parse 'v0.5.0^{commit}')
gh release download v0.5.0 --repo nazeeh111/Branchline --dir dist/v0.5.0
(
  cd dist/v0.5.0
  sha256sum --check SHA256SUMS
  for file in *.tar.gz *-demo.zip *-cases.zip
  do
    gh attestation verify "$file" --repo nazeeh111/Branchline \
      --source-digest "$commit" --deny-self-hosted-runners \
      --signer-workflow nazeeh111/Branchline/.github/workflows/release.yml
  done
)
git worktree add --detach dist/verify-0.5.0 v0.5.0
python3 -B dist/verify-0.5.0/scripts/distribution.py release "$commit" dist/v0.5.0
python3 -B dist/verify-0.5.0/compiler/aggregate.py
python3 -B dist/verify-0.5.0/evaluation/unification/audit.py
git worktree remove dist/verify-0.5.0
```

The six attested packages come from the release build. The eight research ZIPs retain their original source commits and workflow artifact digests from [studies.json](studies.json). `-observed-*.zip` contains the three compiler modes, per-function evidence, compact event counts and full Cargo audits. `-scheduling-*.zip` contains the four rotating trials with the grouped Cargo control. The verifier uses source from the tag to check these data and [rebuild the summaries](../../scripts/release_studies.py). No downloaded executables or package build scripts need to run for archive inspection.

For a single observation archive, extract it into a fresh folder and run `branchline owners FOLDER/locality --html functions.html`. Look up the protocol and [additional replication commands](../../compiler/SCHEDULING.md#repeat-the-checks) before timing a new run.

Branchline remains experimental. It checks `cargo check --lib` under an explicit support policy. Unknown configurations stay visible. The results do not guarantee runtime behavior, linking, tests, compatibility with other compilers or coverage of unexamined downstream code.
