//! Identify calls that let a trait constraint infer a missing input type.
//! Adding a possible type can remove the unique solution. Counts in rustdoc
//! only nominate a test. The old call can itself be ill-formed or ambiguous.
use super::{impl_name, Value};

fn direct<'a>(item: &Value, implementations: &[&'a Value], name: &str) -> Vec<&'a Value> {
    implementations
        .iter()
        .copied()
        .filter(|i| {
            let body = &i["inner"]["impl"];
            impl_name(i) == name
                && !item["id"].is_null()
                && body["for"]["resolved_path"]["id"] == item["id"]
                && body["is_negative"] != true
        })
        .collect()
}

// Ignore rustdoc-local numeric identifiers when selecting a likely source
// span for attribution. Equal text does not establish type or impl equality.
fn signature(i: &Value) -> String {
    fn scrub(v: &mut Value) {
        match v {
            Value::Object(fields) => {
                fields.remove("id");
                fields.values_mut().for_each(scrub);
            }
            Value::Array(a) => a.iter_mut().for_each(scrub),
            _ => {}
        }
    }
    let mut name = i["inner"]["impl"]["trait"]["args"].clone();
    scrub(&mut name);
    name.to_string()
}

pub(super) struct Test<'a> {
    pub rule: &'static str,
    pub body: String,
    pub origin: &'a Value,
}

pub(super) fn tests<'a>(
    ty: &str,
    pre: &Value,
    post: &'a Value,
    left: &[&Value],
    right: &[&'a Value],
) -> Vec<Test<'a>> {
    let mut out = Vec::new();
    if !["struct", "enum", "union"]
        .iter()
        .any(|kind| pre["inner"].get(*kind).is_some())
    {
        return out;
    }
    let can_parse = !direct(pre, left, "FromStr").is_empty();
    for trait_name in [
        "PartialEq",
        "PartialOrd",
        "AsMut",
        "Borrow",
        "BorrowMut",
        "From",
        "Extend",
        "FromIterator",
        "Index",
    ] {
        let old = direct(pre, left, trait_name);
        let new = direct(post, right, trait_name);
        // Borrow<T>, BorrowMut<T> and From<T> for T already exist in core.
        let implicit = matches!(trait_name, "Borrow" | "BorrowMut" | "From");
        if old.len() + usize::from(implicit) != 1 || new.len() <= old.len() {
            continue;
        }
        let original = old.first().map(|v| signature(v));
        let Some(&added) = new
            .iter()
            .find(|v| original.as_ref().is_none_or(|prev| signature(v) != *prev))
        else {
            continue;
        };
        let mut emit = |rule, body| {
            out.push(Test {
                rule,
                body,
                origin: added,
            })
        };
        match trait_name {
            "PartialEq"=>{
                emit("infer-equality",format!("let _ = |value: {ty}| value == Default::default();"));
                if can_parse{
                    emit("infer-parse",format!("let _ = |value: {ty}, text: &str| text.parse().is_ok_and(|x| value == x);"));
                }
            }
            "PartialOrd"=>emit("infer-order",format!("let _ = |value: {ty}| value < Default::default();")),
            "AsMut"=>emit("infer-as-mut",format!("let _ = |value: &mut {ty}| {{ let _ = value.as_mut(); }};")),
            "Borrow"=>emit("infer-borrow",format!("let _ = |value: &{ty}| {{ let _ = ::std::borrow::Borrow::borrow(value); }};")),
            "BorrowMut"=>emit("infer-borrow-mut",format!("let _ = |value: &mut {ty}| {{ let _ = ::std::borrow::BorrowMut::borrow_mut(value); }};")),
            "From"=>emit("infer-from",format!("let _: {ty} = From::from(Default::default());")),
            "Extend"=>emit("infer-extend",format!("let _ = |value: &mut {ty}| value.extend(::std::iter::empty());")),
            "FromIterator"=>emit("infer-collect",format!("let _: {ty} = ::std::iter::empty().collect();")),
            "Index"=>emit("infer-index",format!("let _ = |value: &{ty}| {{ let _ = &value[Default::default()]; }};")),
            _=>unreachable!()
        }
    }
    out
}

#[cfg(test)]
mod unit {
    use super::*;
    use serde_json::json;
    fn implementation(id: u64, kind: &str, arg: &str) -> Value {
        json!({"inner":{"impl":{"trait":{"path":kind,"args":{"type":{"id":id,"path":arg}}},"for":{"resolved_path":{"id":id}}}}})
    }
    #[test]
    fn distinguishes_new_receivers_from_unstable_rustdoc_identifiers() {
        let a = json!({"id":5,"inner":{"struct":{}}});
        let b = json!({"id":8,"inner":{"struct":{}}});
        let old = implementation(5, "PartialEq", "Item");
        let same = implementation(8, "PartialEq", "Item");
        let extra = implementation(8, "PartialEq", "str");
        let other = implementation(9, "PartialEq", "str");
        let new = implementation(8, "core::convert::From", "u8");
        assert!(tests("Item", &a, &b, &[&old], &[&same, &other]).is_empty());
        let proposed = tests("Item", &a, &b, &[&old], &[&same, &extra, &new]);
        assert_eq!(
            proposed.iter().map(|p| p.rule).collect::<Vec<_>>(),
            ["infer-equality", "infer-from"]
        );
        assert_eq!(proposed[0].origin, &extra);
        for p in proposed {
            crate::model::parse_body(&p.body).unwrap();
        }
    }
}
