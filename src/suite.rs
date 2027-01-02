//! A minimum set of real downstream checks that distinguishes the recorded
//! alternatives. Unknown observations supply no pairwise evidence.
use crate::{
    frontier::{sequences, Sequence},
    guard::{Bdd, Id, NO},
    model::Plan,
    report, Result,
};
use serde_json::{json, Value};
use std::{cmp::Reverse, collections::BTreeMap, path::Path};

// 64 revisions, with only the strict upper triangle populated. The bit at
// (a,b) means that one *known* build passes for a and fails for b, or vice versa.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct Pairs([u64; 64]);

impl Pairs {
    const EMPTY: Self = Self([0; 64]);

    fn difference(pass: u64, fail: u64) -> Self {
        let mut pairs = Self::EMPTY;
        let mut known = pass | fail;
        while known != 0 {
            let i = known.trailing_zeros() as usize;
            let other = if pass & (1 << i) == 0 { pass } else { fail };
            pairs.0[i] = other & (u64::MAX << i);
            known &= known - 1;
        }
        pairs
    }

    fn contains(&self, a: usize, b: usize) -> bool {
        self.0[a.min(b)] & (1 << a.max(b)) != 0
    }

    fn count(&self) -> usize {
        self.0.iter().map(|v| v.count_ones() as usize).sum()
    }

    fn gain(&self, other: &Self) -> usize {
        self.0
            .iter()
            .zip(other.0.iter())
            .map(|(a, b)| (a & b).count_ones() as usize)
            .sum()
    }

    fn join(&mut self, other: &Self) {
        for (a, b) in self.0.iter_mut().zip(other.0.iter()) {
            *a |= *b;
        }
    }

    fn minus(&self, covered: &Self) -> Self {
        let mut result = *self;
        for (a, b) in result.0.iter_mut().zip(covered.0.iter()) {
            *a &= !*b;
        }
        result
    }

    fn each(&self, mut f: impl FnMut(usize, usize)) {
        for (i, &word) in self.0.iter().enumerate() {
            let mut v = word;
            while v != 0 {
                f(i, v.trailing_zeros() as usize);
                v &= v - 1;
            }
        }
    }

    // Each pair in the clique must receive different binary codewords.
    // Replacing every unknown by zero preserves each known distinction.
    fn information_bound(&self) -> usize {
        let mut clique = vec![];
        for i in 0..64 {
            if clique.iter().all(|&j| self.contains(j, i)) {
                clique.push(i);
            }
        }
        clique.len().next_power_of_two().ilog2() as usize
    }
}

#[derive(Debug, Default, Clone, Copy)]
struct Signature {
    pass: u64,
    fail: u64,
}
impl Signature {
    fn verdict(self, i: usize) -> &'static str {
        if self.pass & (1 << i) != 0 {
            "pass"
        } else if self.fail & (1 << i) != 0 {
            "fail"
        } else {
            "unknown"
        }
    }
}

#[derive(Debug, Clone, Copy)]
struct Test {
    series: usize,
    mask: u64,
    sig: Signature,
    pairs: Pairs,
}
impl Test {
    fn cost(&self) -> (u32, usize, u64) {
        (self.mask.count_ones(), self.series, self.mask)
    }
}

struct Collection {
    choices: Vec<Test>,
    incomplete: u64,
    regions: usize,
}

