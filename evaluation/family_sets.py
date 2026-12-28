"""Boolean sets with packed truth tables under high-to-low decision nodes.

Different representation and variable order from the Rust implementation.
Nonnegative handles are bit vectors over the first eight variables. Negative
handles are interned decisions over the remaining variables. Bit i of a
leaf is the answer for assignment i of its low variables.
"""

import ast
import re
from functools import reduce
from operator import and_, or_, xor


class Sets:
    def __init__(self, names, limit=1_000_000):
        self.names = names
        self.bits = min(8, len(names))
        self.all = (1 << (1 << self.bits)) - 1
        self.nodes = {}
        self.reverse = {}
        self.operations = {}
        self.statistics = {}
        self.limit = limit
        self.variables = {}
        for i, name in enumerate(names):
            if name in self.variables or name in ("true", "false"):
                raise ValueError("duplicate or reserved feature")
            self.variables[name] = (
                sum(1 << m for m in range(1 << self.bits) if m & (1 << i))
                if i < self.bits
                else self.node(i, 0, self.all)
            )

    def node(self, bit, off, on):
        if off == on:
            return off
        key = (bit, off, on)
        if key not in self.nodes:
            if len(self.nodes) >= self.limit:
                raise ValueError("independent set node limit exceeded")
            token = -(len(self.nodes) + 1)
            self.nodes[key] = token
            self.reverse[token] = key
        return self.nodes[key]

    def binary(self, op, a, b):
        if a >= 0 and b >= 0:
            return op(a, b)
        if a == b:
            return 0 if op is xor else a
        a, b = sorted((a, b))
        key = (op, a, b)
        if key not in self.operations:
            if len(self.operations) >= self.limit:
                raise ValueError("independent set operation limit exceeded")
            i, left, right = self.reverse[a]
            j, low, high = self.reverse[b] if b < 0 else (-1, b, b)
            if i < j:
                left = right = a
            elif i > j:
                low = high = b
            self.operations[key] = self.node(
                max(i, j), self.binary(op, left, low), self.binary(op, right, high)
            )
        return self.operations[key]

    def intersect(self, a, b):
        return self.binary(and_, a, b)

    def union(self, *args):
        return reduce(lambda a, b: self.binary(or_, a, b), args, 0)

    def complement(self, a):
        return self.binary(xor, self.all, a)

    def minus(self, a, b):
        return self.intersect(a, self.complement(b))

    def formula(self, text, nodes=None):
        # Map all identifiers to generated names before Python parsing. The
        # resulting tree is interpreted over sets and is never compiled or run.
        tokens = re.findall(r"@[0-9]+|[A-Za-z0-9_+.-]+|&&|\|\||[()!]", text)
        if "".join(tokens) != "".join(text.split()) or not 0 < len(tokens) <= 16384:
            raise ValueError("malformed or overlarge formula")
        syntax = {"||": "or", "&&": "and", "!": "not", "(": "(", ")": ")"}
        literals = {"true": self.all, "false": 0, **self.variables}
        for token in tokens:
            if token.startswith("@"):
                ref = int(token[1:])
                if nodes is None or ref >= len(nodes):
                    raise ValueError("unbound decision reference")
                literals[token] = nodes[ref]
            elif token not in syntax and token not in literals:
                raise ValueError("unknown feature in formula")
        table = {f"x{i}": literals[t] for i, t in enumerate(tokens) if t not in syntax}
        code = " ".join(syntax.get(t, f"x{i}") for i, t in enumerate(tokens))

        def walk(node):
            if isinstance(node, ast.Name):
                return table[node.id]
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
                return self.complement(walk(node.operand))
            if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
                op = self.intersect if isinstance(node.op, ast.And) else self.union
                return reduce(op, map(walk, node.values))
            raise ValueError("unexpected syntax in Boolean formula")

        return walk(ast.parse(code, mode="eval").body)

    def translate(self, rows):
        result = [0, self.all]
        seen = set()
        order = [len(self.names)] * 2
        for r in rows:
            i, lo, hi = r["var"], r["off"], r["on"]
            if not (
                all(type(x) is int for x in (i, lo, hi))
                and 0 <= i < len(self.names)
                and lo != hi
                and 0 <= min(lo, hi)
                and max(lo, hi) < len(result)
                and i < min(order[lo], order[hi])
                and (i, lo, hi) not in seen
            ):
                raise ValueError("invalid decision table")
            seen.add((i, lo, hi))
            order.append(i)
            v = self.variables[self.names[i]]
            result.append(self.union(self.minus(result[lo], v), self.intersect(result[hi], v)))
        return result

    def stats(self, value, width=None):
        """Return exact population and the smallest (fewest flags, mask) witness."""
        if width is None:
            width = len(self.names)
        key = (value, width)
        if key not in self.statistics:
            if value >= 0:
                count = value.bit_count() << (width - self.bits)
                choices = (m for m in range(1 << self.bits) if value >> m & 1)
            else:
                bit, lo, hi = self.reverse[value]
                n, a = self.stats(lo, bit)
                m, b = self.stats(hi, bit)
                count = (m + n) << (width - bit - 1)
                choices = [x for x in (a, None if b is None else b | (1 << bit)) if x is not None]
            best = min(choices, key=lambda x: (x.bit_count(), x), default=None)
            self.statistics[key] = count, best
        return self.statistics[key]

    def flags(self, mask):
        return sorted(n for i, n in enumerate(self.names) if mask & (1 << i))

    def contains(self, value, mask):
        while value < 0:
            bit, lo, hi = self.reverse[value]
            value = hi if mask & (1 << bit) else lo
        return bool(value & (1 << (mask & ((1 << self.bits) - 1))))
