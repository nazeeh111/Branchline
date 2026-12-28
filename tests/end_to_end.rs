use branchline::compiler::Scratch;
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
    process::Command,
};

fn exe() -> Command {
    Command::new(env!("CARGO_BIN_EXE_branchline"))
}

struct Fixture(Scratch);
impl Fixture {
    fn new() -> Self {
        let s = Self(Scratch::new().unwrap());
        for (id, version, source) in [
            (
                "old",
                "1.0.0",
                "pub fn word()->u16 { 4 }\npub fn old_only(){}\n",
            ),
            (
                "new",
                "1.0.1",
                "pub fn word()->u8 { 4 }\npub fn new_only(){}\n",
            ),
        ] {
            let root = s.path(id);
            fs::create_dir_all(root.join("src")).unwrap();
            fs::write(root.join("Cargo.toml"),format!("[package]\nname=\"bl_input\"\nversion=\"{version}\"\nedition=\"2021\"\n[features]\nextra=[]\n")).unwrap();
            fs::write(root.join("src/lib.rs"), source).unwrap();
        }
        s
    }
    fn path(&self, name: &str) -> PathBuf {
        self.0 .0.join(name)
    }
    fn plan(&self, extra: Value) -> PathBuf {
        let mut plan = json!({"schema":1,"package":"bl_input",
            "revisions":[{"id":"published","path":"old"},{"id":"proposed","path":"new"}]});
        plan.as_object_mut()
            .unwrap()
            .extend(extra.as_object().unwrap().clone());
        let dest = self.path("plan.json");
        fs::write(&dest, serde_json::to_vec(&plan).unwrap()).unwrap();
        dest
    }
    fn run(&self, plan: &Path, name: &str, code: i32, args: &[&str]) -> Value {
        let dest = self.path(name);
        let result = exe()
            .arg("check")
            .arg(plan)
            .arg("--out")
            .arg(&dest)
            .args(args)
            .output()
            .unwrap();
        assert_eq!(
            result.status.code(),
            Some(code),
            "{} {}",
            String::from_utf8_lossy(&result.stdout),
            String::from_utf8_lossy(&result.stderr)
        );
        serde_json::from_slice(&fs::read(dest.join("report.json")).unwrap()).unwrap()
    }
}

#[test]
fn exact_partitions_replay_and_revision_lanes() {
    let f = Fixture::new();
    let plan = f.plan(json!({
        "features":["read","new","other"],
        "support":"!other || read",
        "probes":[
            {"id":"narrow","body":"let _noise = 2;\nlet _: u16 = api::word();","when":"read"},
            {"id":"fixed","body":"api::new_only();","when":"new"},
            {"id":"dup","body":"let _noise = 2;\nlet _: u16 = api::word();","when":"other"}
        ]
    }));
    let report = f.run(
        &plan,
        "verified",
        1,
        &["--audit", "--incremental", "--attribute"],
    );
    let row = &report["comparisons"][0];
    assert_eq!(report["family"]["queries"].as_array().unwrap().len(), 2);
    assert_eq!(row["retained"]["count"], 1);
    assert_eq!(row["regressed"]["count"], 2);
    assert_eq!(row["still_failing"]["count"], 2);
    assert_eq!(row["repaired"]["count"], 1);
    assert_eq!(row["unresolved"]["count"], 0);
    assert_eq!(report["study"]["disagreements"], 0);
    assert_eq!(report["counts"]["audit_checks"], 12);
    let w = &row["witnesses"][0];
    assert_eq!(w["features"], json!(["read"]));
    assert_eq!(w["statement_minimal"], true);
    assert_eq!(w["reductions"], 1);
    assert_eq!(w["diagnostic"]["code"], "E0308");
    assert_eq!(w["causes"][0]["verified"], true);
    for (side, ok) in [("before", true), ("after", false)] {
        let dir = f
            .path("verified")
            .join(w["path"].as_str().unwrap())
            .join(side);
        let body = fs::read_to_string(dir.join("src/lib.rs")).unwrap();
        assert!(!body.contains("noise"));
        assert!(!body.contains("cfg"));
        let out = Command::new("cargo")
            .current_dir(dir)
            .args([
                "check",
                "--lib",
                "--offline",
                "--locked",
                "--features",
                "read",
            ])
            .env("CARGO_TARGET_DIR", f.path("target"))
            .env("RUSTC_WORKSPACE_WRAPPER", "")
            .output()
            .unwrap();
        assert_eq!(
            out.status.success(),
            ok,
            "{}",
            String::from_utf8_lossy(&out.stderr)
        );
        if !ok {
            assert!(String::from_utf8_lossy(&out.stderr).contains("E0308"));
        }
    }
    let lookup = exe()
        .arg("explain")
        .arg(f.path("verified"))
        .args(["proposed", "consumer", "host", "read"])
        .output()
        .unwrap();
    assert!(lookup.status.success() && String::from_utf8_lossy(&lookup.stdout).contains("E0308"));
    let saved = fs::read(f.path("verified/report.json")).unwrap();
    let again = exe()
        .arg("check")
        .arg(plan)
        .arg("--out")
        .arg(f.path("verified"))
        .output()
        .unwrap();
    assert_eq!(again.status.code(), Some(2));
    assert_eq!(saved, fs::read(f.path("verified/report.json")).unwrap());
}

