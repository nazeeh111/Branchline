# When an upgrade stops enabling a shared dependency feature

Cargo can unify the features requested for a dependency by several libraries. A client can accidentally rely on an unrelated crate requesting a feature on its behalf. When that request disappears, the original client may fail with the new graph even if each updated dependency compiles on its own.

[The Cargo resolver](https://doc.rust-lang.org/cargo/reference/resolver.html#features) separates some build, platform and development units. A feature name in a manifest alone is insufficient evidence. [Cargo’s compatibility guide](https://doc.rust-lang.org/cargo/reference/semver.html#cargo) also distinguishes changes to dependency features from removal of a named feature that a client requests.

[Read the eleven failures and the negative results](FINDINGS.md) or [open the 43 Cargo projects](https://github.com/nazeeh111/Branchline/releases/download/v0.5.0/branchline-0.5.0-cases.zip). The [five archived data sets](FINDINGS.md#check-the-evidence-offline) include failed baselines and unresolved cases.

## Search

Use the [fixed crates.io index snapshot](https://github.com/rust-lang/crates.io-index/tree/4a70fd703b7f5ed3b6b5b1fa505f1cd9bc9be5a4). The complete index has 428,701 package entries and 4,277,704 version records, including versions outside the study window. Both passes hash the member names and file digests in archive order. The script reads the compressed stream with no path extraction. Use Python 3.12 or newer.

```sh
mkdir -p work
curl -fL https://codeload.github.com/rust-lang/crates.io-index/tar.gz/4a70fd703b7f5ed3b6b5b1fa505f1cd9bc9be5a4 -o work/index.tar.gz
python3 evaluation/unification/index_scan.py work/index.tar.gz --out work/hypotheses.json
```

[The scanner](index_scan.py) sorts stable, non-yanked releases before 2026 by version. It compares successive compatible versions in publication order when the newer one appeared from 2020 through 2025. It skips old manifests with over 250 dependency records. It considers changes to declared and implicit features, and default-enabled requests for the named features at the top of the script. It only approximates active dependencies. It omits target-conditional dependencies, non-normal edges and some complex or renamed requests. Downstream selection uses simple caret requirements admitting both versions, published before the upgrade during the same study window. It keeps the most recent matching downstream release per hypothesis key.

The search produced 10,678 transitions across 7,841 upstream packages with at least one signal. Of 3,352 matched hypotheses, 1,847 involve feature names that disappeared. Such a requirement can keep the resolver on an older version. The other 1,505 involve a possible change to the features of a shared dependency. These are leads. A single release can give rise to many leads, and a lead is not a demonstrated regression.

## Selected clients

The [selected sample](selection.json) includes every matched `serde/derive` contribution with upstream defaults enabled and at most nine apparent active normal dependencies of the client. We chose this focused sample after inspecting some names in the registry. It is exploratory, with no claim of prevalence. The [initial control](resolve.py) reads the checksummed client, old library and new library from crates.io and runs `cargo tree` without compiling the sources. A pin with no features forces the proposed version, while the normal tree must show an active two-edge path via the unmodified client. Comparison requires the same client feature list and the same selected serde version. The loss of `derive` is a reason to run a compiler test. It is insufficient to conclude the program used that feature.

To repeat current resolution from a machine with a network connection and Cargo 1.94.0, run `python3 evaluation/unification/resolve.py work/resolve`. Each resolution records its actual lockfile. Registry resolution beyond the three checked endpoints can change with time. A new result may therefore differ from the archived observation.
