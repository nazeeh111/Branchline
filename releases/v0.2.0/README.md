# Branchline 0.2.0

[Download this release](https://github.com/nazeeh111/Branchline/releases/tag/v0.2.0) · [Open the offline demo ZIP](https://github.com/nazeeh111/Branchline/releases/download/v0.2.0/branchline-0.2.0-demo.zip) · [Read the plan format](../../docs/plans.md)

## Try a release check

Choose the `.tar.gz` for your CPU and operating system. `aarch64` includes Apple Silicon and Arm64 Linux. `x86_64` includes Intel Macs and x64 Linux. Linux builds target glibc. After [verifying the file](#verify-downloads), extract it and enter the extracted folder. You need Rust and Cargo for builds. The demo ZIP already contains both HTML reports, a patch and ordinary Cargo projects.

```sh
export PATH="$PWD/bin:$PATH"
branchline init --baseline examples/dial/original --candidate examples/dial/candidate \
  --downstream examples/dial/display --powerset --out inventory
cargo branchline check inventory/plan.json --attribute --repair --out dial
```

Expect status 1. The change breaks one of two configurations. Read `dial/report.html` and `dial/witnesses/0000/repair.patch`. Branchline leaves your source tree alone. To try the independent checker in the unpacked archive, run `python3 evaluation/verify.py dial --replay-edits`. Replay runs Cargo on the inputs. Use trusted sources.

## What changed

- `init` derives plans from Cargo manifests. Inspect which workspace members are in scope and any packages it skipped before accepting a plan.
- `--repair` tests small downstream edits against both releases. [The Arrow case](../../evaluation/arrow/README.md) includes a real method conflict, an upstream intervention and a verified one-line downstream patch.
- `--observe-types` finds some inferred type changes in passing code. Generated probes are kept apart from your client’s verdict. [Native analysis](../../compiler/README.md) requires building the pinned nightly driver separately.
- [A second verifier](../../evaluation/results/wide/README.md) checks guard coverage across a 48-feature example. Independent Cargo samples and symbolic counts are reported separately.
- [The throughput study](../../evaluation/results/scaling/README.md) adds a direct rustc control and varies the number of flags. Only the ten-flag aggregate exceeded ten times the throughput of all three controls. These clients are generated.

## Verify downloads

The [release workflow](../../.github/workflows/release.yml) builds and tests the two installed commands on each host. GitHub attestations cover the four binary archives and the demo ZIP. They identify the source and builder. They do not constitute Apple notarization or a review of the source code.

From a checkout containing the release tag, set `file` to the archive you downloaded. Use a recent GitHub CLI.

```sh
file=branchline-0.2.0-aarch64-apple-darwin.tar.gz
gh attestation verify "$file" --repo nazeeh111/Branchline \
  --source-digest "$(git rev-parse 'v0.2.0^{commit}')" \
  --signer-workflow nazeeh111/Branchline/.github/workflows/release.yml \
  --deny-self-hosted-runners
```

Compare your downloaded files with the [independent checksum list](SHA256SUMS) in the repository. The [build and attestation run](https://github.com/nazeeh111/Branchline/actions/runs/52293518176) used [8a9829e](https://github.com/nazeeh111/Branchline/commit/8a9829e1fa4249d178a52424c3ee483870eb92f7), the commit tagged `v0.2.0`.

To check the complete distribution, use a clean folder with just the twelve payloads and `SHA256SUMS`. The following command sequence checks the bytes and recomputes the archived results using Python 3.12 or newer. It reads the evidence without running the packaged binaries or Cargo.

```sh
gh release download v0.2.0 --repo nazeeh111/Branchline --dir dist/v0.2.0
cmp releases/v0.2.0/SHA256SUMS dist/v0.2.0/SHA256SUMS
(cd dist/v0.2.0 && shasum -a 256 -c SHA256SUMS)
git worktree add --detach dist/verify-0.2.0 v0.2.0
python3 dist/verify-0.2.0/scripts/distribution.py release "$(git rev-parse 'v0.2.0^{commit}')" dist/v0.2.0
git worktree remove dist/verify-0.2.0
```

## Raw evidence

The seven study ZIPs are separate from the five attested packages. The [pinned sizes and hashes](studies.json) identify each original Actions artifact from the listed run of [9b50fb7](https://github.com/nazeeh111/Branchline/tree/9b50fb73ffaa618a9afd4bd111189dc72b62ccd6). The release uses the same compiler and CLI source. [Archiving](../../.github/workflows/evidence.yml) checks the producing workflow, run, digest and record structure. Repeat the [experiments](../../evaluation/README.md) independently to check the behavior itself.

| Filename suffix | Study | Source run |
|---|---|---|
| `-sweep.zip` | Every assignment of 17 generated workloads with three controls | [52277101156](https://github.com/nazeeh111/Branchline/actions/runs/52277101156) |
| `-native.zip` | Query reuse, inferred types and generated probes | [52276810839](https://github.com/nazeeh111/Branchline/actions/runs/52276810839) |
| `-wide.zip` | Symbolic certificate and 512 ordinary Cargo checks | [52276810811](https://github.com/nazeeh111/Branchline/actions/runs/52276810811) |
| `-history.zip` | Published Prost downstreams | [52276810900](https://github.com/nazeeh111/Branchline/actions/runs/52276810900) |
| `-arrow.zip` | Apache Arrow, Chrono, discovery and repair | [52276810676](https://github.com/nazeeh111/Branchline/actions/runs/52276810676) |
| `-discovery.zip` | API changes, synthesized clients and lint controls | [52280371739](https://github.com/nazeeh111/Branchline/actions/runs/52280371739) |
| `-revisions.zip` | Sixteen proposed checkouts with 544 independent audits | [52280384480](https://github.com/nazeeh111/Branchline/actions/runs/52280384480) |

The release is experimental. A verdict is scoped to `cargo check --lib` with a specific compiler, target and support policy. Configuration sharing relies on the [documented assumptions](../../docs/design.md). Unresolved builds remain visible. Runtime behavior, test suites and the wider ecosystem require separate testing.