#[test]
fn family_cache_invalidates_trait_selection_after_a_feature_or_revision_change() {
    let f = Fixture::new();
    let initial = r#"
        pub struct Label;
        impl AsRef<str> for Label { fn as_ref(&self) -> &str { "label" } }
    "#;
    let added = r#"
        #[cfg(feature = "extra")]
        impl AsRef<[u8]> for Label { fn as_ref(&self) -> &[u8] { b"label" } }
    "#;
    fs::write(f.path("old/src/lib.rs"), initial).unwrap();
    fs::write(f.path("new/src/lib.rs"), format!("{initial}{added}")).unwrap();
    let plan = f.plan(json!({
        "revisions":[{"id":"published","path":"old"},{"id":"added","path":"new"},{"id":"reverted","path":"old"}],
        "features":["rich"],
        "forward":{"extra":"rich"},
        "probes":[
            {"id":"infer","body":"let _ = api::Label.as_ref();"},
            {"id":"annotate","body":"let _: &str = api::Label.as_ref();"}
        ],
        "consumers":[
            {"id":"implicit","probes":["infer"]},
            {"id":"explicit","probes":["annotate"]}
        ]
    }));
    let result = f.run(&plan, "shared", 1, &["--family-cache", "--audit"]);
    assert_eq!(result["mode"]["incremental"], true);
    assert_eq!(result["mode"]["family_cache"], true);
    assert_eq!(result["counts"]["audit_checks"], 12);
    assert_eq!(result["counts"]["regressions"], 1);
    assert_eq!(result["counts"]["unresolved_comparisons"], 0);
    assert_eq!(result["study"]["disagreements"], 0);
    let mut failures = 0;
    for run in result["runs"].as_array().unwrap() {
        if run["role"] == "batch" {
            assert_eq!(run["lane"], 0);
        } else {
            assert!(run["lane"].is_null());
        }
        if run["role"] == "audit" && run["status"] == "fail" {
            failures += 1;
            assert_eq!(run["revision"], "added");
            assert_eq!(run["requested"], json!(["extra"]));
            assert_eq!(run["client"], 0);
            assert_eq!(run["diagnostics"][0]["code"], "E0283");
        }
    }
    assert_eq!(failures, 1);
}

#[test]
fn multiple_added_conversions_reproduce_independently() {
    let f = Fixture::new();
    let base = "#[derive(Default)] pub struct Label;\n";
    let added = r#"
        impl From<u8> for Label { fn from(_:u8)->Self{Label} }
        impl From<u16> for Label { fn from(_:u16)->Self{Label} }
        impl From<u8> for Other { fn from(_:u8)->Self{Other} }
        pub struct Other;
    "#;
    fs::write(f.path("old/src/lib.rs"), base).unwrap();
    fs::write(f.path("new/src/lib.rs"), format!("{base}{added}")).unwrap();
    let plan = f.plan(json!({
        "probes":[
            {"id":"from","body":"let _: api::Label = From::from(Default::default());",
             "origin":{"rule":"infer-from","symbol":"api::Label"}}
        ]
    }));
    let data = f.run(&plan, "conversions", 1, &["--attribute", "--audit"]);
    let w = &data["comparisons"][0]["witnesses"][0];
    let found = w["causes"]
        .as_array()
        .unwrap()
        .iter()
        .find(|c| c["verified"] == true)
        .unwrap();
    let sites = found["impl_set"]["sites"].as_array().unwrap();
    assert_eq!(sites.len(), 2);
    for site in sites {
        assert!(site["key"].as_str().unwrap().ends_with("for Label"));
        let run = &data["runs"][site["retained"].as_u64().unwrap() as usize];
        assert_eq!(run["role"], "impl-control");
        assert_eq!(run["status"], "fail");
        assert_eq!(run["diagnostics"][0]["code"], w["diagnostic"]["code"]);
    }
    assert_eq!(
        fs::read_to_string(f.path("new/src/lib.rs")).unwrap(),
        format!("{base}{added}")
    );
}

