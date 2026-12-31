# Which edits break the client?

Both ends of a change can pass while part of it breaks a client. This matters when you cherry-pick a fix, backport a subset of a release or combine generated patches. `branchline isolate` tries the combinations, explains which edits change a verdict, and can produce an ordinary Cargo example and a tested rollback.

## Try a masked regression

Build from this checkout. Git and a current stable Rust toolchain are sufficient. The example has no network dependencies once Branchline is built.

```sh
cargo build --locked --release --bins
export PATH="$PWD/target/release:$PATH"
cargo branchline isolate examples/dispatch/before examples/dispatch/after \
  --probe 'let _: String = api::Packet.to_string();' \
  --vary fast,rescue --patch --audit --out work/dispatch
```

Expect exit 1. Open `work/dispatch/index.html`. The page runs offline. The caller is a Rust function body. `api` refers to the library under test.

| Library feature request | What happens |
|---|---|
| Neither feature | All eight selections pass. |
| `fast` | Two selections fail. Switching the exported type and removing its `Display` implementation together break `to_string()`. |
| `rescue` | All eight selections pass. |
| `fast` and `rescue` | One selection fails. A third edit restores `to_string()`. The baseline and the full change both pass. |

Try **All changes** followed by **Nearest known failure**. The other configurations retain the same edit choices. Under **When one edit changes the outcome**, use **Passing example** and **Failing example** to flip only the indicated edit. The evidence section distinguishes an actual Cargo check of the selection from a result inferred from matching compiler inputs.

## Find a change in a large release

Start with an existing failing caller. This example uses the archives pinned in [the five-pair study](../evaluation/isolate/README.md). It needs Python 3.12 or later for source verification, a trusted Branchline binary and the Rust toolchain.

```sh
python3 -Bu evaluation/isolate/bounded.py work/quick \
  --binary target/release/branchline --case bytes
```

Open `work/quick/bytes/index.html`. The two buttons above the file list switch between a passing and failing build. They differ only in the new `BufMut` implementation for a mutable slice of `MaybeUninit<u8>`. The caller uses a default value whose type is inferred from a later call. Check the two generated projects directly or inspect the tested rollback. The script also runs an independent replay after the search.

For another library with a generated witness from `branchline check`, use the same method.

```sh
cargo branchline isolate old-library proposed-library \
  --witness comparison/witnesses/0000 \
  --items --patch --budget 8 --direct
```

Add `--source-only` if the two releases differ outside the library sources and you want to study source changes against the baseline package. Check the list of frozen inputs. A separate verification must reproduce the failure using the candidate's own package files before Branchline will export a patch.

**What eight checks buy.** For one configuration and a large search space, this command can spend three checks on source selections, three on a reversible patch and two on the exported projects. A useful first intervention gives the complete comparison within eight checks. If the intervention misses, the report can be incomplete. Increase `--budget` to investigate more possibilities. There is no general eight-check bound on discovery.

**How the search works.** `--items` parses changed Rust files, aligns declarations within modules, separates methods inside matched inherent implementations, and keeps a trait implementation as one choice. Other changed bytes form additional choices, including imports and macro invocations. Unparseable or oversized file pairs stay whole. The search gives priority to declarations whose names appear in the caller and to new implementations. It also tries intermediate selections between passing and failing builds. An inconclusive check cannot eliminate either side. This ordering affects search cost only. A matching name proves nothing about a build.

**Read both scopes.** In a 140-edit comparison, three direct observations leave all but three of the possible selections unresolved. A direct failure, a direct passing single rollback and a direct baseline can still establish that one edit's effect in the full source change. A single rollback is minimal because its only strict subset leaves the failure intact. This does not establish that the same edit breaks an otherwise unchanged baseline.

## Check a working tree

In a trusted standalone Rust library, run this after editing files under `src/`. The default baseline is `HEAD`. The working side includes unstaged and untracked Rust sources. Git only reads committed blobs. Branchline builds in private directories. It never switches branches or updates the index.

```sh
cargo branchline isolate --from origin/main \
  --probe 'let _: u8 = api::read();' --patch
```

Replace the caller with code your clients use. For separate snapshots, put two crate directories after `isolate`. Specify a new output directory with `--out` or use the generated directory under `.branchline/`.

