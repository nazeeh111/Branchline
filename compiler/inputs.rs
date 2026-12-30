//! Record rustc's source reads and negative module lookups, without
//! substituting bytes. Emit a complete observation only after successful exit.
use rustc_interface::interface;
use rustc_span::source_map::{FileLoader, RealFileLoader};
use std::collections::BTreeSet;
use std::env;
use std::fs::File;
use std::io::{self, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::{Arc, Mutex};

#[derive(Default)]
struct State {
    seen: BTreeSet<(char, String)>,
    opaque: bool,
}

#[derive(Clone)]
pub struct Inputs {
    base: PathBuf,
    log: PathBuf,
    state: Arc<Mutex<State>>,
}

impl Inputs {
    pub fn requested() -> Option<Self> {
        let log = PathBuf::from(env::var_os("BRANCHLINE_INPUT_LOG")?);
        let base = PathBuf::from(env::var_os("BRANCHLINE_INPUT_ROOT")?);
        Some(Self {
            base,
            log,
            state: Arc::default(),
        })
    }

    pub fn configure(&self, config: &mut interface::Config) {
        if config.file_loader.is_some() {
            self.state.lock().unwrap().opaque = true;
            return;
        }
        config.file_loader = Some(Box::new(self.clone()));
    }

    fn relative(&self, requested: &Path) -> Option<String> {
        let path = if requested.is_absolute() {
            requested.to_owned()
        } else {
            RealFileLoader.current_directory().ok()?.join(requested)
        };
        let relative = path.strip_prefix(&self.base).ok()?;
        if relative
            .components()
            .any(|c| !matches!(c, Component::Normal(_)))
        {
            return None;
        }
        let s = relative.to_str()?;
        (!s.is_empty() && !s.chars().any(char::is_control)).then(|| s.to_owned())
    }

    fn record(&self, path: &Path, kind: char) {
        let mut state = self.state.lock().unwrap();
        if let Some(name) = self.relative(path) {
            if state.seen.len() < 16384 && kind != '?' {
                state.seen.insert((kind, name));
                return;
            }
        }
        // Unlocated inputs, errors, and oversized sets prohibit projection.
        // Do not publish arbitrary path strings from outside the package.
        state.opaque = true;
    }

    // rustc may request remapped dependency source for a span, even on
    // success. Preserve an exact NotFound response only under the pinned
    // compiler's virtual standard-library root. Never record an arbitrary
    // external name or grant permission on a successful external read.
    fn missing_library(&self, path: &Path) -> bool {
        const ROOT: &str = "/rustc/b90dc1e597db0bbc0cab0eccb39747b1a9d7e607/library/";
        let Some(tail) = path.to_str().and_then(|s| s.strip_prefix(ROOT)) else {
            return false;
        };
        if !tail.ends_with(".rs")
            || tail
                .split('/')
                .any(|s| s.is_empty() || s == "." || s == "..")
            || !tail
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"/_.-".contains(&c))
        {
            return false;
        }
        let mut state = self.state.lock().unwrap();
        if state.seen.len() >= 16384 {
            return false;
        }
        state.seen.insert(('S', tail.to_owned()));
        true
    }

    pub fn finish(&self) -> io::Result<()> {
        let mut out = io::BufWriter::new(File::create_new(&self.log)?);
        let state = self.state.lock().unwrap();
        writeln!(out, "branchline-inputs-v1")?;
        for (kind, name) in &state.seen {
            writeln!(out, "{kind}\t{name}")?;
        }
        let result = if state.opaque { "opaque" } else { "complete" };
        writeln!(out, "{result}\t{}", state.seen.len())?;
        out.flush()
    }
}

impl FileLoader for Inputs {
    fn file_exists(&self, path: &Path) -> bool {
        let found = RealFileLoader.file_exists(path);
        self.record(path, if found { '+' } else { '-' });
        found
    }

    fn read_file(&self, path: &Path) -> io::Result<String> {
        let result = RealFileLoader.read_file(path);
        if !matches!(&result, Err(e) if e.kind() == io::ErrorKind::NotFound && self.missing_library(path))
        {
            self.record(path, if result.is_ok() { 'T' } else { '?' });
        }
        result
    }

    fn read_binary_file(&self, path: &Path) -> io::Result<Arc<[u8]>> {
        let result = RealFileLoader.read_binary_file(path);
        self.record(path, if result.is_ok() { 'B' } else { '?' });
        result
    }

    fn current_directory(&self) -> io::Result<PathBuf> {
        RealFileLoader.current_directory()
    }
}
