//! Admit only one owner of a fresh report directory, even when two CI
//! processes race for the same path. A completed report is never overwritten.
use crate::Result;
use std::{
    fs,
    path::{Path, PathBuf},
};

pub struct Lease(PathBuf);

impl Lease {
    pub fn acquire(out: &Path) -> Result<Self> {
        fs::create_dir_all(out)?;
        let out = out.canonicalize()?;
        if fs::read_dir(&out)?.next().is_some() {
            return Err(format!(
                "output {} is not empty, choose a new run directory",
                out.display()
            )
            .into());
        }
        let lock = out.join(".branchline-running");
        fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&lock)?;
        let hold = Self(lock);
        // A previous writer may have completed between inspection and creation.
        for entry in fs::read_dir(&out)? {
            if entry?.path() != hold.0 {
                return Err("output changed while acquiring the directory".into());
            }
        }
        Ok(hold)
    }
}

impl Drop for Lease {
    fn drop(&mut self) {
        if let Err(e) = fs::remove_file(&self.0) {
            eprintln!("branchline: could not remove output reservation: {e}");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn blocks_reentry_and_preserves_completed_data() {
        let scratch = crate::compiler::Scratch::new().unwrap();
        let out = scratch.0.join("report");
        let lease = Lease::acquire(&out).unwrap();
        assert!(Lease::acquire(&out).is_err());
        fs::write(out.join("report.json"), b"saved").unwrap();
        drop(lease);
        assert!(Lease::acquire(&out).is_err());
        assert_eq!(fs::read(out.join("report.json")).unwrap(), b"saved");
        assert!(!out.join(".branchline-running").exists());
    }
}
