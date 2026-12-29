# Inspect a type change without installing nightly

A call to `slot()` appears unchanged. Each of the 36 supported original builds still passes. The recorded type-check answer has a different fingerprint on four of the 24 requests for that function. The extra clients add a `u16` type requirement and demonstrate a real Cargo error in the narrower case.

Use the 0.4 CLI or later from the repository root.

```sh
branchline values evaluation/typed-pulse 0
branchline trace evaluation/typed-pulse 0 --html values.html
python3 evaluation/verify.py evaluation/typed-pulse --replay
```

The first two commands read only the recorded result. The last needs Cargo and checks the two [generated projects](witnesses) on each side. It leaves the original [input plan](../../examples/pulse/observed.json) untouched.

[Run and provider evidence](https://github.com/nazeeh111/Branchline/actions/runs/52425342470) · [Method and limits](../results/query-values/README.md) · [Raw archive](https://github.com/nazeeh111/Branchline/releases/download/v0.4.0/branchline-0.4.0-values.zip)

The data files are the contents of `typed-pulse` in the archive except for the HTML page, which the second command rebuilds. Importing a result based solely on a matching fingerprint would be unsound. Only rustc decides whether to reuse a compiler value.