#[test]
fn unobservable_errors_missing_sdk_and_budget_are_never_green() {
    let f = Fixture::new();
    let plan = f.plan(
        json!({"features":["a","b"],"probes":[{"id":"api","body":"api::old_only();","when":"a"}]}),
    );
    for (tag, opts) in [
        ("tiny", ["--max-checks", "0"]),
        ("no_context", ["--max-contexts", "0"]),
        ("no_direct", ["--max-witnesses", "0"]),
    ] {
        let v = f.run(&plan, tag, 3, &opts);
        assert!(v["comparisons"][0]["unresolved"]["count"].as_u64().unwrap() > 0);
        assert_eq!(v["counts"]["regressions"], 0);
    }
    let p = f.plan(json!({"targets":["not-a-rust-triple"]}));
    let missing = f.run(&p, "missing", 3, &[]);
    assert_eq!(missing["counts"]["unknown_builds"], 2);
    let p = f.plan(json!({"probes":[{"id":"uncoded","body":"compile_error!(\"stop\");"}]}));
    let uncoded = f.run(&p, "uncoded", 3, &[]);
    assert_eq!(uncoded["counts"]["unknown_builds"], 2);
}

#[test]
fn fallback_is_local_and_observes_real_cargo_features() {
    let f = Fixture::new();
    let p = f.plan(json!({"features":["opaque"],"probes":[
        {"id":"safe","body":"let _ = api::word();"},
        {"id":"macro","body":"#[cfg(feature = \"opaque\")] api::old_only();","when":"opaque"}]}));
    let v = f.run(&p, "opaque", 1, &["--audit"]);
    assert_eq!(v["counts"]["direct"], 2);
    assert_eq!(v["counts"]["audit_checks"], 2);
    assert_eq!(v["counts"]["regressions"], 1);
    assert_eq!(
        v["comparisons"][0]["regressed"]["minimum"],
        json!(["opaque"])
    );
    assert_eq!(v["family"]["queries"][1]["barrier"], "attribute");
}

#[test]
fn private_graph_must_select_actual_dependency() {
    let f = Fixture::new();
    let dir = f.path("client");
    fs::create_dir_all(dir.join("src")).unwrap();
    let source = "pub fn use_it() { let _: u16 = bl_input::word(); }\n";
    let toml="[package]\nname=\"downstream\"\nversion=\"0.2.0\"\nedition=\"2021\"\n[dependencies]\nbl_input=\"1\"\n";
    fs::write(dir.join("src/lib.rs"), source).unwrap();
    fs::write(dir.join("Cargo.toml"), toml).unwrap();
    let p = f.plan(
        json!({"consumers":[{"id":"full","project":{"package":"downstream","path":"client"}}]}),
    );
    let v = f.run(&p, "project", 1, &[]);
    assert_eq!(v["counts"]["direct"], 2);
    assert!(v["runs"][0]["dependency_edge"]
        .as_str()
        .unwrap()
        .contains("1.0.0"));
    assert!(v["runs"][1]["dependency_edge"]
        .as_str()
        .unwrap()
        .contains("1.0.1"));
    assert_eq!(fs::read_to_string(dir.join("Cargo.toml")).unwrap(), toml);
    assert!(!dir.join("Cargo.lock").exists());
    fs::write(
        dir.join("Cargo.toml"),
        toml.replace("bl_input=\"1\"", "bl_input={path=\"../old\"}"),
    )
    .unwrap();
    let ignored = f.run(&p, "ignored", 3, &[]);
    assert_eq!(ignored["counts"]["regressions"], 0);
    assert_eq!(ignored["counts"]["unresolved_comparisons"], 1);
}