fn collect(series: &[Sequence], bdd: &mut Bdd) -> Result<Collection> {
    // This is a bound on distinct *outcomes*, independent of assignment count.
    // Refuse the operation if exact partitioning cannot finish within it.
    const MAX_REGIONS: usize = 65536;
    const MAX_CHOICES: usize = 4096;
    let mut regions = 0;
    let mut incomplete = 0;
    let mut representatives = BTreeMap::new();
    for (s, seq) in series.iter().enumerate() {
        let mut cells = vec![(seq.support, Signature::default())];
        for (i, state) in seq.states.iter().enumerate() {
            let mut next: Vec<(Id, Signature)> = vec![];
            let known = bdd.or(state.pass, state.fail);
            for (root, sig) in cells {
                let yes = bdd.and(root, state.pass);
                let no = bdd.and(root, state.fail);
                let gap = bdd.minus(root, known);
                if yes != NO {
                    next.push((
                        yes,
                        Signature {
                            pass: sig.pass | (1 << i),
                            ..sig
                        },
                    ));
                }
                if no != NO {
                    next.push((
                        no,
                        Signature {
                            fail: sig.fail | (1 << i),
                            ..sig
                        },
                    ));
                }
                if gap != NO {
                    incomplete |= 1 << i;
                    next.push((gap, sig));
                }
                if next.len() + regions > MAX_REGIONS {
                    return Err("too many distinct outcome regions for an exact test suite".into());
                }
            }
            cells = next;
        }
        regions += cells.len();
        for (root, sig) in cells {
            if sig.pass == 0 || sig.fail == 0 {
                continue;
            }
            let mask = bdd.minimum(root).ok_or("empty outcome class")?;
            let key = (sig.pass.min(sig.fail), sig.pass.max(sig.fail));
            let choice = Test {
                series: s,
                mask,
                sig,
                pairs: Pairs::difference(sig.pass, sig.fail),
            };
            let previous = representatives.entry(key).or_insert(choice);
            if choice.cost() < previous.cost() {
                *previous = choice;
            }
            if representatives.len() > MAX_CHOICES {
                return Err("too many distinct separating tests".into());
            }
        }
    }
    let mut choices: Vec<_> = representatives.into_values().collect();
    choices.sort_by_key(Test::cost);
    Ok(Collection {
        choices,
        incomplete,
        regions,
    })
}

struct Solution {
    chosen: Vec<usize>,
    minimum: bool,
    lower: usize,
    explored: usize,
    goal: Pairs,
}

// A method observation can have more than two outcomes. Only binary
// pass/fail columns justify a log2(clique size) information bound.
#[derive(Clone, Copy)]
enum Outcomes {
    Binary,
    Multiple,
}
impl Outcomes {
    fn bound(self, pairs: &Pairs) -> usize {
        match self {
            Self::Binary => pairs.information_bound(),
            Self::Multiple => 0,
        }
    }
}

struct Search<'a> {
    outcomes: Outcomes,
    options: &'a [Pairs],
    frequency: [[usize; 64]; 64],
    best: Vec<usize>,
    lower: usize,
    explored: usize,
    limit: usize,
    interrupted: bool,
}

impl Search<'_> {
    fn visit(&mut self, need: Pairs, chosen: &mut Vec<usize>) {
        if self.best.len() == self.lower || self.interrupted {
            return;
        }
        if need == Pairs::EMPTY {
            if chosen.len() < self.best.len() {
                self.best.clone_from(chosen);
            }
            return;
        }
        if chosen.len() + 1 >= self.best.len() {
            return;
        }
        if self.explored >= self.limit || chosen.len() >= 64 {
            self.interrupted = true;
            return;
        }
        self.explored += 1;
        // Every remaining cover contains a column that separates this pair.
        // Pick a rare pair, then try its columns in descending gain order.
        let mut rare = (usize::MAX, 0, 0);
        need.each(|i, j| rare = rare.min((self.frequency[i][j], i, j)));
        let mut largest = 0;
        let mut candidates = vec![];
        for (id, p) in self.options.iter().enumerate() {
            let gain = need.gain(p);
            largest = largest.max(gain);
            if p.contains(rare.1, rare.2) {
                candidates.push((Reverse(gain), id));
            }
        }
        let bound = need
            .count()
            .div_ceil(largest)
            .max(self.outcomes.bound(&need));
        if chosen.len() + bound >= self.best.len() {
            return;
        }
        candidates.sort_unstable();
        for (_, id) in candidates {
            chosen.push(id);
            self.visit(need.minus(&self.options[id]), chosen);
            chosen.pop();
            if self.best.len() == self.lower || self.interrupted {
                break;
            }
        }
    }
}

fn solve(options: &[Pairs], limit: usize) -> Solution {
    solve_for(options, limit, Outcomes::Binary)
}

pub(crate) fn separate(options: &[Vec<(usize, usize)>]) -> (Vec<usize>, bool, usize, usize) {
    let columns: Vec<_> = options
        .iter()
        .map(|option| {
            let mut pairs = Pairs::EMPTY;
            for &(i, j) in option {
                debug_assert!(i < j && j < 64);
                pairs.0[i] |= 1 << j;
            }
            pairs
        })
        .collect();
    let result = solve_for(&columns, 50_000, Outcomes::Multiple);
    (result.chosen, result.minimum, result.lower, result.explored)
}

