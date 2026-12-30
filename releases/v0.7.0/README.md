# Branchline 0.7.0

[Release](https://github.com/nazeeh111/Branchline/releases/tag/v0.7.0) · [Interactive diagnoses](https://github.com/nazeeh111/Branchline/releases/download/v0.7.0/branchline-0.7.0-diagnoses.zip) · [46 ordinary Cargo projects](https://github.com/nazeeh111/Branchline/releases/download/v0.7.0/branchline-0.7.0-cases.zip) · [Compiler demo](https://github.com/nazeeh111/Branchline/releases/download/v0.7.0/branchline-0.7.0-demo.zip)

## Keep the updated releases

The [workspace patch guide](../../docs/workspace-patches.md) explains how to read and recheck a diff. For three real client source trees the verified change adds an explicit feature on an existing Serde dependency. On five application harnesses the intervention adds a dependency request. These are compile checks. The Pavex migration did not yield a verified feature fix.

## Which update broke the build?

Run `cargo branchline diagnose --audit --patch` in a trusted Git workspace with a changed lockfile and Cargo 1.97 or later. The command holds the current sources fixed, tests combinations of updates and prints minimal failing sets and verified rollback checks. It uses private lockfiles and starts offline. Open the saved HTML to choose a version combination. Use [the guide](../../docs/diagnose.md) for explicit lockfiles, build scopes, the GitHub Action and limits.

To explore results without installing Rust, extract the diagnoses ZIP and open `index.html`. There are nine workspace investigations with eight Git diffs and a separate collection of 19 isolated comparisons. Start with Bombay. Either upgrade works on its own. A joint update loses the last request for a feature that the downstream program relies on. Switching versions shows which package requested the feature at each stage. The [19 comparisons](../../evaluation/diagnose/README.md) include 64 ordinary Cargo projects. The [separate historical catalog](../../evaluation/unification/FINDINGS.md) now includes [duo-auth](../../examples/duo-auth/README.md). The 46 projects in the cases ZIP produced [29 passes and 17 expected failures](https://github.com/nazeeh111/Branchline/actions/runs/52570229354). The two collections overlap.

Use the demo ZIP to follow an individual type check across feature configurations in `queries.html`, or inspect a changed inference result in `typed/queries.html`. The [compiler scheduling study](../../compiler/SCHEDULING.md) and [wide comparison records](../../evaluation/broad/README.md) separate internal query reuse, equivalent feature requests and wall-clock or CPU cost.

### Isolation and scope

This release explicitly directs Cargo to a private lockfile in each resolution and build. It also overrides a shared Cargo build directory during the clean controls. Users with a global `resolver.lockfile-path` setting should upgrade before analyzing trusted checkouts. Earlier versions could send an unlocked operation to the configured file. The release includes [file preservation and replay controls](../../evaluation/diagnose/workspace.py). Each printed workspace command reuses the saved lockfile and controls the relevant compiler environment. Projects and reports may contain private source paths. Review them before sharing.

A pass covers only the selected sources, toolchain, targets and dependency graph. A budget limit, invalid lock or unsupported build yields unresolved evidence. Feature interventions are compile checks. The tool cannot guarantee runtime behavior or complete ecosystem coverage. Cargo may run arbitrary build scripts. Treat all downloaded examples as third-party code.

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

For this release the macOS Intel runner cross-compiles both stable CLI executables for Apple Silicon. The Apple Silicon nightly launcher and rustc extension come from the [native build used for 0.5.0](https://github.com/nazeeh111/Branchline/actions/runs/52540331362/job/162556191471). The compiler sources are unchanged. The [packager](../../scripts/apple_driver.py) checks the previous archive, the two driver binaries and their source inputs against [pinned hashes](apple-driver.json). GitHub build provenance covers assembly of the release archives. It does not claim a new native driver compilation for that host.

## Verify the downloads

Use GitHub CLI, Git and Python 3.12 or later from a clone containing the release tag. Start with an empty destination. On macOS substitute `shasum -a 256 -c SHA256SUMS` for the checksum command.

```sh
set -eu
commit=$(git rev-parse 'v0.7.0^{commit}')
gh release download v0.7.0 --repo nazeeh111/Branchline --dir dist/v0.7.0
(
  cd dist/v0.7.0
  sha256sum --check SHA256SUMS
  for file in *.tar.gz *.zip
  do
    gh attestation verify "$file" --repo nazeeh111/Branchline \
      --source-digest "$commit" --deny-self-hosted-runners \
      --signer-workflow nazeeh111/Branchline/.github/workflows/release.yml
  done
)
git worktree add --detach dist/verify-0.7.0 v0.7.0
python3 -B dist/verify-0.7.0/scripts/distribution.py release "$commit" dist/v0.7.0
python3 -B dist/verify-0.7.0/evaluation/diagnose/verify_locked.py
python3 -B dist/verify-0.7.0/evaluation/diagnose/verified_patches.py
python3 -B dist/verify-0.7.0/evaluation/broad/evidence.py
python3 -B dist/verify-0.7.0/evaluation/unification/audit.py
git worktree remove dist/verify-0.7.0
```

The seven attestations cover the four platform packages and three ZIPs. The SHA256SUMS file is checked against the downloaded bytes separately. Inspecting the release with the Python verifiers needs no downloaded binary execution. The [earlier compiler study archives](https://github.com/nazeeh111/Branchline/releases/tag/v0.5.0) retain their original provenance and download locations.
