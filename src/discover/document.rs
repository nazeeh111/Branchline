//! Deeply nested types can exceed serde_json's default container limit.
//! Bound all nesting before deserialization. Keep parsing, comparison and
//! destruction together so no deep Value is ever dropped on the caller's stack.
use super::{diff, Doc, Family, Proposal};
use crate::Result;
use serde::Deserialize;
use serde_json::Value;
use std::thread;

const MAX_DEPTH: usize = 2048;
const STACK: usize = 64 * 1024 * 1024;

fn bounded<T: Send>(work: impl FnOnce() -> Result<T> + Send) -> Result<T> {
    thread::scope(|scope| {
        thread::Builder::new()
            .name("branchline-rustdoc".to_owned())
            .stack_size(STACK)
            .spawn_scoped(scope, work)?
            .join()
            .map_err(|_| "rustdoc reader did not finish")?
    })
}

// This pass only accounts for containers. serde_json still validates the
// entire document, including escape syntax, matching delimiters and EOF.
pub(super) fn parse(bytes: &[u8]) -> Result<Value> {
    let mut depth = 0_usize;
    let mut quoted = false;
    let mut escaped = false;
    for &b in bytes {
        match b {
            _ if escaped => escaped = false,
            b'\\' if quoted => escaped = true,
            b'"' => quoted = !quoted,
            _ if quoted => {}
            b'[' | b'{' => {
                depth += 1;
                if depth > MAX_DEPTH {
                    return Err(format!("rustdoc nesting exceeds {MAX_DEPTH} containers").into());
                }
            }
            b']' | b'}' => depth = depth.checked_sub(1).ok_or("unbalanced rustdoc JSON")?,
            _ => {}
        }
    }
    if depth != 0 || quoted {
        return Err("truncated rustdoc JSON".into());
    }
    let mut decoder = serde_json::Deserializer::from_slice(bytes);
    decoder.disable_recursion_limit();
    let result = Value::deserialize(&mut decoder)?;
    decoder.end()?;
    Ok(result)
}

pub(super) fn compare(
    f: &Family,
    mask: u64,
    shadow: bool,
    inference: bool,
) -> Result<(Vec<Proposal>, [u64; 2])> {
    bounded(|| {
        let old = Doc::load(f, 0, mask)?;
        let new = Doc::load(f, 1, mask)?;
        let format = |d: &Doc| {
            d.data["format_version"]
                .as_u64()
                .ok_or("missing rustdoc format")
        };
        let formats = [format(&old)?, format(&new)?];
        Ok((diff(&old, &new, shadow, inference), formats))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn very_deep_documents_are_bounded_and_released_on_the_reader_stack() {
        bounded(|| {
            let root = r#"{"text":"\"[{}]\\","kind":null}"#;
            let doc = format!(
                "{}{}{}",
                r#"{"t":"#.repeat(MAX_DEPTH - 1),
                root,
                "}".repeat(MAX_DEPTH - 1)
            );
            let parsed = parse(doc.as_bytes())?;
            assert!(parsed.get("t").is_some());
            let over = format!("[{doc}]");
            assert!(parse(over.as_bytes())
                .err()
                .unwrap()
                .to_string()
                .contains("2048"));
            assert!(parse(format!("{doc} true").as_bytes()).is_err());
            let arrays = format!("{}null{}", "[".repeat(MAX_DEPTH), "]".repeat(MAX_DEPTH));
            assert_eq!(parse(arrays.as_bytes())?.as_array().unwrap().len(), 1);
            Ok(())
        })
        .unwrap();
    }

    #[test]
    fn exact_json_semantics_are_preserved() {
        bounded(|| {
            for input in [
                r#"{}"#,
                r#"["\\", "}", "\u005b", {"a":"\""}]"#,
                r#"{"a":null,"b":[true,-9]}"#,
            ] {
                assert_eq!(
                    parse(input.as_bytes())?,
                    serde_json::from_str::<Value>(input)?
                );
            }
            for input in ["", "[}", "[] []", r#"{"a": "\"}"#, "]", r#"["\q"]"#] {
                assert!(parse(input.as_bytes()).is_err());
            }
            Ok(())
        })
        .unwrap();
    }
}
