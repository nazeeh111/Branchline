# Held-out discovery protocol

[Read the findings](FINDINGS.md) · [Check the developer follow-up](INTERVENTIONS.md) · [Inspect all 62 selections](RESULTS.md) · [Check the run and record hashes](runs.json)

**Question.** Can the already published [v0.2.0 program](https://github.com/nazeeh111/Branchline/releases/tag/v0.2.0) synthesize a passing client that becomes a compiler error on a new library pair? The names, versions, compiler, decision rule and limits were fixed before inspecting the discovery outputs. This is a targeted convenience sample of libraries. It cannot estimate how often Rust projects break.

## Selection

[The input list](spec.json) names 62 packages outside the original rule-development cases. [The selector](select_pairs.py) uses the [crates.io index snapshot](https://github.com/rust-lang/crates.io-index/tree/4a70fd703b7f5ed3b6b5b1fa505f1cd9bc9be5a4). It considers three-number releases published from January 2020 through December 2025 that were unyanked **at the snapshot**. Find the highest eligible version and take the lowest in the same Cargo caret compatibility range. For 0.x that fixes the first nonzero component. Check only if both exist and differ.

[The resulting archive lock](pairs.lock.json) has 59 pairs. compact_str and spin had just one eligible version in the chosen range. static_assertions had none. The pairs can span many releases. An endpoint difference alone cannot identify the first affected version. Verify the selection with `python3 evaluation/holdout/select_pairs.py` or supply a flat directory of the snapshot's registry entries with `--index DIR`. The checked-in package identities and SHA-256 values suffice to run the experiment if the upstream index history is later squashed.

## Decisions fixed in advance

- Use Linux x86-64, default features, one host target and no supplied client code. Use the verified binary from the release with nightly-2026-09-01 for rustdoc discovery. Leave speculative extension-method collisions off. Check all proposed consumers on Rust 1.94.0 with `--audit --attribute` and the default budgets. Record every package, including failures to build, discovery limits and unverified proposals. A package with no proposed consumers is **untested**.
- Before discovery, resolve both endpoints together with Cargo 1.94.0 into a separate dependency lock per pair. Vendor only the locked registry packages for both endpoints. This bounds the resolver, including build and platform dependencies. It does not force both revisions to use identical versions of every transitive package. This reconstructs a modern graph, not the dependency resolution used when the old version shipped.
- Count a regression only when the ordinary baseline succeeds, the candidate fails in the client, the independent verifier replays the witness and the ordinary audit agrees. Count a verified cause separately only if a candidate intervention succeeds and reverting it restores the failure. Preserve already failing clients, unresolved outcomes and proposed consumers that keep compiling. Distinguish multiple public paths and a shared underlying change.
- For each pair with a confirmed regression, run cargo-semver-checks 0.52.0 on the default-feature rustdoc pair as a separate API-level control. A clean lint result says nothing about other versions or other rules. For promising cases inspect the history and search for earlier reports. Report the searches and any matches. No search establishes priority.
- Keep the new measurements separate from timing results, development examples and evidence on unmodified third-party clients. The program synthesizes small Rust clients. A failing synthesized client does not demonstrate disruption to users of that library.

Only run these checks on infrastructure suitable for third-party Rust builds. Cargo build scripts and procedural macros can run arbitrary code. The hosted jobs use read-only repository permissions with no persisted checkout credentials.

## Verify or rerun

From the repository root, `python3 evaluation/holdout/summary.py` checks the complete saved ledger and its hashes. No Rust installation or network connection is needed. The [frozen graph run](https://github.com/nazeeh111/Branchline/actions/runs/52302809472) produced [59 pair locks](locks). The [study run](https://github.com/nazeeh111/Branchline/actions/runs/52306776088) retained the plain-text reports and Cargo witnesses. The committed record hashes cover these text files. Rendered HTML, SARIF and Markdown are omitted from the portable records.

For a fresh run use Linux x86-64, Python 3.12+, rustup, the verified v0.2.0 Linux binary, Rust 1.94.0, nightly-2026-09-01 and cargo-semver-checks 0.52.0. The [workflow](../../.github/workflows/holdout.yml) shows the exact installation and checksum steps. Choose a new output directory.

```sh
export RUSTUP_TOOLCHAIN=1.94.0
python3 evaluation/holdout/dependencies.py
python3 evaluation/holdout/study.py work/new-panel --binary /path/to/branchline
python3 evaluation/holdout/study.py work/new-panel
```

Append `--case memchr` to both study commands to limit the run to one pair. The first study command downloads the pinned sources, builds a private directory of allowed dependencies, runs offline discovery and compilation, and replays confirmed witnesses and interventions with the independent checker. The second verifies the resulting records without executing them. Use the same directory when relocating plans and reports relative to the corpus. Hashes include relative paths. Read the evidence before running any restored third-party project.