- `--features a,b` always requests both library features. `--vary c,d` checks combinations of two more. `--support '!(c && d)'` excludes their joint request. `--no-default-features` turns off defaults. Repeat `--target` for other installed targets.
- Use `--items` when a new method or trait implementation lands beside other edits. For a textual investigation use one of the following options.
- `--split src/lib.rs` treats nearby changed lines in that file as a unit. Repeat for other files or use `--hunks` on every modified Rust file. Added, removed and binary inputs remain whole-file choices. A Rust source explicitly selected for splitting must be text and present on both sides.
- `--budget 256` limits all Cargo checks across profiles, including controls, projects and patch tests. A small budget can still certify a rollback even when most intermediate selections remain unknown. `--timeout 300` is the per-process limit in seconds.
- `--audit` asks ordinary Cargo to check every individual selection. Use `--direct` to disable all source sharing. `--no-projects` disables the paired Cargo exports. `--online` allows dependency resolution to use the network.
- `--driver PATH` chooses the [matching nightly extension](../compiler/README.md). Otherwise Branchline uses a matching driver next to the executable when present and rustc dependency records when absent.

The direct and dependency-record modes use ordinary Cargo and rustc. The extension additionally checks the library read events and the generated caller queries. All modes establish a reference lockfile and resolved library features per configuration. Eligible checks share that lock and use isolated targets. A disagreement withdraws the affected profile.

## Trace a published change down to its lines

