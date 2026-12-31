# Branchline source investigations

Open `index.html` in a browser after extracting the ZIP. Everything needed to view these reports is in the archive. The buttons select recorded results. They never invoke a compiler.

## Try a real example

From the extracted folder, change to `bounded/bytes` and run the two commands below. They check the same small caller using different library sources. Each command uses its local dependency and lockfile. The second command should fail with E0790. A newer Rust compiler may report the ambiguity differently.

```sh
cd bounded/bytes
cargo check --offline --locked --manifest-path cases/p1-1/before/client/Cargo.toml
cargo check --offline --locked --manifest-path cases/p1-1/break/client/Cargo.toml
```

Use the commands in the individual report to repeat its recorded target and local feature request. The archived observations used Apple Silicon. The two commands above use the installed host. Running a different compiler or target is a new experiment. Use an isolated environment and inspect unfamiliar code before building. The semver example runs a build script.

## How to read the evidence

- `bounded/` contains five searches over Rust declarations. The search capped all compiler invocations at eight per pair. It observed only three source selections per pair. Four complete proposals also produced a reversible rollback. In the fifth, restoring Copy on Buffer made the full source pass. There is no rollback for this passing endpoint.
- `history/` contains four smaller audits of file or grouped line changes. Every selection had an ordinary Cargo check. A broken library may still leave the downstream verdict unknown.
- A case contains a private generated caller and the library files exported for that selection. These are derived examples, not the original published packages. The `before` and `break` folders denote the passing and failing selections in this comparison. A pair may differ by just one declaration on top of many other changes.
- Source comparisons fix the earlier package manifest. A verified `rollback-1.patch` applies to the complete proposed tag. Review the intended change and test other callers before considering it for a release. Patches can remove APIs.
- Each folder contains its recorded compiler and Cargo versions in `report.json` and links back to the original repository, tag and archive digest through `sources.json`. Source and license notices for both releases are under `licenses/`. Keep them with the examples.
- The root `commit.txt` identifies the packaging source and `study-source.txt` identifies the source that generated the observations. The Branchline repository provides the independent verification and fresh-run instructions in `evaluation/isolate/README.md`.
