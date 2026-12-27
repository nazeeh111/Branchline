//! Reduced ordered decision diagrams. Variables are in manifest order.
//! Terminals 0 and 1 are implicit. Every nonterminal points backwards.
use crate::Result;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;

pub type Id = usize;
pub const NO: Id = 0;
pub const YES: Id = 1;

#[derive(Clone, Copy, Serialize, Deserialize, Debug, Hash, Eq, PartialEq)]
pub struct Node {
    pub var: usize,
    pub off: Id,
    pub on: Id,
}

#[derive(Default)]
pub struct Bdd {
    names: Vec<String>,
    pub nodes: Vec<Node>,
    unique: HashMap<Node, Id>,
    cache: HashMap<(bool, Id, Id), Id>,
    neg: HashMap<Id, Id>,
    // Counts cover only the suffix that starts at each node's variable.
    counts: Vec<u64>,
    nearest: Vec<Option<u64>>,
}

impl Bdd {
    pub fn new(names: &[String]) -> Self {
        assert!(names.len() <= 60);
        Self {
            names: names.to_vec(),
            counts: vec![0, 1],
            nearest: vec![None, Some(0)],
            neg: HashMap::from([(NO, YES), (YES, NO)]),
            ..Default::default()
        }
    }

    fn level(&self, i: Id) -> usize {
        if i < 2 {
            self.names.len()
        } else {
            self.nodes[i - 2].var
        }
    }

    pub fn mk(&mut self, var: usize, off: Id, on: Id) -> Id {
        if off == on {
            return off;
        }
        let node = Node { var, off, on };
        if let Some(&id) = self.unique.get(&node) {
            return id;
        }
        debug_assert!(var < self.level(off) && var < self.level(on));
        let id = self.nodes.len() + 2;
        let count = |child| self.counts[child] << (self.level(child) - var - 1);
        self.counts.push(count(off) + count(on));
        let best = self.nearest[off]
            .into_iter()
            .chain(self.nearest[on].map(|n| n | (1 << var)))
            .min_by_key(|n| (n.count_ones(), *n));
        self.nearest.push(best);
        self.nodes.push(node);
        self.unique.insert(node, id);
        id
    }

    pub fn var(&mut self, i: usize) -> Id {
        self.mk(i, NO, YES)
    }
    pub fn not(&mut self, id: Id) -> Id {
        if let Some(&i) = self.neg.get(&id) {
            return i;
        }
        let n = self.nodes[id - 2];
        let a = self.not(n.off);
        let b = self.not(n.on);
        let inv = self.mk(n.var, a, b);
        self.neg.insert(inv, id);
        self.neg.insert(id, inv);
        inv
    }
    pub fn and(&mut self, a: Id, b: Id) -> Id {
        self.apply(false, a, b)
    }
    pub fn or(&mut self, a: Id, b: Id) -> Id {
        self.apply(true, a, b)
    }
    pub fn minus(&mut self, a: Id, b: Id) -> Id {
        let other = self.not(b);
        self.and(a, other)
    }

    fn apply(&mut self, union: bool, a: Id, b: Id) -> Id {
        let (a, b) = if a > b { (b, a) } else { (a, b) };
        if a == b || a == usize::from(union) {
            return a;
        }
        if a < 2 {
            return b;
        }
        let key = (union, a, b);
        if let Some(&id) = self.cache.get(&key) {
            return id;
        }
        let v = self.level(a).min(self.level(b));
        let split = |i: Id| {
            let n = self.nodes[i - 2];
            if n.var == v {
                (n.off, n.on)
            } else {
                (i, i)
            }
        };
        let ((a0, a1), (b0, b1)) = (split(a), split(b));
        let lo = self.apply(union, a0, b0);
        let hi = self.apply(union, a1, b1);
        let id = self.mk(v, lo, hi);
        self.cache.insert(key, id);
        id
    }

