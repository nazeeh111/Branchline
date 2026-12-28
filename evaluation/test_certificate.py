#!/usr/bin/env python3
"""Use fully enumerated inputs as a differential control for the set operations."""

import json
import random
from pathlib import Path

from certificate import validate
from family_sets import Sets
from replay import require
from verify import expression
from verify import validate as enumerate_worlds

HERE = Path(__file__).resolve().parent


def algebra():
    rng = random.Random(422183)
    checks = 0
    for width in (0, 1, 3, 7, 8, 9, 10, 12):
        names = ["f" + str(i) for i in range(width)]
        space = Sets(names)
        masks = range(1 << width)
        flags = [set(space.flags(i)) for i in masks]
        atoms = names + ["false", "true"]

        def formula(depth):
            if depth == 0:
                return rng.choice(atoms)
            if rng.randrange(4) == 0:
                return "!(" + formula(depth - 1) + ")"
            return (
                "(" + formula(depth - 1) + rng.choice([" && ", " || "]) + formula(depth - 1) + ")"
            )

        for _ in range(18):
            a, b = formula(3), formula(3)
            x, y = space.formula(a), space.formula(b)
            c = {i for i in masks if expression(a, flags[i])}
            d = {i for i in masks if expression(b, flags[i])}
            for handle, expected in [
                (x, c),
                (y, d),
                (space.intersect(x, y), c & d),
                (space.union(x, y), c | d),
                (space.minus(x, y), c - d),
            ]:
                require(
                    {i for i in masks if space.contains(handle, i)} == expected, "incorrect set"
                )
                best = min(expected, key=lambda m: (m.bit_count(), m), default=None)
                require(space.stats(handle) == (len(expected), best), "count or minimum differs")
                checks += 1
    names = ["f" + str(i) for i in range(48)]
    wide = Sets(names)
    sparse = wide.formula("(f0 && f47) || (f8 && !f47)")
    # For each value of the top bit, one of the two lower bits is required.
    # Enumerate those three bits independently and account for 45 free choices.
    truth = [m for m in range(8) if (m & 1 and m & 4) or (m & 2 and not m & 4)]
    require(
        len(truth) == 4 and wide.stats(sparse) == (len(truth) << 45, 1 << 8),
        "high-bit count or minimum differs",
    )
    any_on = wide.formula(" || ".join(names))
    require(wide.stats(any_on) == ((1 << 48) - 1, 1), "incorrect skipped dimensions")
    require(wide.stats(wide.complement(any_on)) == (1, 0), "incorrect all-off case")
    return checks


def compare():
    totals = 0
    for name in ("arrayvec", "bytes", "once_cell", "once_cell-clean", "itoa"):
        for trial in range(1, 4):
            path = HERE / f"results/release/{name}-branchline-{trial}"
            symbolic = validate(path, HERE / f"plans/{name}.json")
            expanded = enumerate_worlds(path, [], False)
            counts = symbolic["counts"]
            require(
                counts["builds"] == sum(expanded["builds"].values())
                and counts["regressions"] == expanded["comparisons"].get("regressed", 0)
                and counts["unresolved_comparisons"] == expanded["comparisons"].get("unresolved", 0)
                and symbolic["witnesses"] == expanded["witnesses"],
                "symbolic and enumerated checks disagree",
            )
            totals += 1
    return totals


if __name__ == "__main__":
    print(json.dumps(dict(sets=algebra(), trial_reports=compare())))
