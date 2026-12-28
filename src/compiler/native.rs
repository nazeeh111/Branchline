//! The optional nightly extension emits a receipt for each consumer read.
//! Missing or inconsistent evidence can never supply a positive verdict.
use crate::{
    guard::Id,
    model::{parse_body, Family},
    Result,
};
use serde::{Deserialize, Serialize};
use std::{collections::BTreeMap, fmt::Write as _, fs, path::Path};
use syn::{spanned::Spanned, visit::Visit};

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
pub struct Demand {
    pub query: usize,
    pub client: usize,
    pub guard: Id,
}

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
pub struct Method {
    pub start: usize,
    pub end: usize,
    pub name: String,
    pub shape: String,
}

impl Method {
    pub fn constraint(&self) -> Option<&str> {
        match self.shape.as_str() {
            "ref" => Some("&_"),
            "mut-ref" => Some("&mut _"),
            "u8" | "u16" | "u32" | "u64" | "u128" | "usize" | "i8" | "i16" | "i32" | "i64"
            | "i128" | "isize" | "bool" | "char" | "f32" | "f64" => Some(&self.shape),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct Read {
    #[serde(flatten)]
    pub demand: Demand,
    pub typed_nodes: usize,
    pub shared: bool,
    pub resolutions: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub methods: Option<Vec<Method>>,
}

pub fn write(dir: &Path, demands: &[Demand]) -> Result<()> {
    let mut input = String::new();
    for d in demands {
        writeln!(input, "{}\t{}\t{}", d.query, d.client, d.guard)?;
    }
    fs::write(dir.join("demands.tsv"), input)?;
    Ok(())
}

pub fn read(dir: &Path, demands: &[Demand], f: &Family, observe: bool) -> Result<Vec<Read>> {
    let mut reads = parse(&fs::read_to_string(dir.join("answers.tsv"))?, demands)?;
    if observe {
        let data = fs::read_to_string(dir.join("methods.tsv"))?;
        let mut rows = data.lines();
        if rows.next() != Some("branchline-methods-v1") {
            return Err("invalid method observation header".into());
        }
        let mut seen = BTreeMap::new();
        for record in &mut reads {
            let q = record.demand.query;
            if !record.shared {
                let row = rows.next().ok_or("missing method observation")?;
                seen.insert(q, parse_methods(row, q, &f.queries[q].body)?);
            }
            record.methods = Some(seen[&q].clone());
        }
        if rows.next().is_some() {
            return Err("extra method observation".into());
        }
    }
    Ok(reads)
}

#[derive(Default)]
struct Locations(BTreeMap<(usize, usize), String>);

impl<'a> Visit<'a> for Locations {
    fn visit_expr_method_call(&mut self, call: &'a syn::ExprMethodCall) {
        let bytes = call.span().byte_range();
        // parse_body prepends an opening brace and LF.
        self.0
            .insert((bytes.start, bytes.end), call.method.to_string());
        syn::visit::visit_expr_method_call(self, call);
    }
}

fn parse_methods(row: &str, q: usize, body: &str) -> Result<Vec<Method>> {
    let mut parts = row.split('\t');
    if parts.next().ok_or("missing owner")?.parse::<usize>()? != q {
        return Err("wrong method owner".into());
    }
    let mut sites = Locations::default();
    sites.visit_block(&parse_body(body)?);
    let mut methods = Vec::new();
    for field in parts {
        let mut cells = field.split(':');
        let item = Method {
            start: cells.next().ok_or("missing start")?.parse()?,
            end: cells.next().ok_or("missing end")?.parse()?,
            name: cells.next().ok_or("missing method")?.into(),
            shape: cells.next().ok_or("missing type category")?.into(),
        };
        if cells.next().is_some()
            || item.start >= item.end
            || item.end > body.len()
            || (item.constraint().is_none()
                && !matches!(item.shape.as_str(), "adt" | "other" | "f16" | "f128"))
            || sites
                .0
                .remove(&(item.start + 2, item.end + 2))
                .as_deref()
                .map(|s| s.strip_prefix("r#").unwrap_or(s))
                != Some(item.name.as_str())
        {
            return Err("invalid method observation or source span".into());
        }
        methods.push(item);
    }
    methods.sort_by_key(|m| (m.start, m.end));
    Ok(methods)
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
            methods: None,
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
    fn method_observations_are_bound_to_syntax_and_owner() {
        let body = "let _ = x.a().b();";
        let both = "3\t8:17:b:u8\t8:13:a:ref";
        let result = parse_methods(both, 3, body).unwrap();
        assert_eq!(result[0].constraint(), Some("&_"));
        assert_eq!(result[1].name, "b");
        for bad in [
            "3\t7:17:b:u8",
            "3\t8:17:a:u8",
            "3\t8:17:b:gibberish",
            "3\t8:17:b:u8\t8:17:b:u8",
            "0\t8:17:b:u8",
        ] {
            assert!(parse_methods(bad, 3, body).is_err());
        }
    }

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
