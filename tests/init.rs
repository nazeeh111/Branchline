use branchline::compiler::Scratch;
use serde_json::{json, Value};
use std::{fs, path::Path, process::Command};

fn package(dir: &Path, name: &str, extra: &str, source: &str) {
    fs::create_dir_all(dir.join("src")).unwrap();
    let data = format!("[package]\nname=\"{name}\"\nversion=\"1.0.0\"\nedition=\"2021\"\n{extra}");
    fs::write(dir.join("Cargo.toml"), data).unwrap();
    fs::write(dir.join("src/lib.rs"), source).unwrap();
}

fn cli(root: &Path, flags: &[&str], expected: i32) {
    let output = Command::new(env!("CARGO_BIN_EXE_branchline"))
        .current_dir(root)
        .args(flags)
        .output()
        .unwrap();
    assert_eq!(
        output.status.code(),
        Some(expected),
        "{} {}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
}

fn read(root: &Path, path: &str) -> Value {
    serde_json::from_slice(&fs::read(root.join(path)).unwrap()).unwrap()
}

#[test]
fn workspace_plans_preserve_client_policies_and_never_run_build_scripts() {
    let s = Scratch::new().unwrap();
    let root = &s.0;
    for (path, body) in [
        ("old", "pub fn needed(){}"),
        ("new", "pub fn unrelated(){}"),
    ] {
        let upstream = root.join(path);
        package(
            &upstream,
            "outer",
            "[workspace]\nmembers=[\"package\"]\n",
            "",
        );
        package(&upstream.join("package"), "bl_inventory", "", body);
    }
    let clients = root.join("a workspace");
    fs::create_dir(&clients).unwrap();
    fs::write(
        clients.join("Cargo.toml"),
        "[workspace]\nresolver=\"2\"\nmembers=[\"lib-a\", \"lib-b\", \"dev\"]\n",
    )
    .unwrap();
    package(&clients.join("lib-a"),"screen","[dependencies]\nlib={version=\"1\",package=\"bl_inventory\"}\n[features]\ndefault=[\"screen\"]\nscreen=[]\n",
        "#[cfg(feature=\"screen\")] pub fn read(){lib::needed()}\n");
    package(
        &clients.join("lib-b"),
        "log",
        "[dependencies]\nbl_inventory=\"1\"\n[features]\nlog=[]\n",
        "pub const X: u8=1;\n",
    );
    package(
        &clients.join("dev"),
        "dev",
        "[dev-dependencies]\nbl_inventory=\"1\"\n",
        "",
    );
    fs::write(
        clients.join("dev/build.rs"),
        "fn main(){panic!(\"metadata must not build\")}",
    )
    .unwrap();
    let request = [
        "init",
        "--package",
        "bl_inventory",
        "--baseline",
        "old",
        "--candidate",
        "new",
        "--downstream",
        "a workspace",
        "--downstream",
        "a workspace/lib-a/Cargo.toml",
        "--powerset",
        "--defaults",
        "both",
        "--out",
        "family",
    ];
    cli(root, &request, 0);
    let data = read(root, "family/plan.json");
    assert_eq!(data["features"], json!(["log", "screen"]));
    assert_eq!(data["revisions"][0]["id"], "v1.0.0");
    assert_eq!(data["revisions"][1]["id"], "v1.0.0-2");
    assert_eq!(data["consumers"].as_array().unwrap().len(), 3);
    let inventory = read(root, "family/inventory.json");
    assert_eq!(inventory["libraries"], 2);
    assert_eq!(
        inventory["packages"][0]["skipped"],
        "no direct normal dependency"
    );
    assert_eq!(
        inventory["packages"][1]["normal_edges"][0]["renamed"],
        "lib"
    );
    cli(root, &request, 2);
    assert_eq!(read(root, "family/plan.json"), data);
    cli(root, &["check", "family/plan.json", "--out", "report"], 1);
    let d = read(root, "report/report.json");
    assert_eq!(d["counts"]["builds"], 12);
    assert_eq!(d["counts"]["unresolved_comparisons"], 0, "{}", d["runs"]);
    assert_eq!(d["counts"]["regressions"], 3);
    for path in [
        "old",
        "new",
        "a workspace",
        "a workspace/lib-a",
        "a workspace/lib-b",
    ] {
        assert!(!root.join(path).join("Cargo.lock").exists());
    }
}

#[test]
fn unmatched_or_misspelled_inputs_cannot_be_clean_plans() {
    let s = Scratch::new().unwrap();
    let dir = &s.0;
    package(&dir.join("old"), "sample", "[workspace]\n", "");
    package(&dir.join("client"), "downstream", "[workspace]\n", "");
    let args = [
        "init",
        "--baseline",
        "old",
        "--candidate",
        "old",
        "--downstream",
        "client",
        "--out",
        "empty",
    ];
    cli(dir, &args, 3);
    assert_eq!(read(dir, "empty/inventory.json")["libraries"], 0);
    assert!(!dir.join("empty/plan.json").exists());
    package(
        &dir.join("client"),
        "downstream",
        "[workspace]\n[dependencies]\nsample=\"1\"\n",
        "",
    );
    cli(
        dir,
        &[
            "init",
            "--baseline",
            "old",
            "--candidate",
            "old",
            "--downstream",
            "client",
            "--features",
            "unknown",
            "--out",
            "bad",
        ],
        2,
    );
    assert!(!dir.join("bad/plan.json").exists());
}
