# When duo-auth stopped compiling

[duo-auth 0.0.1](https://github.com/ZentriaMC/duo-auth-rs/tree/be9d4106ced0218914293bda3b7aa65da9478998) requests Serde 1.0 in [its manifest](https://github.com/ZentriaMC/duo-auth-rs/blob/be9d4106ced0218914293bda3b7aa65da9478998/Cargo.toml). The [client](https://github.com/ZentriaMC/duo-auth-rs/blob/be9d4106ced0218914293bda3b7aa65da9478998/src/client.rs#L119-L136) uses the `Deserialize` derive. A second crate happened to activate the required feature.

## Run with ordinary Cargo

These are empty library projects. Only the lockfile differs between [before](before/Cargo.toml) and [after](after/Cargo.toml). Each requests the unmodified registry release `duo-auth = "=0.0.1"`. The [repair](restored/Cargo.toml) explicitly requests Serde's derive feature on the same locked release. No account, API credentials or requests to the service are involved. Historical crates may run build scripts. Use an isolated Linux x86-64 environment with the listed Rust toolchain and either a registry connection or a populated Cargo cache.

From this directory run the following.

```sh
rustup toolchain install 1.76.0 --profile minimal
cargo +1.76.0 check --locked --lib --manifest-path before/Cargo.toml
cargo +1.76.0 check --locked --lib --manifest-path after/Cargo.toml
cargo +1.76.0 check --locked --lib --manifest-path restored/Cargo.toml
```

| Project | `serde_with` | Direct request for `serde/derive` | Expected check |
|---|---|---|---|
| `before` | 3.6.0 | From `serde_with` | Pass |
| `after` | 3.6.1 | None | Fail with `E0277` in the client |
| `restored` | 3.6.1 | From the reproduction root | Pass |

The [upstream change](https://github.com/jonasbb/serde_with/pull/694) removed the need for `serde_with` to request the feature. A client relying on it can declare it directly. This experiment demonstrates a build failure and one sufficient intervention. It does not establish an upstream compatibility policy violation.

## How the case was found

A [larger set of 57 clients](../../evaluation/diagnose/COHORT.md) produced six confirmed losses of the feature. The [catalog-free check](https://github.com/nazeeh111/Branchline/actions/runs/52551921040) received two lockfiles and a target. Five clients continued to compile. In duo-auth, the later graph with Serde 1.0.230 could no longer deserialize `CheckResponse` at `src/client.rs:135`. [Independent diagnosis](https://github.com/nazeeh111/Branchline/actions/runs/52561827512/job/162630763633) recovered a direct `serde/derive` request, verified it with both releases, and recovered the error on withdrawal.

To check chronology, we replayed the [8 February 2024 registry transition](https://github.com/rust-lang/crates.io-index-archive/commit/c07505cadd338a635a8e8fb8ea23252d37bf4abc) separately with Rust 1.76.0. The [five historical checks](https://github.com/nazeeh111/Branchline/actions/runs/52553508726) used Serde 1.0.196. Fresh resolution and `cargo update` from the earlier lock agreed. Repair passed, withdrawal failed. One of the original compiler errors concerns `DuoResponse<T>` at `src/client.rs:269`. The commands above use the historical lockfiles, which have a different dependency graph and diagnostic ordering from the initial discovery.

Only version 0.0.1 was present for this client in the study index. On 29 December 2026 we found one [repository commit](https://github.com/ZentriaMC/duo-auth-rs/commits/) and one [public issue or pull request](https://github.com/ZentriaMC/duo-auth-rs/issues?q=is%3Aissue%20OR%20is%3Apr) about dependency automation. Repository and [cross-repository searches](https://github.com/search?q=%22duo-auth%22+%22serde_with%22+in%3Abody%2Ccomments&type=issues) did not identify an earlier report of this combination. The case appears overlooked in those sources. Absence from a search does not establish priority.

## Ask Branchline to find the intervention

With Branchline 0.6 or later on your path, use a clean output directory. The two checks above populate the Cargo cache. The diagnostic command is offline by default.

```sh
RUSTUP_TOOLCHAIN=1.76.0 branchline diagnose before after --audit --out diagnosis
```

An exit status of 1 means the regression was confirmed, including when a repair worked. See `diagnosis/README.md` and the independent Cargo projects under `diagnosis/repair`.