#[test]
fn one_observation_can_distinguish_four_revisions() {
    let all = vec![(0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3)];
    let (chosen, optimal, lower, _) = separate(&[vec![(0, 2)], all]);
    assert_eq!((chosen, optimal, lower), (vec![1], true, 1));
}

fn solve_for(options: &[Pairs], limit: usize, outcomes: Outcomes) -> Solution {
    let mut goal = Pairs::EMPTY;
    let mut frequency = [[0; 64]; 64];
    for p in options {
        goal.join(p);
        p.each(|i, j| frequency[i][j] += 1);
    }
    let mut need = goal;
    let mut best = vec![];
    let mut lower = outcomes.bound(&goal);
    while need != Pairs::EMPTY {
        let (gain, Reverse(id)) = options
            .iter()
            .enumerate()
            .map(|(i, c)| (need.gain(c), Reverse(i)))
            .max()
            .expect("nonempty universe");
        if best.is_empty() {
            lower = lower.max(need.count().div_ceil(gain));
        }
        best.push(id);
        need = need.minus(&options[id]);
    }
    let mut search = Search {
        outcomes,
        options,
        frequency,
        best,
        lower,
        explored: 0,
        limit: limit.min(4_000_000 / options.len().max(1)),
        interrupted: false,
    };
    search.visit(goal, &mut Vec::new());
    let minimum = !search.interrupted || search.best.len() == lower;
    Solution {
        lower: if minimum { search.best.len() } else { lower },
        chosen: search.best,
        minimum,
        explored: search.explored,
        goal,
    }
}

fn calculate(path: &Path, limit: usize, plans: Option<&Path>) -> Result<Value> {
    let (v, _, mut bdd) = report::load(path)?;
    if v["study"]["disagreements"] != 0 || v["study"]["skipped_audits"] != 0 {
        return Err(
            "test selection withheld because required audits disagreed or were skipped".into(),
        );
    }
    let plan: Plan = serde_json::from_value(v["family"]["plan"].clone())?;
    let (series, support) = sequences(&v, &plan, &mut bdd)?;
    let names = plan.revisions.iter().map(|r| &r.id).collect::<Vec<_>>();
    if names.len() > 64 {
        return Err("too many revisions for test selection".into());
    }
    let space = collect(&series, &mut bdd)?;
    let options = space.choices.iter().map(|c| c.pairs).collect::<Vec<_>>();
    let solution = solve(&options, limit);
    let mut tests = Vec::new();
    for &id in &solution.chosen {
        let option = &space.choices[id];
        let seq = &series[option.series];
        let results: Vec<_> = (0..names.len()).map(|i| option.sig.verdict(i)).collect();
        tests.push(json!({"client":seq.client,"target":seq.target,
            "features":bdd.features(option.mask),"mask":option.mask,
            "outcomes":results,"distinguishes":option.pairs.count()}));
    }
    let mut same = vec![];
    let mut unknown = vec![];
    let mut pairs = vec![];
    for a in 0..names.len() {
        for b in (a + 1)..names.len() {
            if solution.goal.contains(a, b) {
                let test = solution
                    .chosen
                    .iter()
                    .position(|&i| options[i].contains(a, b))
                    .ok_or("incomplete test cover")?;
                pairs.push(json!({"left":names[a],"right":names[b],"test":test}));
            } else if space.incomplete & ((1 << a) | (1 << b)) != 0 {
                unknown.push([names[a], names[b]]);
            } else {
                same.push([names[a], names[b]]);
            }
        }
    }
    let data = json!({"schema":"branchline-suite/1","revisions":names,
        "supported_per_revision":support,"outcome_regions":space.regions,
        "distinct_choices":options.len(),"minimum_proven":solution.minimum,
        "lower_bound":solution.lower,"states_searched":solution.explored,"tests":tests,
        "distinguished":pairs,"same_outcomes":same,"unresolved_pairs":unknown});
    if let Some(out) = plans {
        export(path, out, &v, &data)?;
    }
    Ok(data)
}