#[test]
fn huge_sparse_support_stays_symbolic() {
    let f = Fixture::new();
    let names = (0..45).map(|i| format!("f{i}")).collect::<Vec<_>>();
    let p = f.plan(
        json!({"features":names,"support":"f0 && (!f1 || f42)","forward":{"extra":"f9 || f10"},
        "probes":[{"id":"word","body":"let _: u16 = api::word();","when":"f2 && !f44"}]}),
    );
    let v = f.run(&p, "symbolic", 1, &[]);
    assert_eq!(v["comparisons"][0]["support"]["count"], 3u64 << 42);
    assert_eq!(v["comparisons"][0]["regressed"]["count"], 3u64 << 40);
    assert_eq!(v["study"]["contexts"].as_array().unwrap().len(), 2);
    assert!(v["counts"]["cargo_checks"].as_u64().unwrap() < 20);
}

#[test]
fn rejects_malformed_contracts_before_cargo() {
    let f = Fixture::new();
    for fields in [
        json!({"features":["a","a"]}),
        json!({"features":["true"]}),
        json!({"support":"foo"}),
        json!({"support":"false"}),
        json!({"forward":{"dev":"unknown"}}),
        json!({"consumers":[{"id":"leak","probes":["missing"]}]}),
        json!({"probes":[{"id":"p","body":"} fn extra() {"}]}),
        json!({"probes":[{"id":"p","body":"let _ = 1;","typo":true}]}),
        json!({"targets":["--cfg"]}),
        json!({"schema":3}),
    ] {
        let p = f.plan(fields);
        let o = exe().arg("plan").arg(p).output().unwrap();
        assert_eq!(
            o.status.code(),
            Some(2),
            "{}",
            String::from_utf8_lossy(&o.stdout)
        );
    }
}

#[test]
fn direct_checks_each_revision_even_for_an_identical_path() {
    let f = Fixture::new();
    let path = f.plan(json!({"revisions":[
        {"id":"old","path":"old"}, {"id":"copy","path":"old"}
    ]}));
    let report = f.run(&path, "direct", 0, &["--direct"]);
    assert_eq!(report["counts"]["direct"], 2);
    assert_eq!(report["runs"].as_array().unwrap().len(), 2);
    let projected = f.run(&path, "shared", 0, &[]);
    assert_eq!(projected["runs"].as_array().unwrap().len(), 1);
}

#[test]
fn excessive_aggregate_is_rejected_before_any_build() {
    let f = Fixture::new();
    let features: Vec<_> = (0..48).map(|i| format!("v{i}")).collect();
    let consumers: Vec<_> = (0..256).map(|i| json!({"id":format!("c{i}")})).collect();
    let revisions: Vec<_> = (0..64)
        .map(|i| json!({"id":format!("r{i}"),"path":"old"}))
        .collect();
    let plan=f.plan(json!({"features":features,"consumers":consumers,"revisions":revisions,
        "targets":["host","i686-unknown-linux-gnu","wasm32-unknown-unknown","aarch64-apple-darwin"]}));
    let result = exe().arg("plan").arg(plan).output().unwrap();
    assert_eq!(result.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&result.stderr).contains("supported build count"));
}

#[test]
fn private_module_in_a_project_reduces_to_an_import_and_a_visibility_edit() {
    let f = Fixture::new();
    fs::write(
        f.path("old/src/lib.rs"),
        "pub mod messages { pub struct Original; }\n",
    )
    .unwrap();
    let source = "#[allow(dead_code)]\nmod messages { pub struct Original; pub struct New; }\n";
    fs::write(f.path("new/src/lib.rs"), source).unwrap();
    let dir = f.path("client");
    fs::create_dir_all(dir.join("src")).unwrap();
    fs::write(dir.join("Cargo.toml"),"[package]\nname=\"downstream\"\nversion=\"1.2.3\"\nedition=\"2021\"\n[dependencies]\nbl_input=\"1\"\n").unwrap();
    fs::write(
        dir.join("src/lib.rs"),
        "use bl_input::messages::Original;\npub fn make() -> Original {Original}\n",
    )
    .unwrap();
    let plan = f.plan(
        json!({"consumers":[{"id":"full","project":{"package":"downstream","path":"client"}}]}),
    );
    let result = f.run(&plan, "out", 1, &["--attribute"]);
    let witness = &result["comparisons"][0]["witnesses"][0];
    assert_eq!(witness["diagnostic"]["code"], "E0603");
    assert_eq!(witness["slice"]["call"], "use bl_input::messages");
    assert_eq!(witness["causes"][0]["verified"], true);
    assert_eq!(witness["causes"][0]["edit"], "restore mod messages");
    assert_eq!(
        fs::read_to_string(f.path("new/src/lib.rs")).unwrap(),
        source
    );
    let sarif: Value =
        serde_json::from_slice(&fs::read(f.path("out/branchline.sarif")).unwrap()).unwrap();
    let issue = &sarif["runs"][0]["results"][0];
    assert!(issue.get("locations").is_none());
    assert_eq!(issue["properties"]["diagnosticFile"], "lib.rs");
}

