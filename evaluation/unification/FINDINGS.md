# Eleven downstream library failures in published Rust crates

**Two upgrades can break a library even when each works on its own.** With `bombay` 0.0.4, either `serde_with` 3.6.0 or `url` 2.5.7 enabled the Serde derive macros for everyone. Each stopped doing that in a patch release. Here is what happened when we crossed both changes in the same January 2026 registry snapshot.

| `bombay` 0.0.4 on Rust 1.92.0 | `url` 2.5.7 | `url` 2.5.8 |
|---|---|---|
| `serde_with` 3.6.0 | Pass, both request derive | Pass, only `serde_with` requests it |
| `serde_with` 3.6.1 | Pass, only `url` requests it | **Fail, neither requests it** |

The [four builds](https://github.com/nazeeh111/Branchline/actions/runs/52504769314) use an empty library with just `bombay = "=0.0.4"` as a dependency. Only the lockfiles differ. `serde_with_macros` moves with `serde_with`. The other 126 registry packages have identical names, versions and checksums. [The checker](interaction.py) compares the graph, compiled features and outcomes. One diagnostic is `E0277` at `src/client/endpoints/playlist.rs:134:13`. The compiler cannot establish that `Playlist` implements `Serialize`.

## Reproduce the interaction

Download the [ordinary Cargo projects](https://github.com/nazeeh111/Branchline/releases/download/v0.5.0/branchline-0.5.0-cases.zip) and open `index.html`, or use the CLI to write the same projects. The explorer works offline. To compile, use a populated Cargo cache or a registry connection. Use an isolated Linux x86-64 environment for these historical packages. Dependencies can execute code at build time.

```sh
branchline reproduce bombay-grid --out bombay-grid
rustup toolchain install 1.92.0 --profile minimal
for cell in before-before before-after after-before after-after
do
  cargo +1.92.0 check --locked --lib --manifest-path "bombay-grid/$cell/Cargo.toml"
done
```

The first word picks `serde_with`. The second picks `url`. Only the last command should fail. Use `branchline reproduce bombay --out january` for the publication comparison and check `january/restored/Cargo.toml` to see a passing repair. Every exported project has a frozen lockfile and uses registry dependencies. There is no patch, local path dependency or special compiler in these examples.

## What broke at publication

Filtering today's registry by date can get historical resolution wrong. It can import later yanks. We used [archived index commits](https://blog.rust-lang.org/2022/02/14/crates-io-snapshot-branches/) on either side of each publication. The [pins](publications.json) give commit, tree, changed-file hash and time for both sides. [Reconstruction](historical_index.py) checks the two trees and limits the transition to the added release. [The experiment](asof.py) resolves the one-client project from scratch on each side. It also updates the affected package from the earlier lock. Both paths to the new graph gave identical recorded results in all six cases.

| Registry transition | Rust / Serde | Previously passing library | New graph |
|---|---|---|---|
| [8 Feb 2024](https://github.com/rust-lang/crates.io-index-archive/commit/c07505cadd338a635a8e8fb8ea23252d37bf4abc), `serde_with` 3.6.0 → 3.6.1 | 1.76.0 / 1.0.196 | `utapi-rs` 0.1.0 | Fails |
| Same | Same | `bombay` 0.0.4 | **Passes**. `url` 2.5.0 still requests derive |
| [12 Aug 2025](https://github.com/rust-lang/crates.io-index-archive/commit/8fb9f472b2f85d784b01b63d87dec180712f2d8f), `config` 0.15.13 → 0.15.14 | 1.89.0 / 1.0.219 | `axum_rate_limiter` 0.1.1 | Fails |
| Same | Same | `fireblocks-config` 0.1.7 | Fails |
| Same | Same | `optify` 0.10.0 | Fails |
| [5 Jan 2026](https://github.com/rust-lang/crates.io-index-archive/commit/6587a7e420fc4e972e5bb51399ae699d33759689), `url` 2.5.7 → 2.5.8 | 1.92.0 / 1.0.228 | `bombay` 0.0.4 | Fails |

[The archived runs](https://github.com/nazeeh111/Branchline/actions/runs/52503301583) include a direct request for `serde/derive` and its withdrawal. The request repairs all five failing graphs. Withdrawal restores the failures. [The serde_with change](https://github.com/jonasbb/serde_with/pull/694) used the macro dependency directly. [The config change](https://github.com/rust-cli/config-rs/pull/677) removed a use of Serde in its JSON5 implementation. The clients that failed relied on a feature another dependency previously supplied.

The time-specific assertion concerns the index, compiler, recorded target and check command. The operating system is a modern container. The four-cell interaction holds the January registry fixed and selects specified versions. It does not establish a failure in February 2024. The passing `bombay-2024` case is included to make that distinction testable.

### What was already known

Three available immediate client successors in the first sample explicitly enabled derive and passed on both sides in the [registry comparison](https://github.com/nazeeh111/Branchline/actions/runs/52486331422). They are `fireblocks-config` 0.1.8, `optify` 0.17.0 and `utapi-rs` 0.1.1. [The utapi fix](https://github.com/ielm/utapi-rs/commit/ae9d5826cfd033ad5fa8d3d33cb010b85ca37292) documents this issue. Successors can change other code as well.

The fixed index had no later releases of `axum_rate_limiter` or `bombay`. On 29 December 2026 we checked public [rate limiter](https://github.com/makselll/axum_rate_limiter) and [Bombay](https://github.com/xohmz/bombay) histories and issue lists, repository searches for Serde, and searches including [axum_rate_limiter and serde](https://github.com/search?q=%22axum_rate_limiter%22+%22serde%22+in%3Abody%2Ccomments&type=issues) and [bombay, serde_with and Playlist](https://github.com/search?q=%22bombay%22+%22serde_with%22+%22Playlist%22+in%3Abody%2Ccomments&type=issues). We found no report in those sources tying the rate limiter to that `config` transition or identifying the two-release interaction in Bombay. These are candidates for overlooked regressions. The search cannot prove priority or rule out private reports.

## Six more failures in locked comparisons

These are compatible version selections in later resolved graphs, all checked on Rust 1.94.0 for `x86_64-unknown-linux-gnu`. They do not reconstruct fresh resolution on the original publication dates. The first two recommendations came from `--repair`. The next two came from [follow-up subset experiments](https://github.com/nazeeh111/Branchline/actions/runs/52520639123). The last two required [investigating the API](https://github.com/nazeeh111/Branchline/actions/runs/52527546806).

| Client | Selected dependency change | What passed |
|---|---|---|
| `wayland-client` 0.31.1 | `wayland-backend` 0.3.2 → 0.3.3 | Enable **both** `fs` and `poll` on `nix` 0.26.4. Either alone still fails |
| `wayland-server` 0.31.0 | Same | `nix/fs` alone |
| `cairo-lang-casm` 2.1.2 | `cairo-lang-utils` 2.4.4 → 2.5.0 | Enable `parity-scale-codec` and `schemars` on the upgraded utilities. Across all eight subsets of those two and `serde`, precisely the two containing both required flags pass |
| `ghapi` 0.1.10 | `ireq` 0.1.32 → 0.1.33 | Request `form` on the re-exported `reqwest` 0.13.1. The old 0.12.28 instance cannot supply the [missing method](https://github.com/seanmonstar/reqwest/blob/10fb98c673ca040405aa03ac057f73bedbf4715f/src/async_impl/request.rs#L429) on the other version |
| `pavex_session_memory_store` 0.1.78 | `pavex` and `pavex_session` 0.1.78 → 0.1.79 | Client 0.1.79. The `session_config` field changes from `Option<Constructor>` to `Option<ConfigType>` |
| `rasi-mio` 0.2.2 | `rasi` 0.2.2 → 0.2.3 | Client 0.2.3. The old `rasi::fs::FileSystemDriver` path disappears. The new probe uses `rasi::fs::syscall::Driver` |

We [replayed all 22 baseline, upgrade, subset and withdrawal checks](https://github.com/nazeeh111/Branchline/actions/runs/52545931746) for the last four clients, including the failed builds. [Verbose Cargo commands](replay_edges.py) bind each actual client feature list to the target compiler invocation. The metadata file passed to rustc for the dependency must match Cargo's compiled artifact. For `ghapi` we also check the link from `ireq` to `reqwest` 0.13.1. [The saved records](compiler-edges.json) matched the original lockfiles and diagnostics. [The input verifier](control_inputs.py) checks the entire wrapper manifest, unchanged client checksum and blank source. [Tests](test_control_inputs.py) corrupt the inputs and evidence, including adding a client feature, and require rejection.

The [one-line API checks](migrations.py) switch between both signatures or paths. The exported successor builds change other dependencies too. A passing successor is an upgrade option for that test. It cannot isolate every change required by the full client. Likewise, a lost shared feature is a useful lead even when the eventual explanation is a changed API. [Automatic repair](../../docs/feature-repairs.md) is deliberately narrower.

## What the search missed

The [registry screen](README.md) found 3,352 leads. The two exploratory samples below focus on possible losses of shared features. We inspected registry names during selection. These counts cannot estimate how often upgrades break Rust libraries.

| Stage | First sample, Serde derive | Second sample, 26 other shared crates |
|---|---|---|
| Chosen | 38 candidate comparisons | 317 hypotheses in 210 graphs |
| Resolution | 15 actual losses, 14 still enabled, 7 without a library, one resolution failure, one changed Serde version | 73 losses, 63 without loss, 9 without a library, 65 unresolved |
| Compiler outcomes after follow-up | 5 regressions, 8 retained, 1 failing baseline, 1 unknown | 6 regressions, 43 retained, 13 failing baselines, 11 unknown |

The [first screen](https://github.com/nazeeh111/Branchline/actions/runs/52479541042) used upstream defaults and at most nine apparent active normal dependencies in a matching client. [Sixty builds](https://github.com/nazeeh111/Branchline/actions/runs/52481661943) exercised both versions, the explicit feature and withdrawal. [CLI replay](https://github.com/nazeeh111/Branchline/actions/runs/52507384147) supplied neither the expected outcome nor the feature. `vivaldi-nc` already failed and `automl` hit an error in a dependency. Neither establishes a regression. [Separate registry-only controls](https://github.com/nazeeh111/Branchline/actions/runs/52486331422) reproduced each of the five failures without checkout patches. This first screen used later resolution. The publication experiment above corrected the chronology for Bombay.

The [second screen](https://github.com/nazeeh111/Branchline/actions/runs/52495682219) produced [73 initial checks](https://github.com/nazeeh111/Branchline/actions/runs/52496661547). Thirteen graphs had ambiguous host and target observations. A [30-case follow-up](https://github.com/nazeeh111/Branchline/actions/runs/52507383973) with an explicit target checked those, the eleven unknowns and the six candidates. Ten ambiguous cases passed and three already failed. The eleven unknowns remain outside the verified results.

A failure here means a passing baseline and a failing upgraded library check at the recorded inputs. It establishes neither an outage in a deployed system nor an upstream compatibility policy violation.

## Check the evidence offline

Run from the repository root with Python 3.12 or newer. The first three commands need neither Cargo nor network access.

```sh
python3 -B evaluation/unification/audit.py
python3 -B evaluation/unification/catalog.py
python3 -B evaluation/unification/test_control_inputs.py
cargo build --locked --bin branchline
python3 -B evaluation/unification/export_check.py target/debug/branchline
```

[The audit](audit.py) checks the five compressed result sets, reconstructs decisions and verifies the archived graph comparisons, interventions and diagnostics. Give it `--out work/raw` to keep extracted records in a new directory. [The catalog builder](catalog.py) derives the exported cases from those records. [The export test](export_check.py) checks the CLI against them. These are consistency checks on saved evidence. To compile the projects again, follow the [six-job workflow](../../.github/workflows/reproductions.yml) or each generated README. [All 43 ordinary builds](https://github.com/nazeeh111/Branchline/actions/runs/52537298084) matched the recorded results, 27 passes and 16 expected failures including controls. The 43 projects cover eleven affected clients, one earlier retained comparison and the four-cell interaction.
