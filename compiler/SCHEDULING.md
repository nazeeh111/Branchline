# Does a higher cache hit count reduce CPU time?

A small change to the order in which we visit configurations made rustc load **7,958 more type-check results** in this study. The median improvement in verified verdicts per CPU-hour was **4.1%** against the same traced engine with its original ordering. An ordinary Cargo control with precomputed groups was faster in every workload. This experiment measures the limits of our current implementation on real library code.

[Profiles and Cargo audits](https://github.com/nazeeh111/Branchline/actions/runs/52510905409) · [Timing trials](https://github.com/nazeeh111/Branchline/actions/runs/52515268487) · [Pinned data](../releases/v0.5.0/studies.json) · [Run the driver](README.md#follow-a-function-across-whole-library-builds)

## Change the order, keep the validity rule

Each plan specifies downstream libraries, targets, revisions and supported local feature requests. [The wrapper](../src/compiler/owners.rs) selects the normal client library in Cargo's actual compilation and leaves other crates alone. [The driver](owners.rs) records the compiler's dependency-node key and separate fingerprints of type-check and borrow-check results for each eligible source function. A key identifies a query input. It cannot establish that its answer is still valid.

For every supported region the [engine](../src/engine.rs) selects one pending request. The first request minimizes the number of enabled flags, then the numeric mask. With `--locality`, later requests minimize the number of flags changed relative to the last chosen request for that client and target, breaking ties by the numeric mask of changed flags. For example, after `a,b` the engine prefers `a` to `c` when those are the only choices. [The decision diagram](../src/guard.rs) finds this minimum without enumerating the powerset. The rule uses requested flags. It cannot know the eventual Cargo closure in advance.

The order affects neither the support condition nor the [local feature equivalence rule](../docs/design.md#equivalent-project-features). An observation covers its checked request or a demonstrated equivalence class, intersected with pending support. A recorded compiler result carries that region, revision, target and client. Unobserved functions stay distinct from observed answers. Each successive compiler session still relies on [rustc's incremental validation](https://rustc-dev-guide.rust-lang.org/queries/incremental-compilation-in-detail.html). Branchline never imports a reference from an earlier session or instructs rustc to trust a key or result hash. With a finite check budget, changing order can change which requests remain unresolved.

## Count actual provider executions

We used [four workloads](../evaluation/projects/cases.json) with nightly-2026-03-05 on x86-64 Linux. Each mode covered 344 requested verdicts, 80 effective library builds and eight failures, all in the middle `prost-types` revision. In **fresh**, each primary build gets an empty incremental directory. **Shared** keeps one per client and target across requests and revisions. **Locality** shares it and changes the visit order. All three trace functions and group equivalent requests.

| Workload | Requests | Effective builds | Observations per mode | Shared loads | Locality loads |
|---|---:|---:|---:|---:|---:|
| syn with defaults | 256 | 8 | 9,540 | 1,881 | 2,407 |
| syn without defaults | 32 | 32 | 15,452 | 4,588 | 7,746 |
| serde_json | 32 | 16 | 13,552 | 3,553 | 6,013 |
| prost-reflect | 24 | 24 | 9,936 | 3,423 | 5,237 |
| **Total** | **344** | **80** | **48,480** | **13,445** | **21,403** |

An observation is a function in one successful primary compilation. The same function can appear many times. We skipped 40,300 expanded or dummy-span functions and 18,502 other bodies per mode. No compilation hit the 8,192 function limit with any omitted for space. Failing builds supply diagnostics but no positive function observations.

| Mode | Type checks computed | Type checks loaded | Borrow checks computed | Requested flag flips | Effective flag flips |
|---|---:|---:|---:|---:|---:|
| Fresh | 48,480 | 0 | 48,480 | 152 | 231 |
| Shared | 35,035 | 13,445 | 48,480 | 152 | 231 |
| Locality | 27,077 | 21,403 | 48,480 | 71 | 116 |

[The driver](owners.rs) constructs the mapping from dependency-node keys to [rustc's pinned definition paths](https://github.com/rust-lang/rust/blob/b90dc1e597db0bbc0cab0eccb39747b1a9d7e607/compiler/rustc_query_impl/src/profiling_support.rs#L36-L88), including disambiguators. [The independent Python reader](../evaluation/owner_events.py) uses that mapping to compare rustc's raw provider and disk-load events against the driver's observations in the same invocation. It checks path uniqueness, crate and terminal function name. The key-to-path association still depends on the driver. Two methods with the same name and event counts could be swapped without the compact audit noticing. A green dependency node alone does not count as a load. Some green queries still execute their provider.

Of 21,403 locality loads, 21,170 had the same key and type-check fingerprint in the immediately preceding observed build. Of the paired loads, 20,165 crossed different effective feature sets and 1,005 crossed revisions. Those labels are independent tests. After a failed build or when the key is absent in the preceding build, no earlier source is assigned. We leave 233 loads unpaired. In shared order 13,260 were paired and 185 unpaired. An adjacent match is evidence of continuity, without establishing which past session originally computed the value.

[The checker](client_study.py) also compares statuses, diagnostics by code, resolved features and every recorded function identity and pair of result fingerprints against fresh compilations. It independently rechecks all 344 verdicts per mode with ordinary Cargo, verifies the order, and rejects discrepancies. The [archives](../releases/v0.5.0/README.md) retain compact per-key evidence. Raw measureme files are processed during collection. To re-examine raw events run a new collection. Matching hashes are empirical evidence for these builds, subject to compiler correctness and fingerprint collisions.

## Time the whole check

[Four trials](schedule.py) rotate fresh, shared, locality and a grouped Cargo control through each position. Each mode follows every other mode once. We time a release build of the CLI, including tracing, reporting, failure confirmation and reduction but excluding the self-profiler, full independent audit and initial source preparation. Each trial uses a fresh target directory per arm. The [control](../evaluation/projects/control.py) receives Cargo's grouping before timing and checks each distinct build. It does not produce function traces or reduced witnesses. Each trial's verifier checks results against the control. These comparisons include different amounts of analysis work.

| Workload | Locality / fresh | Locality / shared | Locality / grouped Cargo |
|---|---:|---:|---:|
| syn with defaults | 1.011× | 0.997× | 0.577× |
| syn without defaults | 1.063× | 1.073× | 0.579× |
| serde_json | 1.090× | 1.072× | 0.627× |
| prost-reflect | 1.042× | 1.028× | 0.465× |
| **All four** | **1.049×** | **1.041×** | **0.522×** |

The primary comparison is locality against shared. Fresh and grouped Cargo are secondary comparisons. The input inventory, preliminary resolution for the control, independent verification and archive handling are outside the timed commands. A trace can establish internal consistency, but the cost still has to be trusted or measured again.

Each ratio is the median of four paired throughput ratios. Coverage is equal, so we divide control CPU seconds by locality CPU seconds. To pool, sum child user and system CPU time across workloads within each trial number before dividing. These are separate runners and the pooled figure describes this workload mix. The four pooled locality/shared ratios span 1.030–1.058. The median absolute rates were 11,283 verdicts per CPU-hour for locality, 10,779 for shared, 10,750 for fresh and 21,643 for grouped Cargo. A verdict counts one requested assignment on one revision, including equivalent requests. Repeated trials are measurements of the same workloads. Four trials cannot establish general performance.

## Repeat the checks

Use `python3 compiler/aggregate.py` with the tracked [query counts](../releases/v0.5.0/owners.json) and [CPU seconds](../releases/v0.5.0/timing.json) to reproduce the totals. To verify all individual records, follow [the archive instructions](../releases/v0.5.0/README.md#verify-the-downloads). To inspect one extracted observation ZIP in a fresh directory, substitute its path for `work/observed` below.

```sh
python3 -B compiler/client_study.py syn-defaults work/observed
branchline owners work/observed/locality --html functions.html
```

Run `python3 -B compiler/schedule.py syn-explicit work/sample` to verify an extracted scheduling archive for syn without defaults. For new measurements, use the [profiling](../.github/workflows/client-owners.yml) and [timing](../.github/workflows/locality.yml) workflows or build the [local driver](README.md#run-the-compiler-experiment), keep the same nightly active and run the following in a trusted Linux environment. The corpus preparation fetches checksummed public packages. Review dependencies before compiling them.

```sh
cargo build --release --locked --bin branchline
for case in syn-defaults syn-explicit serde-json prost-reflect
do
  python3 -Bu compiler/client_study.py "$case" "work/owners-$case" \
    --binary target/release/branchline --driver target/branchline-driver
  python3 -Bu compiler/schedule.py "$case" "work/timing-$case" \
    --binary target/release/branchline --driver target/branchline-driver
done
```

For the exact collectors and build flags from each experiment, use the respective [recorded commits](../releases/v0.5.0/studies.json). The profiler run used a debug CLI. The timing run used a release CLI.