#[test]
fn cargo_feature_implications_can_share_whole_consumers() {
    let f = Fixture::new();
    let dir = f.path("client");
    fs::create_dir_all(dir.join("src")).unwrap();
    fs::write(
        dir.join("src/lib.rs"),
        "#[cfg(feature=\"go\")]\npub fn use_it(){ bl_input::old_only(); }\n",
    )
    .unwrap();
    fs::write(dir.join("Cargo.toml"),"[package]\nname=\"downstream\"\nversion=\"1.0.0\"\nedition=\"2021\"\n[dependencies]\nbl_input=\"1\"\n[features]\ndefault=[\"always\"]\nalways=[]\ngo=[]\nall=[\"go\"]\n").unwrap();
    let p = f.plan(json!({"features":["all","go","always"],
        "consumers":[{"id":"full","project":{"package":"downstream","path":"client"}}]}));
    let result = f.run(&p, "shared", 1, &["--share-features", "--audit"]);
    assert_eq!(result["counts"]["builds"], 16);
    assert_eq!(result["counts"]["direct"], 6);
    assert_eq!(result["counts"]["projected"], 10);
    assert_eq!(result["counts"]["audit_checks"], 10);
    assert_eq!(result["counts"]["regressions"], 6);
    assert_eq!(result["study"]["disagreements"], 0);
    assert_eq!(
        result["comparisons"][0]["witnesses"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    assert!(result["runs"][0]["feature_closure"]["resolved"]
        .as_array()
        .unwrap()
        .contains(&json!("always")));
}

#[test]
fn cfg_partition_preserves_cross_item_interactions_and_forwarded_features() {
    let f = Fixture::new();
    fs::write(
        f.path("client.rs"),
        r#"
        /// The two declarations must remain in the same crate.
        pub struct Holder(pub u16);
        #[cfg(all(feature="a",any(feature="b",feature="c")))]
        pub fn load() -> Holder { Holder(api::word()) }
    "#,
    )
    .unwrap();
    let p = f.plan(json!({"features":["a","b","c","d"],"forward":{"extra":"d"},
        "consumers":[{"id":"crate","source":"client.rs"}]}));
    let v = f.run(&p, "classes", 1, &["--share-features", "--audit"]);
    assert_eq!(v["counts"]["direct"], 8);
    assert_eq!(v["counts"]["projected"], 24);
    assert_eq!(v["counts"]["audit_checks"], 24);
    assert_eq!(v["counts"]["regressions"], 6);
    assert_eq!(v["study"]["disagreements"], 0);
    assert_eq!(
        v["comparisons"][0]["witnesses"].as_array().unwrap().len(),
        2
    );
    fs::write(
        f.path("client.rs"),
        "pub const ACTIVE: bool = cfg!(feature=\"a\");\n",
    )
    .unwrap();
    let opaque = f.run(&p, "single", 3, &["--share-features", "--max-direct", "2"]);
    assert_eq!(opaque["counts"]["projected"], 0);
    assert_eq!(opaque["counts"]["unknown_builds"], 30);
}

#[test]
fn dominance_accounts_for_uncertainty_and_does_not_read_the_checkout() {
    let f = Fixture::new();
    let path = Path::new("evaluation/results/native/plain");
    let run = |p: &Path| exe().arg("frontier").arg(p).arg("--json").output().unwrap();
    let out = run(path);
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let result: Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(result["supported_per_candidate"], 40);
    assert_eq!(
        result["candidates"][0]["strictly_better"][0]["candidate"],
        "preserve"
    );
    assert_eq!(result["candidates"][0]["strictly_better"][0]["avoided"], 3);
    let mut report: Value =
        serde_json::from_slice(&fs::read(path.join("report.json")).unwrap()).unwrap();
    let root = f.path("copy.json");
    report["comparisons"][2]["unresolved"] = report["comparisons"][2]["retained"].clone();
    report["comparisons"][2]["retained"] = report["comparisons"][2]["regressed"].clone();
    fs::write(&root, serde_json::to_vec(&report).unwrap()).unwrap();
    let partial = run(&root);
    assert!(partial.status.success());
    let result: Value = serde_json::from_slice(&partial.stdout).unwrap();
    assert_eq!(result["candidates"][0]["strictly_better"], json!([]));
    report["comparisons"][2]["retained"] = report["comparisons"][2]["unresolved"].clone();
    fs::write(&root, serde_json::to_vec(&report).unwrap()).unwrap();
    assert_eq!(run(&root).status.code(), Some(2));
}

#[test]
fn inactive_normal_edge_cannot_be_supplied_by_a_build_dependency() {
    let f = Fixture::new();
    let dir = f.path("client");
    fs::create_dir_all(dir.join("src")).unwrap();
    fs::write(dir.join("src/lib.rs"), "pub fn live() {}\n").unwrap();
    fs::write(
        dir.join("build.rs"),
        "fn main(){ let _=bl_input::word(); }\n",
    )
    .unwrap();
    fs::write(
        dir.join("Cargo.toml"),
        r#"[package]
name="downstream"
version="1.2.3"
edition="2021"
[build-dependencies]
bl_input="1"
[target.'cfg(any())'.dependencies]
bl_input="1"
"#,
    )
    .unwrap();
    let version = branchline::compiler::version("rustc").unwrap();
    let host = version
        .lines()
        .find_map(|x| x.strip_prefix("host: "))
        .unwrap();
    let p=f.plan(json!({"targets":["host",host],"consumers":[{"id":"full","project":{"package":"downstream","path":"client"}}]}));
    let v = f.run(&p, "inactive", 3, &[]);
    assert_eq!(v["counts"]["unknown_builds"], 4);
    assert!(v["runs"]
        .as_array()
        .unwrap()
        .iter()
        .all(|r| r["dependency_edge"].is_null()));
}

#[test]
fn skipped_audits_and_direct_only_families_respect_budgets() {
    let f = Fixture::new();
    let p = f.plan(json!({"features":["a"],"probes":[{"id":"call","body":"let _=api::word();"}]}));
    let v = f.run(&p, "skipped", 3, &["--audit", "--max-direct", "0"]);
    assert_eq!(v["study"]["skipped_audits"], 4);
    assert_eq!(v["counts"]["unresolved_comparisons"], 2);
    assert_eq!(v["comparisons"][0]["retained"]["count"], 0);
    let flags: Vec<_> = (0..48).map(|i| format!("f{i}")).collect();
    let forward: std::collections::BTreeMap<_, _> = flags.iter().map(|s| (s, s)).collect();
    let p=f.plan(json!({"features":flags,"forward":forward,"consumers":[{"id":"file","source":"old/src/lib.rs"}]}));
    let v = f.run(
        &p,
        "no-batch",
        3,
        &["--max-checks", "0", "--max-contexts", "1"],
    );
    assert_eq!(v["study"]["contexts"], json!([]));
    assert_eq!(v["counts"]["unknown_builds"], 1u64 << 49);
}

#[test]
fn an_intervention_must_repair_the_actual_feature_branch_of_a_project() {
    let f = Fixture::new();
    for name in ["old", "new"] {
        let dir = f.path(name);
        fs::write(
            dir.join("src/lib.rs"),
            r#"#[cfg(feature="extra")] include!("chosen.rs");
#[cfg(not(feature="extra"))] include!("alternate.rs");"#,
        )
        .unwrap();
        for file in ["chosen.rs", "alternate.rs"] {
            fs::write(
                dir.join("src").join(file),
                if name == "old" {
                    "pub mod hidden {}"
                } else {
                    "mod hidden {}"
                },
            )
            .unwrap();
        }
    }
    let client = f.path("client");
    fs::create_dir_all(client.join("src")).unwrap();
    fs::write(client.join("src/lib.rs"), "use bl_input::hidden;\n").unwrap();
    fs::write(
        client.join("Cargo.toml"),
        r#"[package]
name="downstream"
version="0.1.0"
edition="2021"
[dependencies]
bl_input={version="1",features=["extra"]}
"#,
    )
    .unwrap();
    let p = f.plan(
        json!({"consumers":[{"id":"full","project":{"package":"downstream","path":"client"}}]}),
    );
    let v = f.run(&p, "repair", 1, &["--attribute"]);
    let w = &v["comparisons"][0]["witnesses"][0];
    let causes = w["causes"].as_array().unwrap();
    assert!(causes
        .iter()
        .any(|a| a["verified"] == true && a["file"] == "src/chosen.rs" && a["scope"] == "project"));
    assert!(!causes
        .iter()
        .any(|a| a["verified"] == true && a["file"] == "src/alternate.rs"));
    for r in v["runs"].as_array().unwrap() {
        assert_eq!(r["resolved"], json!(["extra"]));
        if r["role"] != "slice" {
            assert!(r["dependency_edge"].is_string());
        }
    }
}

#[test]
fn new_default_method_reduces_only_the_two_reported_traits() {
    let f = Fixture::new();
    fs::write(f.path("old/src/lib.rs"), "pub trait Catalog {}\n").unwrap();
    let source = "pub trait Catalog {\n    /// Added in the candidate.\n    #[inline]\n    fn preview(&self) -> bool { true }\n}\n";
    fs::write(f.path("new/src/lib.rs"), source).unwrap();
    let dir = f.path("client");
    fs::create_dir_all(dir.join("src")).unwrap();
    fs::write(dir.join("Cargo.toml"),"[package]\nname=\"downstream\"\nversion=\"1.0.0\"\nedition=\"2021\"\n[dependencies]\nbl_input=\"1\"\n").unwrap();
    fs::write(dir.join("src/lib.rs"),
        "use bl_input::Catalog;\ntrait Unrelated {fn preview(&self);}\ntrait Extra {fn preview(&self)->u32;}\nfn use_it<T: Catalog + Extra>(x:T){let _:u32=x.preview();}\n").unwrap();
    let plan = f.plan(
        json!({"consumers":[{"id":"full","project":{"package":"downstream","path":"client"}}]}),
    );
    let result = f.run(&plan, "out", 1, &["--attribute", "--repair"]);
    let w = &result["comparisons"][0]["witnesses"][0];
    assert_eq!(w["diagnostic"]["code"], "E0034");
    assert_eq!(
        w["diagnostic"]["trait_candidates"],
        json!(["Catalog", "Extra"]),
        "{w}"
    );
    let call = w["slice"]["call"].as_str().expect("reduced generic call");
    assert!(call.contains("bl_input::Catalog + Extra") && call.contains("value.preview()"));
    assert!(!call.contains("Unrelated"));
    let cause = &w["causes"][0];
    assert_eq!(cause["scope"], "project");
    assert_eq!(cause["edit"], "remove default method Catalog::preview");
    assert_eq!(cause["verified"], true, "{w}");
    let repair = &w["repair"];
    assert_eq!(repair["replacement"], "Extra::preview(&x)", "{w}");
    assert_eq!(repair["checks"].as_array().unwrap().len(), 5);
    let patch = f.path("out/witnesses/0000/repair.patch");
    assert!(Command::new("git")
        .current_dir(&dir)
        .args(["apply", "--check", "--no-index"])
        .arg(&patch)
        .status()
        .unwrap()
        .success());
    assert!(fs::read_to_string(dir.join("src/lib.rs"))
        .unwrap()
        .contains("x.preview()"));
    assert_eq!(
        fs::read_to_string(f.path("new/src/lib.rs")).unwrap(),
        source
    );
}

#[test]
fn rename_follows_only_unresolved_internal_calls_in_the_dependency() {
    let f = Fixture::new();
    fs::write(f.path("old/src/lib.rs"), "pub trait Calendar {}\n").unwrap();
    let source = "pub trait Calendar { fn month(&self) -> u32 {1} }\npub fn m<T:Calendar>(v:T)->u32 {v.month()}\nmod uses;\n";
    let uses = "use super::Calendar;\npub fn read<T:Calendar>(v:T){let _=v.month();}\nstruct Clock; impl Clock {fn month(&self){}}\nfn unrelated(c:Clock) {c.month();}\n";
    fs::write(f.path("new/src/lib.rs"), source).unwrap();
    fs::write(f.path("new/src/uses.rs"), uses).unwrap();
    let plan = f.plan(json!({"probes":[{"id":"default","body":"trait Ext {fn month(&self);}\nfn call<T:api::Calendar+Ext>(v:T) { v.month(); }"}]}));
    let result = f.run(&plan, "out", 1, &["--attribute"]);
    let w = &result["comparisons"][0]["witnesses"][0];
    let causes = w["causes"].as_array().unwrap();
    assert_eq!(causes.len(), 2, "{w} {}", result["runs"]);
    assert_eq!(causes[0]["verified"], false);
    assert_eq!(causes[1]["verified"], true, "{w}");
    assert_eq!(causes[1]["edit"], "rename default method Calendar::month");
    assert_eq!(
        causes[1]["rename"]["removed_run"],
        causes[0]["intervention"]
    );
    let calls = causes[1]["rename"]["calls"].as_array().unwrap();
    assert_eq!(calls.len(), 2);
    assert!(calls.iter().all(|c| c["line"] == 2));
    assert_eq!(
        fs::read_to_string(f.path("new/src/lib.rs")).unwrap(),
        source
    );
    assert_eq!(fs::read_to_string(f.path("new/src/uses.rs")).unwrap(), uses);
}

#[test]
fn derived_clones_are_checked_as_precise_single_or_joint_interventions() {
    let f = Fixture::new();
    fs::write(
        f.path("old/src/lib.rs"),
        "pub struct Plain; pub struct Both;",
    )
    .unwrap();
    fs::write(
        f.path("new/src/lib.rs"),
        "#[derive(Debug, Clone)] pub struct Plain;\n#[derive(Clone, Copy)] pub struct Both;",
    )
    .unwrap();
    let plan = f.plan(json!({
      "probes":[
        {"id":"single","body":"let _ = |value: &api::Plain| { let _: &api::Plain = value.clone(); };"},
        {"id":"joint","body":"let _ = |value: &api::Both| { let _: &api::Both = value.clone(); };"}
      ],
      "consumers":[{"id":"plain","probes":["single"]},{"id":"both","probes":["joint"]}]
    }));
    let report = f.run(&plan, "derived", 1, &["--attribute", "--audit"]);
    assert_eq!(report["counts"]["regressions"], 2);
    assert_eq!(report["study"]["disagreements"], 0);
    let mut edits = vec![];
    for row in report["comparisons"].as_array().unwrap() {
        let witness = &row["witnesses"][0];
        assert_eq!(witness["diagnostic"]["code"], "E0308");
        let causes = witness["causes"].as_array().unwrap();
        let cause = causes.last().unwrap();
        assert_eq!(cause["verified"], true);
        edits.push(cause["edit"].as_str().unwrap());
        if row["client"] == "both" {
            assert_eq!(causes[0]["verified"], false);
            assert_eq!(causes[0]["edit"], "remove derived Clone for Both");
        }
    }
    edits.sort_unstable();
    assert_eq!(
        edits,
        [
            "remove derived Clone and Copy for Both",
            "remove derived Clone for Plain"
        ]
    );
    assert_eq!(
        fs::read_to_string(f.path("new/src/lib.rs")).unwrap(),
        "#[derive(Debug, Clone)] pub struct Plain;\n#[derive(Clone, Copy)] pub struct Both;"
    );
}

#[test]
fn linked_derives_keep_a_separate_negative_control() {
    let f = Fixture::new();
    let old = "pub struct Leaf; pub struct Branch(pub Leaf); pub enum Root {Wrapped(Branch)}";
    let new="#[derive(Clone)] pub struct Leaf; #[derive(Debug)] pub struct Other; #[derive(Clone)] pub struct Branch(pub Leaf); #[derive(Clone)] pub enum Root {Wrapped(Branch)}";
    fs::write(f.path("old/src/lib.rs"), old).unwrap();
    fs::write(f.path("new/src/lib.rs"), new).unwrap();
    let plan=f.plan(json!({"probes":[{"id":"leaf","body":"let _ = |x: &api::Leaf| {let _: &api::Leaf=x.clone();};"}]}));
    let report = f.run(&plan, "nested", 1, &["--attribute", "--audit"]);
    let w = &report["comparisons"][0]["witnesses"][0];
    let causes = w["causes"].as_array().unwrap();
    assert_eq!(causes.len(), 2);
    assert_eq!(causes[0]["verified"], false);
    assert_eq!(causes[1]["verified"], true);
    assert_eq!(
        causes[1]["edit"],
        "remove derived Clone for Leaf together with Branch, Root"
    );
    let group = &causes[1]["linked"];
    assert_eq!(group["blocked"], causes[0]["intervention"]);
    let ctrl = &report["runs"][group["control"].as_u64().unwrap() as usize];
    assert_eq!(ctrl["role"], "linked-control");
    assert_eq!(ctrl["status"], "fail");
    assert_eq!(ctrl["diagnostics"][0]["code"], "E0308");
    assert_eq!(fs::read_to_string(f.path("new/src/lib.rs")).unwrap(), new);
}
