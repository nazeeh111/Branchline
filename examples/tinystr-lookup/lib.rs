//! One consuming library, compiled unchanged against both published versions.
use std::collections::HashMap;
use tinystr::TinyAsciiStr;

pub type Code = TinyAsciiStr<16>;

pub fn lookup(table: &HashMap<Code, u32>, text: &str) -> Option<u32> {
    #[cfg(not(feature = "explicit_types"))]
    {
        table.get(&text.parse().ok()?).copied()
    }
    #[cfg(feature = "explicit_types")]
    {
        table.get(&text.parse::<Code>().ok()?).copied()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn returns_only_the_requested_entry() {
        let table = HashMap::from([("en".parse::<Code>().unwrap(), 41)]);
        assert_eq!(lookup(&table, "en"), Some(41));
        assert_eq!(lookup(&table, "fr"), None);
        assert_eq!(lookup(&table, "too-long-for-the-key-type"), None);
    }
}
