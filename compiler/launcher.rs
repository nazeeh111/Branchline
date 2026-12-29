//! Find the active compiler's libraries before the dynamic linker loads the
//! pinned driver. Works after moving the package or installing another rustup
//! home. No download, shell interpolation or global loader paths.
#![forbid(unsafe_code)]

use std::{
    env,
    error::Error,
    ffi::OsStr,
    os::unix::process::CommandExt,
    path::{Path, PathBuf},
    process::{Command, ExitCode},
};

const COMMIT: &str = "b90dc1e597db0bbc0cab0eccb39747b1a9d7e607";
const HOST: &str = env!("BRANCHLINE_HOST");

fn query(rustc: &OsStr, args: &[&str]) -> Result<String, Box<dyn Error>> {
    let output = Command::new(rustc).args(args).output()?;
    if !output.status.success() {
        return Err(format!("cannot run {rustc:?} {args:?}").into());
    }
    Ok(String::from_utf8(output.stdout)?.trim_end().to_owned())
}

fn matches(version: &str) -> bool {
    [("commit-hash: ", COMMIT), ("host: ", HOST)]
        .iter()
        .all(|(key, want)| {
            let mut values = version.lines().filter_map(|line| line.strip_prefix(key));
            values.next() == Some(*want) && values.next().is_none()
        })
}

fn launch() -> Result<(), Box<dyn Error>> {
    let rustc = env::var_os("RUSTC")
        .filter(|p| !p.is_empty())
        .unwrap_or_else(|| "rustc".into());
    if !matches(&query(&rustc, &["-vV"])?) {
        return Err(format!("expected nightly-2026-03-05 for {HOST}. Set RUSTUP_TOOLCHAIN=nightly-2026-03-05 and check rustc -vV").into());
    }
    let root = PathBuf::from(query(&rustc, &["--print", "sysroot"])?);
    if !root.is_absolute() || !root.join("lib").is_dir() {
        return Err("active rustc returned an invalid sysroot".into());
    }
    let exe = env::current_exe()?;
    let base = exe
        .parent()
        .and_then(Path::parent)
        .ok_or("unexpected launcher location")?;
    let payload = base.join("libexec/branchline-rustc");
    if !payload.is_file() {
        return Err("keep the release bin and libexec directories together".into());
    }
    let args = env::args_os().skip(1).collect::<Vec<_>>();
    if args
        .iter()
        .any(|arg| arg == "--sysroot" || arg.to_string_lossy().starts_with("--sysroot="))
    {
        return Err("the packaged driver uses the active compiler sysroot".into());
    }
    let libs = env::join_paths([
        root.join("lib"),
        root.join("lib/rustlib").join(HOST).join("lib"),
    ])?;
    let variable = if cfg!(target_os = "macos") {
        "DYLD_LIBRARY_PATH"
    } else {
        "LD_LIBRARY_PATH"
    };
    let err = Command::new(payload)
        .env(variable, libs)
        .arg("--sysroot")
        .arg(root)
        .args(args)
        .exec();
    Err(err.into())
}

fn main() -> ExitCode {
    match launch() {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("branchline-driver: {e}");
            ExitCode::from(2)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exact_unambiguous_compiler_and_host_required() {
        let v = format!("rustc\ncommit-hash: {COMMIT}\nhost: {HOST}\n");
        assert!(matches(&v));
        assert!(!matches(&v.replace(HOST, "other")));
        assert!(!matches(&v.replace(COMMIT, "short")));
        assert!(!matches(&format!("{v}host: {HOST}")));
        assert!(!matches(&format!("{v}commit-hash: other")));
        assert!(!matches("unknown"));
    }
}
