//! The optional nightly extension emits a receipt for each consumer read.
//! Missing or inconsistent evidence can never supply a positive verdict.
use crate::{guard::Id, Result};
use serde::Serialize;
use std::{collections::BTreeMap, fmt::Write as _, fs, path::Path};

#[derive(Debug, Clone, Copy, Serialize, PartialEq, Eq)]
pub struct Demand {
    pub query: usize,
    pub client: usize,
    pub guard: Id,
}

#[derive(Debug, Clone, Serialize)]
pub struct Read {
    #[serde(flatten)]
    pub demand: Demand,
    pub typed_nodes: usize,
    pub shared: bool,
    pub resolutions: Vec<String>,
}

pub fn write(dir: &Path, demands: &[Demand]) -> Result<()> {
    let mut input = String::new();
    for d in demands {
        writeln!(input, "{}\t{}\t{}", d.query, d.client, d.guard)?;
    }
    fs::write(dir.join("demands.tsv"), input)?;
    Ok(())
}

pub fn read(dir: &Path, demands: &[Demand]) -> Result<Vec<Read>> {
    parse(&fs::read_to_string(dir.join("answers.tsv"))?, demands)
}

fn parse(input: &str, demands: &[Demand]) -> Result<Vec<Read>> {
    let mut rows = input.lines();
    if rows.next() != Some("branchline-queries-v1") {
        return Err("unsupported driver protocol".into());
    }
    let mut reads = Vec::new();
    let mut first = BTreeMap::new();
    for &demand in demands {
        let mut row = rows.next().ok_or("missing compiler read")?.split('\t');
        let mut number =
            || -> Result<usize> { Ok(row.next().ok_or("incomplete compiler read")?.parse()?) };
        let request = Demand {
            query: number()?,
            client: number()?,
            guard: number()?,
        };
        let typed_nodes = number()?;
        let shared = number()?;
        let resolutions = row.map(str::to_owned).collect::<Vec<_>>();
        if demand != request || shared != usize::from(first.contains_key(&demand.query)) {
            return Err("inconsistent guarded compiler read".into());
        }
        let result = (typed_nodes, resolutions.clone());
        if first.entry(demand.query).or_insert_with(|| result.clone()) != &result {
            return Err("different results for the same owner".into());
        }
        reads.push(Read {
            demand,
            typed_nodes,
            shared: shared == 1,
            resolutions,
        });
    }
    if rows.next().is_some() {
        return Err("unexpected compiler read".into());
    }
    Ok(reads)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_a_complete_guarded_response_contributes_evidence() {
        let a = Demand {
            query: 7,
            client: 0,
            guard: 12,
        };
        let b = Demand {
            query: 7,
            client: 1,
            guard: 18,
        };
        let rows = "branchline-queries-v1\n7\t0\t12\t4\t0\tapi::get\n7\t1\t18\t4\t1\tapi::get\n";
        let good = parse(rows, &[a, b]).unwrap();
        assert!(good[1].shared);
        assert_eq!(good[1].resolutions, ["api::get"]);
        assert!(parse(rows, &[a]).is_err());
        assert!(parse(rows, &[b, a]).is_err());
        assert!(parse(&rows.replace("\t18\t4", "\t18\t8"), &[a, b]).is_err());
        assert!(parse(&rows.replace("\t4\t1", "\t4\t0"), &[a, b]).is_err());
        assert!(parse("", &[]).is_err());
    }
}
