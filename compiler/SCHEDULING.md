# Does a higher cache hit count reduce CPU time?

This experiment uses the four pinned [complete-library inputs](../evaluation/projects/cases.json). All arms see the same library versions, dependency bytes, host, feature policy and compiler. A trial is one pass through four arms. All start with separate empty targets. The four orders in [schedule.py](schedule.py) put every arm in every position exactly once and cover every distinct ordered neighbor pair.

* **Grouped Cargo** gets the resolved feature equivalence classes up front. It checks one representative per class with ordinary Cargo, using one target across releases. The cost of finding the classes is outside its timer.
* **Fresh** traces every selected function using a separate incremental cache per effective build.
* **Shared** reuses one incremental cache per client and target. It chooses the pending request with the fewest enabled flags, breaking ties by numerical mask.
* **Locality** uses the same cache partition as shared. Its next supported request minimizes the number of changed flags from its predecessor. Ties minimize the numerical mask of the changes. This choice continues across releases and requires no preliminary execution.

Each traced arm includes guarded classification, result fingerprinting, witness work and reporting. The timed runs omit self-profiling and the full audit. In a separate instrumented run [client_study.py](client_study.py) checks every assignment with ordinary Cargo, counts provider and load events and compares function identity and answers across schedules. Both experiments charge every active comparison, including failed and recovered releases.

The numerator is the total number of classified release and feature assignments, fixed across arms. The denominator is the user plus system time of each command and its reaped children in CPU-hours. The primary estimate is the median paired shared CPU time divided by locality CPU time across the four rotations. A ratio above one means locality covered more assignments per CPU-hour. Fresh and grouped Cargo are secondary comparisons. Each case is reported separately, including slowdowns. Four rotations on hosted machines do not establish a population-level speedup.

The input inventory, resolution, verifier, witness rechecks and archive handling are outside the timed commands. The verifier rejects a differing compiler, changed source hash when measured, missing class, incorrect event, divergent verdict, inconsistent query result, malformed timing or missing trial. A saved measurement is evidence of the recorded run. The elapsed time itself requires trusting or repeating the measurement.

Run the [hosted recipe](../.github/workflows/locality.yml) from a trusted checkout. On a prepared machine run `python3 compiler/schedule.py syn-explicit work/sample --binary target/release/branchline --driver target/branchline-driver`. Omit both binary arguments to check an existing result with Python alone.
