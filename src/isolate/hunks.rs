//! Independent, byte-checked choices inside a changed Rust file. The
//! boundary is Git's zero-context Myers edit script, with nearby edits
//! joined whenever the unchanged gap is at most six lines.
use crate::{compiler::Scratch, Result};
use serde::Serialize;
use std::{fs, process::Command};

#[derive(Debug, Serialize, Clone, Copy)]
pub(super) struct Lines {
    pub start: usize,
    pub end: usize,
    pub line: usize,
    pub count: usize,
}

#[derive(Debug, Serialize, Clone, Copy)]
pub(super) struct Hunk {
    pub before: Lines,
    pub after: Lines,
}

pub(super) fn positions(bytes: &[u8]) -> Vec<usize> {
    let mut out = vec![0];
    for (i, &c) in bytes.iter().enumerate() {
        if c == b'\n' {
            out.push(i + 1)
        }
    }
    if out.last().copied() != Some(bytes.len()) {
        out.push(bytes.len())
    }
    out
}

fn range(part: &str, prefix: char, offsets: &[usize]) -> Result<Lines> {
    let part = part.strip_prefix(prefix).ok_or("invalid diff range")?;
    let (start, count) = part.split_once(',').unwrap_or((part, "1"));
    let count: usize = count.parse()?;
    let first = start
        .parse::<usize>()?
        .checked_sub(usize::from(count != 0))
        .ok_or("bad line number")?;
    let stop = first.checked_add(count).ok_or("invalid last line")?;
    let end = *offsets.get(stop).ok_or("diff line beyond input")?;
    Ok(Lines {
        start: offsets[first],
        end,
        line: first + 1,
        count,
    })
}

pub(super) fn apply(before: &[u8], after: &[u8], changes: impl Iterator<Item = Hunk>) -> Vec<u8> {
    let mut last = 0;
    let mut out = vec![];
    for h in changes {
        out.extend_from_slice(&before[last..h.before.start]);
        out.extend_from_slice(&after[h.after.start..h.after.end]);
        last = h.before.end;
    }
    out.extend_from_slice(&before[last..]);
    out
}

fn parse(before: &[u8], after: &[u8], diff: &str) -> Result<Vec<Hunk>> {
    let left = positions(before);
    let right = positions(after);
    let (mut a, mut b) = (0, 0);
    let mut out: Vec<Hunk> = vec![];
    for line in diff.lines().filter_map(|s| s.strip_prefix("@@ ")) {
        let mut parts = line.split_ascii_whitespace();
        let current = Hunk {
            before: range(parts.next().ok_or("missing original")?, '-', &left)?,
            after: range(parts.next().ok_or("missing replacement")?, '+', &right)?,
        };
        if parts.next() != Some("@@")
            || a > current.before.start
            || b > current.after.start
            || before[a..current.before.start] != after[b..current.after.start]
            || (current.before.count == 0 && current.after.count == 0)
        {
            return Err("inconsistent Git edit script".into());
        }
        a = current.before.end;
        b = current.after.end;
        if let Some(prev) = out.last_mut() {
            if current.before.line <= prev.before.line + prev.before.count + 6 {
                prev.before.end = a;
                prev.after.end = b;
                prev.before.count = current.before.line + current.before.count - prev.before.line;
                prev.after.count = current.after.line + current.after.count - prev.after.line;
                continue;
            }
        }
        out.push(current);
    }
    if out.is_empty()
        || before[a..] != after[b..]
        || apply(before, after, out.iter().copied()) != after
    {
        return Err("the edit script does not reconstruct the proposed bytes".into());
    }
    Ok(out)
}

pub(super) fn split(before: &[u8], after: &[u8]) -> Result<Vec<Hunk>> {
    if before.len() + after.len() > 8 * 1024 * 1024
        || before.contains(&0)
        || after.contains(&0)
        || std::str::from_utf8(before).is_err()
        || std::str::from_utf8(after).is_err()
    {
        return Err("splitting requires UTF-8 Rust sources up to 8 MiB combined".into());
    }
    let scratch = Scratch::new()?;
    fs::write(scratch.0.join("before"), before)?;
    fs::write(scratch.0.join("after"), after)?;
    let result = Command::new("git")
        .current_dir(&scratch.0)
        .args([
            "-c",
            "core.autocrlf=false",
            "diff",
            "--no-index",
            "--text",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--diff-algorithm=myers",
            "--no-indent-heuristic",
            "--unified=0",
            "--inter-hunk-context=0",
            "--",
            "before",
            "after",
        ])
        .output()?;
    if result.status.code() != Some(1) {
        return Err("could not obtain an independent Git edit script".into());
    }
    parse(before, after, std::str::from_utf8(&result.stdout)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn disjoint_bytes_round_trip() {
        let gap = "unchanged\r\n".repeat(7);
        let a = format!("α\r\n{gap}last");
        let b = format!("β\r\n{gap}replacement");
        let hs = split(a.as_bytes(), b.as_bytes()).unwrap();
        assert_eq!(hs.len(), 2);
        let subset = apply(a.as_bytes(), b.as_bytes(), hs[1..].iter().copied());
        assert_eq!(subset, format!("α\r\n{gap}replacement").as_bytes());
        assert!(parse(b"x", b"y", "@@ -0,0 +2 @@").is_err());
        assert!(parse(b"x", b"y", "@@ -1,0 +1,0 @@").is_err());
    }

    #[test]
    fn insertions_deletions_and_adjacent_edits() {
        let gap = "same\n".repeat(6);
        let a = format!("old\n{gap}x\n");
        let b = format!("{gap}new\nx\n");
        let hs = split(a.as_bytes(), b.as_bytes()).unwrap();
        assert_eq!(hs.len(), 1);
        assert_eq!(split(b"", b"first").unwrap()[0].before.count, 0);
        assert_eq!(split(b"first", b"").unwrap()[0].after.count, 0);
    }
}
