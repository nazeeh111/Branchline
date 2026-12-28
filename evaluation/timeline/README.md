# Which release introduced the failure?

The [original discovery run](../holdout/FINDINGS.md) found 17 generated clients that passed on an older library version and failed on a newer one. The [history study](https://github.com/nazeeh111/Branchline/actions/runs/52318578764) then used the same published v0.2.0 executable to check each intervening three-number release, including both endpoints. It did not assume failures would persist after the first appearance.

[**See the seven intervals and all client histories**](RESULTS.md)

For example, all three [memchr clients](results/memchr/receipt.json) passed through 2.5.0. Their first E0308 appeared in 2.6.0 and recurred in every tested release through 2.7.6. The [plan](results/memchr/plan.json) makes a single local edit selectable by a flag called `borrow`. With the flag off, the generated program calls `value.clone()`. With it on, the program keeps `value`, which already has the intended reference type. Both paths keep the same library feature settings.

**All 17 original baselines warned.** An additional locked Cargo check per baseline recorded `noop_method_call`. A project that promoted warnings to errors could already have rejected the original source. The warning is a useful signal for finding a risky call even before a release. It also limits what these generated examples can tell us about real breakage.

## Counts and limits

- 111 library versions, 332 original client builds, and 332 with the direct reference. Branchline ran one independent Cargo audit per build with zero disagreements. All 169 failures in the original group reproduced with E0308. The direct-reference versions passed every check.
- The 169 failing combinations are repetitions across versions. The unit of discovery remains the original 17 generated clients and seven library pairs. The seven transitions are adjacent published versions in numerical order. They give bounds on where to investigate. They do not by themselves isolate a source commit.
- The [version inventory](versions.json) uses the [same registry snapshot](../holdout/spec.json) as the earlier study. Four releases that were yanked at that snapshot are included strictly for historical reconstruction. [The graph preparation run](https://github.com/nazeeh111/Branchline/actions/runs/52317228584) pinned the set of allowed dependencies for each library in [seven Cargo locks](locks). The dependency environment is reconstructed with modern Cargo.
- [The portable records](results) store the exact plans, reports, lint codes and per-client results. [The retained hashes](runs.json) identify the source run. Each job also generated and replayed the ordinary Cargo projects. Use the original [17 endpoint projects](../holdout/results) or repeat the run to create every intermediate witness.

## Reproduce

Check all the records with `python3 evaluation/timeline/summary.py` from the repository root. For a new experiment use x86-64 Linux, Rust 1.94.0, Python 3.12+ and [the verified v0.2.0 executable](../../releases/v0.2.0/README.md). The [workflow](../../.github/workflows/timeline.yml) shows the installation steps. Use an isolated environment appropriate for Rust build scripts and procedural macros.

```sh
export RUSTUP_TOOLCHAIN=1.94.0
python3 evaluation/timeline/check.py work/history --binary /path/to/branchline --case memchr
python3 evaluation/timeline/check.py work/history --case memchr
```

Omit `--case memchr` on both commands for the complete study. The first command fetches and verifies inputs, runs the comparisons and replays every failure. The second checks a saved report without running Rust.
