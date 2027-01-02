//! Compare every pair of revisions, including two candidates that both
//! compile. One setting may distinguish many different destinations.
use super::{classify, Cell};
use serde_json::{json, Value};

pub(super) fn select(cells: &[Cell], width: usize) -> Value {
    // Cells are release-major, one column per downstream request.
    let rows: Vec<_> = cells.chunks_exact(width).collect();
    let mut options = vec![vec![]; width];
    let mut pairs = vec![];
    for (i, a) in rows.iter().enumerate() {
        for (j, b) in rows.iter().enumerate().skip(i + 1) {
            let mut examples = vec![];
            let mut gaps = vec![];
            let mut paired = 0;
            for (col, (left, right)) in a.iter().zip(*b).enumerate() {
                if !left.complete() || !right.complete() {
                    gaps.push(col);
                    continue;
                }
                let l = &left.methods.as_ref().unwrap().calls;
                let r = &right.methods.as_ref().unwrap().calls;
                let mut gap = r.keys().any(|site| !l.contains_key(site));
                let mut example = None;
                for (site, pre) in l {
                    let Some(post) = r.get(site).filter(|c| c.form == pre.form) else {
                        gap = true;
                        continue;
                    };
                    paired += 1;
                    if let Some(kind) = classify(pre, post) {
                        example.get_or_insert((site, kind));
                    }
                }
                if gap {
                    gaps.push(col)
                }
                if let Some((site, kind)) = example {
                    options[col].push((i, j));
                    examples.push((col, site, kind));
                }
            }
            pairs.push((i, j, examples, gaps, paired));
        }
    }
    let (selected, minimum, lower, explored) = crate::suite::separate(&options);
    let rows: Vec<_> = pairs
        .into_iter()
        .map(|(i, j, examples, gaps, paired)| {
            let witness = examples
                .iter()
                .find(|(c, _, _)| selected.contains(c))
                .map(|(client, site, kind)| json!({"client":client,"site":site,"kind":kind}));
            let state = if witness.is_some() {
                "distinguished"
            } else if paired == 0 || !gaps.is_empty() {
                "unresolved"
            } else {
                "no-observed-change"
            };
            json!({"left":i,"right":j,"state":state,"witness":witness,"paired":paired,"gaps":gaps})
        })
        .collect();
    json!({"selected":selected,"minimum":minimum,"lower":lower,"explored":explored,"pairs":rows})
}
