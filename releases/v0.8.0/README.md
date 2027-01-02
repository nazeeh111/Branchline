# Branchline 0.8.0

[Release](https://github.com/nazeeh111/Branchline/releases/tag/v0.8.0) · [Source investigations](https://github.com/nazeeh111/Branchline/releases/download/v0.8.0/branchline-0.8.0-edits.zip) · [Interactive diagnoses](https://github.com/nazeeh111/Branchline/releases/download/v0.8.0/branchline-0.8.0-diagnoses.zip) · [Cargo projects](https://github.com/nazeeh111/Branchline/releases/download/v0.8.0/branchline-0.8.0-cases.zip) · [Compiler demo](https://github.com/nazeeh111/Branchline/releases/download/v0.8.0/branchline-0.8.0-demo.zip)

## Three questions for release review

- **Can a passing build change its meaning?** [Dispatch](../../docs/dispatch.md) observes method lookup across several releases, identifies a small distinguishing test set and checks explicit client qualifications. See [25 executable comparisons](../../evaluation/isolate/ordering.md).
- **Which supported clients fail?** [Preflight](../../docs/preflight.md) accepts two source trees or a Git revision. It tests generated callers and complete client libraries. It can propose a rollback across the release, show conflicting requirements, or keep the release and update the downstream client.
- **Which changes matter together?** [Isolation](../../docs/isolate.md) tests files, edits and declarations. [The evaluation](../../evaluation/isolate/README.md) separates compiler observations, inferred cases, unresolved cases, performance controls and repair evidence.

All native archives include both commands, a freshly built pinned nightly extension, examples, offline verifiers and `START.md`. Keep `bin` and `libexec` together. The optional compiler driver uses `nightly-2026-03-05`. Use trusted Cargo projects only. A verified compile or binding does not establish equivalent execution.

## Verify the downloads

Use GitHub CLI, Git and Python 3.12 or later from a clone containing the release tag. Start with an empty destination. On macOS substitute `shasum -a 256 -c SHA256SUMS` for the checksum command.

```sh
set -eu
commit=$(git rev-parse 'v0.8.0^{commit}')
gh release download v0.8.0 --repo nazeeh111/Branchline --dir dist/v0.8.0
(
  cd dist/v0.8.0
  sha256sum --check SHA256SUMS
  for file in *.tar.gz *.zip
  do
    gh attestation verify "$file" --repo nazeeh111/Branchline \
      --source-digest "$commit" --deny-self-hosted-runners \
      --signer-workflow nazeeh111/Branchline/.github/workflows/release.yml
  done
)
git worktree add --detach dist/verify-0.8.0 v0.8.0
python3 -B dist/verify-0.8.0/scripts/distribution.py release "$commit" dist/v0.8.0
python3 -B dist/verify-0.8.0/evaluation/diagnose/verify_locked.py
python3 -B dist/verify-0.8.0/evaluation/diagnose/verified_patches.py
python3 -B dist/verify-0.8.0/evaluation/broad/evidence.py
python3 -B dist/verify-0.8.0/evaluation/unification/audit.py
python3 -B dist/verify-0.8.0/evaluation/isolate/measurements.py
git worktree remove dist/verify-0.8.0
```

The eight attestations cover four platform packages and four ZIPs. The SHA256SUMS file is checked against the downloaded bytes separately. Inspecting the release with the Python verifiers needs no downloaded binary execution. The [earlier compiler study archives](https://github.com/nazeeh111/Branchline/releases/tag/v0.5.0) retain their original provenance and download locations.