/// Each narrowed plan keeps all revisions and one concrete client, target
/// and assignment. Use the evidence paths, which are relative to the report,
/// not the original manifest directory. This operation never runs Cargo.
fn export(root: &Path, out: &Path, report: &Value, data: &Value) -> Result<()> {
    use std::{fs::File, io::Write, path::PathBuf};
    if report["evidence_version"] != 2 {
        return Err("export requires a report with saved input paths".into());
    }
    let file = root.canonicalize()?;
    let base = if file.is_dir() {
        file.as_path()
    } else {
        file.parent().ok_or("missing report directory")?
    };
    let mut plan: Plan = serde_json::from_value(report["family"]["plan"].clone())?;
    let inputs = &report["inputs"];
    let paths: Vec<PathBuf> = serde_json::from_value(inputs["revisions"].clone())?;
    let clients = inputs["clients"]
        .as_array()
        .ok_or("missing client locations")?;
    if paths.len() != plan.revisions.len() || clients.len() != plan.consumers.len() {
        return Err("path count differs from the analysis".into());
    }
    let lease = crate::output::Lease::acquire(out)?;
    let destination = out.canonicalize()?;
    let relative = |p: &Path| -> Result<PathBuf> {
        Ok(crate::project::relative(
            &destination,
            &base.join(p).canonicalize()?,
        ))
    };
    for (r, path) in plan.revisions.iter_mut().zip(paths) {
        r.path = relative(&path)?;
        if !destination.join(&r.path).join("Cargo.toml").is_file() {
            return Err("missing source manifest for selected plan".into());
        }
    }
    let mut pending = vec![];
    let mut remaining = 64 * 1024 * 1024usize;
    for (i, t) in data["tests"]
        .as_array()
        .ok_or("missing selected tests")?
        .iter()
        .enumerate()
    {
        let index = plan
            .consumers
            .iter()
            .position(|c| t["client"] == c.id)
            .ok_or("invalid selected client")?;
        let mut client = plan.consumers[index].clone();
        let location = &clients[index];
        if let Some(project) = &mut client.project {
            project.path = relative(Path::new(
                location["project"].as_str().ok_or("missing project path")?,
            ))?;
            if !destination.join(&project.path).join("Cargo.toml").is_file() {
                return Err("missing project manifest for selected plan".into());
            }
        }
        if let Some(source) = &mut client.source {
            *source = relative(Path::new(
                location["source"].as_str().ok_or("missing source path")?,
            ))?;
            if !destination.join(&source).is_file() {
                return Err("missing source file for selected plan".into());
            }
        }
        let mask = t["mask"].as_u64().ok_or("missing selection mask")?;
        let mut one = plan.clone();
        one.targets = vec![t["target"].as_str().ok_or("missing target")?.to_owned()];
        one.consumers = vec![client];
        // The chosen assignment has already been proved to lie in the original
        // support. The conjunction fixes even the features that were disabled.
        one.support = if one.features.is_empty() {
            "true".into()
        } else {
            one.features
                .iter()
                .enumerate()
                .map(|(k, name)| {
                    if mask & (1 << k) == 0 {
                        format!("!{name}")
                    } else {
                        name.clone()
                    }
                })
                .collect::<Vec<_>>()
                .join(" && ")
        };
        let body = serde_json::to_vec_pretty(&one)?;
        remaining = remaining
            .checked_sub(body.len())
            .ok_or("selected plans exceed 64 MiB")?;
        pending.push((format!("case-{i:04}.json"), body));
    }
    pending.push(("suite.json".to_string(), serde_json::to_vec_pretty(data)?));
    for (name, bytes) in pending {
        let mut f = File::create_new(destination.join(name))?;
        f.write_all(&bytes)?;
        f.write_all(b"\n")?;
    }
    drop(lease);
    Ok(())
}