    pub fn count(&self, id: Id) -> u64 {
        self.counts[id] << self.level(id)
    }
    pub fn minimum(&self, id: Id) -> Option<u64> {
        self.nearest[id]
    }
    pub fn features(&self, mask: u64) -> Vec<String> {
        self.names
            .iter()
            .enumerate()
            .filter(|(i, _)| mask & (1 << i) != 0)
            .map(|(_, n)| n.clone())
            .collect()
    }
    pub fn holds(&self, mut id: Id, mask: u64) -> bool {
        while id >= 2 {
            let n = self.nodes[id - 2];
            id = if mask & (1 << n.var) == 0 {
                n.off
            } else {
                n.on
            };
        }
        id == YES
    }
    pub fn point(&mut self, mask: u64) -> Id {
        let mut b = YES;
        for i in (0..self.names.len()).rev() {
            b = if mask & (1 << i) == 0 {
                self.mk(i, b, NO)
            } else {
                self.mk(i, NO, b)
            };
        }
        b
    }
    /// Drop a flag only when existentially forgetting it preserves every
    /// verdict on the declared support. The result need not be a shortest formula.
    pub fn within(&mut self, set: Id, support: Id) -> Id {
        fn forget(b: &mut Bdd, g: Id, var: usize, memo: &mut HashMap<Id, Id>) -> Id {
            if b.level(g) > var {
                return g;
            }
            if let Some(&known) = memo.get(&g) {
                return known;
            }
            let n = b.nodes[g - 2];
            let value = if n.var == var {
                b.or(n.off, n.on)
            } else {
                let lo = forget(b, n.off, var, memo);
                let hi = forget(b, n.on, var, memo);
                b.mk(n.var, lo, hi)
            };
            memo.insert(g, value);
            value
        }
        if support == YES || set == NO {
            return set;
        }
        let mut out = set;
        for i in 0..self.names.len() {
            let possible = forget(self, out, i, &mut HashMap::new());
            if self.and(possible, support) == set {
                out = possible;
            }
        }
        out
    }

    /// Shortest Hamming edit to a satisfying assignment. Variables absent
    /// on the chosen path retain the caller's value.
    pub fn closest(&self, goal: Id, current: u64) -> Option<u64> {
        let mut flips = vec![None, Some(0u64)];
        for n in self.nodes.iter().take(goal.saturating_sub(1)) {
            let mask = 1 << n.var;
            let (keep, change) = if current & mask == 0 {
                (n.off, n.on)
            } else {
                (n.on, n.off)
            };
            let best = flips[keep]
                .into_iter()
                .chain(flips[change].map(|x| x | mask))
                .min_by_key(|v| (v.count_ones(), *v));
            flips.push(best);
        }
        flips[goal].map(|delta| current ^ delta)
    }

    pub fn expression(&self, id: Id) -> String {
        fn print(diagram: &Bdd, id: Id, left: &mut usize) -> String {
            if id < 2 {
                return (id == YES).to_string();
            }
            if *left == 0 {
                return format!("@{id}");
            }
            *left -= 1;
            let Node { var, off, on } = diagram.nodes[id - 2];
            let x = &diagram.names[var];
            match (off, on) {
                (NO, YES) => x.clone(),
                (YES, NO) => format!("!{x}"),
                (NO, _) => format!("({x} && {})", print(diagram, on, left)),
                (_, NO) => format!("(!{x} && {})", print(diagram, off, left)),
                (YES, _) => format!("(!{x} || {})", print(diagram, on, left)),
                (_, YES) => format!("({x} || {})", print(diagram, off, left)),
                _ => format!(
                    "(({x} && {}) || (!{x} && {}))",
                    print(diagram, on, left),
                    print(diagram, off, left)
                ),
            }
        }
        print(self, id, &mut 32)
    }

    pub fn parse(&mut self, text: &str) -> Result<Id> {
        let mut input = Parser {
            bdd: self,
            rest: text,
        };
        let id = input.expr(0)?;
        if !input.rest.trim().is_empty() {
            return Err(format!("unexpected token in guard {text:?} near {:?}", input.rest).into());
        }
        Ok(id)
    }
}

struct Parser<'a> {
    bdd: &'a mut Bdd,
    rest: &'a str,
}