This example uses two release tags and an [existing inference witness](../evaluation/results/linux/arrayvec-branchline-1/witnesses/0000/README.md). The [original issue](https://github.com/bluss/arrayvec/issues/276) is public. Fetching the two pinned archives needs a connection or the matching cached inputs.

```sh
python3 -B evaluation/fetch.py arrayvec
branchline isolate evaluation/corpus/arrayvec-0.7.4 evaluation/corpus/arrayvec-0.7.6 \
  --source-only --split src/array_string.rs \
  --witness evaluation/results/linux/arrayvec-branchline-1/witnesses/0000 \
  --patch --audit --out work/arrayvec-edits
```

The witness supplies the minimized caller, target, local flags, dependency requests, defaults and expected compiler diagnostic. Its two source copies must agree with the original query and recorded reductions. An older minimized witness without deletion records needs a fresh comparison or an explicit `--probe`. Supply the library paths yourself. The command never selects an executable or library checkout from a saved report. A different error cannot confirm the requested failure.

The two tags have different manifests. `--source-only` compares their library changes while keeping the baseline manifest and other package inputs fixed. In Git mode, the non-source files other than the baseline manifest are taken from the working tree. Each report lists the differing inputs held fixed in the source comparison. Use [`branchline check`](plans.md) for the complete release comparison.

The source experiment has six choices. Five change `array_string.rs` and one changes `arrayvec.rs`. The unqualified `as_ref()` call becomes ambiguous when the new `AsRef<Path>` implementation is present with its import. There are 32 passes, 16 occurrences of `E0282` and 16 unresolved builds. The unresolved ones introduce the implementation without the import. Rust rejects the library before it can check the caller.

That distinction changes the explanation. An unresolved proper subset prevents an unconditional minimal failure claim. With the import present, adding lines 506–512 of the proposed `array_string.rs` flips the client from pass to fail in all 16 settings of the other four edits. Removing that block alone restores the build. The exported pair uses the passing prerequisite state and the failing state that differs by this block. The rollback check switches to the **actual candidate manifest**, applies the diff in a fresh copy and verifies the original failure returns after reversal.

```sh
python3 -B evaluation/isolate/verify.py work/arrayvec-edits --replay
python3 -B evaluation/isolate/sources.py work/arrayvec-edits \
  evaluation/corpus/arrayvec-0.7.4 evaluation/corpus/arrayvec-0.7.6 --replay
git -C evaluation/corpus/arrayvec-0.7.6 apply --check "$PWD/work/arrayvec-edits/rollback-1.patch"
```

Use the same compiler and target for replay. The Python verification scripts require Python 3.12 or newer. Only replay trusted sources and reports.

## Read the result

`summary.md` gives the outcome, verified projects and any tested rollbacks. `report.json` includes the exact selection regions, ordinary checks, compiler inputs, caller, lockfile, actual target and evidence for every exported patch. The short forms in the page preserve the full integer in the evidence section.

- A minimal failure starts at the baseline. Applying those edits causes a caller failure. Every strict subset passes.
- A minimal rollback starts at the full proposal. Reverting those edits restores a pass. Every strict subset still fails.
- A one-edit comparison has a passing and failing side with otherwise identical choices. It is useful even if intermediate combinations cannot compile. Unknown pairs do not contribute.
- A joint rollback passes in every requested configuration. Every strict subset fails in at least one. Branchline intersects the actual regions across configurations. Unioning individually successful fixes can fail when edits interact.

Minimality is relative to the chosen edit units. A minimal combination need not be the shortest combination. With `--split` or `--hunks`, Git produces a zero-context Myers diff. Branchline joins neighboring changes separated by at most six unchanged lines, checks the positions against both byte strings and reconstructs the proposed source exactly. It records half-open byte ranges and one-based line numbers. Choice `0` keeps baseline bytes, `1` selects proposed bytes and `*` permits both. Untested regions are distinct from tested library failures and from passing builds.

`--patch` tries up to eight joint rollbacks, subject to budget. It exports only textual Git patches up to 128 KiB that restore the client on **every requested configuration of the actual proposal**. A reverse application must restore both the original bytes and outcomes. The CLI never applies a diff to the user's working tree. A rollback can remove an intended feature. Inspect the change and test other dependents before release. When package inputs differ, minimality applies to the source comparison. The additional patch trials establish the observed full-candidate effects.

Exit 0 means the supported family resolved without a detected regression. Exit 1 means at least one passing baseline has a confirmed failing selection. This includes hidden intermediate failures even if the full change passes. Exit 2 covers invalid inputs or system errors. Exit 3 means incomplete evidence without a confirmed regression, and exit 4 means conflicting evidence. Exit 1 can coexist with unknowns. Inspect their counts separately.

## Scope and limits

- One trusted, deterministic, relocatable package at the workspace root with `src/lib.rs` and a fixed package boundary. Symlinks, special files, local Cargo configuration, environment files and oversized snapshots are refused. Snapshot limit 64 MiB per input. A split Rust file pair has an 8 MiB combined limit.
- Root build scripts are off by default. `--allow-build-script` permits a trusted root `build.rs`, forces direct builds and refuses empty input directories. Each check uses a private copy. A script that changes the copied source snapshot invalidates the experiment. Scripts must depend only on the copied files and fixed build environment. The snapshot excludes Git metadata, Branchline output and the root target directory. It does not preserve permissions, timestamps or external inputs.
- Auxiliary workspace members, development dependencies and registry dependencies can be present. A required registry dependency selects individual Cargo checks. A build that activates an optional dependency cannot supply a shared result. Unsupported traces receive individual checks when budget remains. Ordinary Cargo can execute code in dependencies. Use isolated infrastructure for untrusted projects.
- Up to 512 edits, eight varying flags and 16 targets. Budget range 1–4096. The default is 256. The search approaches both endpoints. Every unsupported outcome stays unknown. The combined analysis and the one-edit summaries have separate size limits. The report identifies incomplete results.
- The build contract is `cargo check --lib` on one generated caller. It covers type checking, including inference and borrowing. Runtime behavior, link errors, all possible downstream Rust programs and semantic versioning compliance are outside that contract. Unchanged external inputs, the toolchain, environment and source immutability are assumptions. See [how observations justify reuse](../compiler/CONDITIONAL.md).

For an independently supplied support matrix, pass `--expect-requests requests.json` to `evaluation/isolate/verify.py`. The file holds the ordered list of library requests, for example `[{"target":"host","features":[]},{"target":"host","features":["std"]}]`. The verifier can reject a missing configuration even if a truncated report is internally consistent. Use `sources.py` with both input trees to check the selected bytes.

## Use in CI

Use trusted inputs, a checkout with the baseline history, and a pinned Branchline commit. This example assumes a second checkout of Branchline in `.tools/branchline` beside the library checkout. Keep the report outside the library in CI.

```yaml
- uses: ./.tools/branchline/isolate
  with:
    library: my-library
    from: origin/main
    probe: 'let _: u8 = api::read();'
    vary: fast,rescue
    split: src/lib.rs
    patch: 'true'
    output: branchline-edits
```

The [composite action](../isolate/action.yml) exposes `exit-code` and `verified-patches`, writes the job summary and propagates the CLI exit status. Set `items: 'true'` in place of `split` to use declarations. Use an artifact step with `if: always()` to preserve the report after a failure. Supply `baseline` instead of `from` for separate directories, or `witness` instead of `probe` for an existing comparison.