pub fn run(path: &Path, args: &[String]) -> Result<()> {
    let mut limit = None;
    let mut plans = None;
    let mut machine = false;
    let mut iter = args.iter();
    while let Some(option) = iter.next() {
        match option.as_str() {
            "--json" if !machine => machine = true,
            "--plans" if plans.is_none() => {
                plans = Some(Path::new(
                    iter.next().ok_or("expected a new output directory")?,
                ))
            }
            "--max-search" if limit.is_none() => {
                limit = Some(iter.next().ok_or("expected search budget")?.parse()?)
            }
            _ => {
                return Err(
                    "usage: branchline suite REPORT [--max-search N] [--plans DIR] [--json]".into(),
                )
            }
        }
    }
    let data = calculate(path, limit.unwrap_or(100_000), plans)?;
    if machine {
        println!("{}", serde_json::to_string_pretty(&data)?);
        return Ok(());
    }
    let rows = |key: &str| data[key].as_array().unwrap();
    println!(
        "Selected {} {} · {} distinguishable pairs · {} with equal outcomes · {} unresolved",
        rows("tests").len(),
        if rows("tests").len() == 1 {
            "check"
        } else {
            "checks"
        },
        rows("distinguished").len(),
        rows("same_outcomes").len(),
        rows("unresolved_pairs").len()
    );
    if rows("tests").is_empty() {
        println!("No pair has a known pass and failure on the same input.");
    } else if data["minimum_proven"] == true {
        println!("Minimum number of checks proved for the recorded distinctions");
    } else {
        println!("Search limit reached · lower bound {} · the selected tests cover every recorded distinction",data["lower_bound"]);
    }
    for (i, test) in rows("tests").iter().enumerate() {
        println!(
            "  Test {i} · {} [{}] · {} · separates {} pairs",
            test["client"].as_str().unwrap(),
            test["target"].as_str().unwrap(),
            test["features"],
            test["distinguishes"]
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeSet;

    #[test]
    fn highest_numbered_revision_and_empty_selection() {
        let p = Pairs::difference(1u64 << 63, 1 | (1u64 << 62));
        assert_eq!(p.count(), 2);
        assert!(p.contains(63, 62) && p.contains(0, 63) && !p.contains(1, 63));
        let none = solve(&[], 0);
        assert!(none.chosen.is_empty() && none.minimum && none.lower == 0);
    }

    #[test]
    fn compare_to_exhaustion_on_partial_binary_tables() {
        // Construct six tests on five revisions with three possible verdicts.
        // The reference solver enumerates all 64 subsets using plain pairs.
        let mut seed = 4873u64;
        let mut truncated = 0;
        for _ in 0..512 {
            let mut columns = vec![];
            let mut coverage = vec![];
            let mut expected = BTreeSet::new();
            for _ in 0..6 {
                let values: Vec<_> = (0..5)
                    .map(|_| {
                        seed = seed
                            .wrapping_mul(6364136223846793005)
                            .wrapping_add(1442695040888963407);
                        (seed >> 32) % 3
                    })
                    .collect();
                let mut pairs = BTreeSet::new();
                let (mut pass, mut fail) = (0, 0);
                for (i, &a) in values.iter().enumerate() {
                    if a == 0 {
                        pass |= 1 << i;
                    }
                    if a == 1 {
                        fail |= 1 << i;
                    }
                    for (j, &b) in values.iter().enumerate().skip(i + 1) {
                        if a + b == 1 {
                            pairs.insert((i, j));
                        }
                    }
                }
                expected.extend(pairs.iter().copied());
                coverage.push(pairs);
                columns.push(Pairs::difference(pass, fail));
            }
            let exact = (0u32..64)
                .filter(|mask| {
                    expected.iter().all(|p| {
                        coverage
                            .iter()
                            .enumerate()
                            .any(|(k, c)| mask & (1 << k) != 0 && c.contains(p))
                    })
                })
                .map(|mask| mask.count_ones() as usize)
                .min()
                .unwrap();
            for limit in [0, 1, 10_000] {
                let proof = solve(&columns, limit);
                let seen: BTreeSet<_> = proof
                    .chosen
                    .iter()
                    .flat_map(|&k| coverage[k].iter().copied())
                    .collect();
                assert_eq!(expected, seen);
                assert_eq!(proof.goal.count(), expected.len());
                assert!(proof.lower <= exact && exact <= proof.chosen.len());
                if proof.minimum {
                    assert_eq!(proof.chosen.len(), exact);
                } else {
                    assert!(limit < 10_000);
                    truncated += 1;
                }
            }
        }
        assert!(truncated > 0);
    }
}
