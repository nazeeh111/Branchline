# A passing build can change an ordering

The [test client](priority/src/lib.rs) compares versions with their build metadata.
With `metadata` enabled, rustc selected `Priority::cmp_precedence` in the client against
semver 1.0.16. Against 1.0.26 it selected `semver::Version::cmp_precedence`.
Both calls return `std::cmp::Ordering`.

```diff
- return a.cmp_precedence(&b);
+ return Priority::cmp_precedence(&a, &b);
```

Each row comes from the [same executable source](compare.rs). Bold entries
mark a changed result. The last two columns show the candidate with the
generated client patch and after undoing it. All eight remaining programs,
including every build with `metadata` disabled, matched the baseline on every row.

| Left | Right | 1.0.16 | 1.0.26 | Patched | Reversed |
| --- | --- | --- | --- | --- | --- |
| `1.0.0` | `1.0.0` | Equal | Equal | Equal | Equal |
| `1.0.0` | `1.0.0+a` | Less | **Equal** | Less | Equal |
| `1.0.0` | `1.0.0+b` | Less | **Equal** | Less | Equal |
| `1.0.0` | `1.0.0-rc.1` | Greater | Greater | Greater | Greater |
| `1.0.0` | `1.0.1` | Less | Less | Less | Less |
| `1.0.0+a` | `1.0.0` | Greater | **Equal** | Greater | Equal |
| `1.0.0+a` | `1.0.0+a` | Equal | Equal | Equal | Equal |
| `1.0.0+a` | `1.0.0+b` | Less | **Equal** | Less | Equal |
| `1.0.0+a` | `1.0.0-rc.1` | Greater | Greater | Greater | Greater |
| `1.0.0+a` | `1.0.1` | Less | Less | Less | Less |
| `1.0.0+b` | `1.0.0` | Greater | **Equal** | Greater | Equal |
| `1.0.0+b` | `1.0.0+a` | Greater | **Equal** | Greater | Equal |
| `1.0.0+b` | `1.0.0+b` | Equal | Equal | Equal | Equal |
| `1.0.0+b` | `1.0.0-rc.1` | Greater | Greater | Greater | Greater |
| `1.0.0+b` | `1.0.1` | Less | Less | Less | Less |
| `1.0.0-rc.1` | `1.0.0` | Less | Less | Less | Less |
| `1.0.0-rc.1` | `1.0.0+a` | Less | Less | Less | Less |
| `1.0.0-rc.1` | `1.0.0+b` | Less | Less | Less | Less |
| `1.0.0-rc.1` | `1.0.0-rc.1` | Equal | Equal | Equal | Equal |
| `1.0.0-rc.1` | `1.0.1` | Less | Less | Less | Less |
| `1.0.1` | `1.0.0` | Greater | Greater | Greater | Greater |
| `1.0.1` | `1.0.0+a` | Greater | Greater | Greater | Greater |
| `1.0.1` | `1.0.0+b` | Greater | Greater | Greater | Greater |
| `1.0.1` | `1.0.0-rc.1` | Greater | Greater | Greater | Greater |
| `1.0.1` | `1.0.1` | Equal | Equal | Equal | Equal |

These are observations on a constructed client. The library intentionally
ignores build metadata for precedence. [Reproduce the experiment](../../docs/dispatch.md#reproduce-the-experiments).