impl Parser<'_> {
    fn eat(&mut self, token: &str) -> bool {
        if let Some(rest) = self.rest.trim_start().strip_prefix(token) {
            self.rest = rest;
            true
        } else {
            false
        }
    }
    fn expr(&mut self, depth: usize) -> Result<Id> {
        let mut acc = self.term(depth)?;
        while self.eat("||") {
            let term = self.term(depth)?;
            acc = self.bdd.or(acc, term);
        }
        Ok(acc)
    }
    fn term(&mut self, depth: usize) -> Result<Id> {
        let mut acc = self.atom(depth)?;
        while self.eat("&&") {
            let next = self.atom(depth)?;
            acc = self.bdd.and(acc, next);
        }
        Ok(acc)
    }
    fn atom(&mut self, depth: usize) -> Result<Id> {
        if depth > 64 {
            return Err("excessive guard nesting".into());
        }
        if self.eat("!") {
            let x = self.atom(depth + 1)?;
            return Ok(self.bdd.not(x));
        }
        if self.eat("(") {
            let x = self.expr(depth + 1)?;
            if !self.eat(")") {
                return Err("missing ')' in guard".into());
            }
            return Ok(x);
        }
        let s = self.rest.trim_start();
        let len = s
            .bytes()
            .take_while(|c| c.is_ascii_alphanumeric() || b"_-+.".contains(c))
            .count();
        if len == 0 {
            return Err(format!("expected feature name near {s:?}").into());
        }
        self.rest = &s[len..];
        let atom = &s[..len];
        match atom {
            "true" => Ok(YES),
            "false" => Ok(NO),
            _ => {
                let i = self
                    .bdd
                    .names
                    .iter()
                    .position(|n| n == atom)
                    .ok_or_else(|| format!("unknown feature {atom:?}"))?;
                Ok(self.bdd.var(i))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exhaustive_pair_algebra() {
        let mut b = Bdd::new(&["x".into(), "y".into(), "z".into()]);
        // All 256 functions of 3 variables, including sparse and skipped levels.
        let mut roots = vec![];
        for set in 0u32..256 {
            let mut id = NO;
            for v in 0..8 {
                if set & (1 << v) != 0 {
                    let p = b.point(v);
                    id = b.or(id, p);
                }
            }
            assert_eq!(b.count(id), set.count_ones() as u64);
            assert_eq!(
                b.minimum(id),
                (0u64..8)
                    .filter(|v| set & (1 << v) != 0)
                    .min_by_key(|v| (v.count_ones(), *v))
            );
            assert_eq!(b.parse(&b.expression(id)).unwrap(), id);
            roots.push(id);
        }
        for a in 0..256 {
            assert_eq!(b.not(roots[a]), roots[!a & 255]);
            for c in 0..256 {
                assert_eq!(b.and(roots[a], roots[c]), roots[a & c]);
                assert_eq!(b.or(roots[a], roots[c]), roots[a | c]);
                assert_eq!(b.minus(roots[a], roots[c]), roots[a & !c]);
            }
        }
    }
    #[test]
    fn explanation_is_relative_to_support_and_uses_shortest_flips() {
        let mut b = Bdd::new(&["a".into(), "b".into(), "c".into()]);
        let policy = b.parse("!b || c").unwrap();
        let issue = b.parse("a && (!b || c)").unwrap();
        let formula = b.within(issue, policy);
        assert_eq!(formula, b.var(0));
        for i in 0..8 {
            assert_eq!(b.holds(issue, i), b.holds(formula, i) && b.holds(policy, i));
            let nearest = (0..8)
                .filter(|&j| b.holds(issue, j))
                .min_by_key(|&j| ((j ^ i).count_ones(), j ^ i));
            assert_eq!(b.closest(issue, i), nearest);
        }
        assert_eq!(b.closest(NO, 2), None);
    }
    #[test]
    fn precedence_and_errors() {
        let mut b = Bdd::new(&["x".into(), "y".into(), "z".into()]);
        let r = b.parse("!x || y && z").unwrap();
        for v in 0..8 {
            assert_eq!(b.holds(r, v), v & 1 == 0 || v & 6 == 6);
        }
        for bad in [
            "",
            "()",
            "undefined",
            "x y",
            "x & y",
            "!",
            "x ||",
            "x)",
            "(x",
            "x:y",
        ] {
            assert!(b.parse(bad).is_err());
        }
    }
}
