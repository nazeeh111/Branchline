//! Mine concrete use-site obligations from rustdoc's public, expanded view.
//! Discovery is heuristic. Only paired cargo check results can be regressions.
mod document;
mod inference;
use crate::{
    compiler::{cargo_command, execute, manifest, Scratch},
    guard::NO,
    model::{Consumer, Family, Origin, Probe},
    Result,
};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque},
    fs,
    path::{Path, PathBuf},
};

struct Doc {
    root: PathBuf,
    data: Value,
}

impl Doc {
    fn load(f: &Family, rev: usize, mask: u64) -> Result<Self> {
        let scratch = Scratch::new()?;
        let dir = &scratch.0;
        let dep = &f.paths[rev];
        let requested = f.dependency_features(mask);
        let manifest = manifest(
            f,
            dep,
            Path::new("lib.rs"),
            &requested,
            f.plan.default_features,
        )?;
        fs::write(dir.join("Cargo.toml"), manifest)?;
        fs::write(dir.join("lib.rs"), "")?;
        let output = dir.join("target");
        let mut cmd = cargo_command(false, &output, dir)?;
        cmd.args(["rustdoc", "--lib", "--package", &f.plan.package]);
        let target = &f.plan.targets[0];
        let base = if target != "host" {
            cmd.arg("--target").arg(target);
            output.join(target)
        } else {
            output
        };
        // Do not treat lints from rustdoc on a historical crate as compiler
        // errors. These flags apply only to the discovery pass.
        cmd.args([
            "--",
            "-Z",
            "unstable-options",
            "--output-format",
            "json",
            "--cap-lints",
            "allow",
        ]);
        if execute(&mut cmd, dir, 600)? != Some(0) {
            let log = fs::read_to_string(dir.join("stderr"))?;
            return Err(format!("rustdoc for {} failed. Nightly and all dependencies must be available offline.\n{}",
                f.plan.revisions[rev].id,log.chars().take(1200).collect::<String>()).into());
        }
        let files = fs::read_dir(base.join("doc"))?
            .filter_map(|e| e.ok().map(|e| e.path()))
            .filter(|p| p.extension().is_some_and(|s| s == "json"))
            .collect::<Vec<_>>();
        if files.len() != 1 {
            return Err("rustdoc must produce exactly one crate JSON".into());
        }
        let data = document::parse(&fs::read(&files[0])?)?;
        let doc = Self {
            root: dep.clone(),
            data,
        };
        if !doc.item(&doc.data["root"])["inner"]["module"]["items"].is_array() {
            return Err("unsupported rustdoc JSON module layout".into());
        }
        Ok(doc)
    }
    fn item(&self, id: &Value) -> &Value {
        let name = if let Some(s) = id.as_str() {
            s.to_owned()
        } else {
            id.to_string()
        };
        &self.data["index"][&name]
    }
    fn loc(&self, item: &Value) -> Option<String> {
        let span = &item["span"];
        let file = Path::new(span["filename"].as_str()?);
        let rel = if file.is_absolute() {
            file.strip_prefix(&self.root).ok()?
        } else {
            file
        };
        if !rel
            .components()
            .all(|c| matches!(c, std::path::Component::Normal(_)))
        {
            return None;
        }
        Some(format!(
            "{}:{}-{}",
            rel.to_str()?,
            span["begin"][0].as_u64()?,
            span["end"][0].as_u64()?
        ))
    }
    fn exports(&self) -> BTreeMap<String, &Value> {
        let mut out = BTreeMap::new();
        let mut pending = VecDeque::from([("api".to_owned(), self.item(&self.data["root"]))]);
        let mut visited = BTreeSet::new();
        while let Some((parent, module)) = pending.pop_front() {
            if !visited.insert(module["id"].to_string()) {
                continue;
            }
            for id in list(&module["inner"]["module"]["items"]) {
                let child = self.item(id);
                if child["visibility"] != "public" {
                    continue;
                }
                let (item, name) = if let Some(export) = child["inner"].get("use") {
                    let referent = self.item(&export["id"]);
                    if export["is_glob"] == true {
                        if referent["crate_id"] == 0 {
                            pending.push_back((parent.clone(), referent));
                        }
                        continue;
                    }
                    (referent, export["name"].as_str())
                } else {
                    (child, child["name"].as_str())
                };
                let Some(name) = name else {
                    continue;
                };
                if item["crate_id"] != 0 || syn::parse_str::<syn::Ident>(name).is_err() {
                    continue;
                }
                let path = format!("{parent}::{name}");
                if item["inner"].get("module").is_some() {
                    pending.push_back((path, item));
                } else {
                    out.insert(path, item);
                }
            }
        }
        out
    }
    fn impls<'a>(&'a self, item: &Value) -> Vec<&'a Value> {
        let inner = inner(item);
        list(&inner["impls"])
            .iter()
            .chain(list(&inner["implementations"]))
            .map(|id| self.item(id))
            .filter(|v| {
                let i = &v["inner"]["impl"];
                i["is_synthetic"] != true && i["blanket_impl"].is_null() && !v["span"].is_null()
            })
            .collect()
    }
    fn names<'a>(&'a self, ids: &Value) -> BTreeMap<&'a str, &'a Value> {
        list(ids)
            .iter()
            .map(|id| self.item(id))
            .filter_map(|x| x["name"].as_str().map(|n| (n, x)))
            .collect()
    }
    fn methods<'a>(&'a self, impls: &[&Value]) -> BTreeMap<&'a str, &'a Value> {
        let mut out = BTreeMap::new();
        for i in impls {
            let body = &i["inner"]["impl"];
            if !body["trait"].is_null() {
                continue;
            }
            for (name, m) in self.names(&body["items"]) {
                if m["visibility"] == "public" && m["inner"].get("function").is_some() {
                    out.insert(name, m);
                }
            }
        }
        out
    }
}

fn list(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or(&[])
}
fn inner(v: &Value) -> &Value {
    v["inner"]
        .as_object()
        .and_then(|x| x.values().next())
        .unwrap_or(&Value::Null)
}
fn concrete(path: &str, item: &Value) -> String {
    let params = list(&inner(item)["generics"]["params"]);
    let args: Vec<_> = params
        .iter()
        .map(|p| {
            let k = &p["kind"];
            if k.get("const").is_some() {
                "16"
            } else if k.get("lifetime").is_some() {
                "'static"
            } else {
                "u32"
            }
        })
        .collect();
    if args.is_empty() {
        path.to_owned()
    } else {
        format!("{path}<{}>", args.join(", "))
    }
}
fn impl_name(v: &Value) -> &str {
    v["inner"]["impl"]["trait"]["path"]
        .as_str()
        .unwrap_or("")
        .rsplit("::")
        .next()
        .unwrap_or("")
}
fn trait_arg(v: &Value) -> Option<&str> {
    let ty = &v["inner"]["impl"]["trait"]["args"]["angle_bracketed"]["args"][0]["type"];
    ty["primitive"]
        .as_str()
        .or_else(|| ty["resolved_path"]["path"].as_str())
}
fn scalar(t: &Value) -> Option<String> {
    match t {
        Value::Null => Some("()".into()),
        v if v.get("primitive").is_some() => v["primitive"].as_str().map(str::to_owned),
        _ => None,
    }
}

#[derive(Debug)]
struct Proposal {
    body: String,
    origin: Origin,
    explicit: Option<String>,
}

fn diff(old: &Doc, new: &Doc, shadow: bool, inference: bool) -> Vec<Proposal> {
    let earlier = old.exports();
    let later = new.exports();
    let mut probes = vec![];
    let mut controls = BTreeMap::new();
    let mut emit = |rule: &str, symbol: &str, a: &Value, b: &Value, body: String| {
        probes.push(Proposal {
            body,
            explicit: None,
            origin: Origin {
                rule: rule.into(),
                symbol: symbol.into(),
                before: old.loc(a),
                after: new.loc(b),
            },
        });
    };
    for (path, pre) in earlier {
        let Some(&post) = later.get(&path) else {
            emit(
                "export-removed",
                &path,
                pre,
                &Value::Null,
                format!("use {path} as _;"),
            );
            continue;
        };
        let ty = concrete(&path, pre);
        if pre["inner"].get("function").is_some() {
            let a = &inner(pre)["sig"];
            let b = &inner(post)["sig"];
            if a != b {
                if let (Some(args), Some(ret)) = (
                    list(&a["inputs"])
                        .iter()
                        .map(|p| scalar(&p[1]))
                        .collect::<Option<Vec<_>>>(),
                    scalar(&a["output"]),
                ) {
                    emit(
                        "function-signature",
                        &path,
                        pre,
                        post,
                        format!("let _: fn({}) -> {ret} = {path};", args.join(", ")),
                    );
                }
            }
        }
        if pre["inner"].get("enum").is_some() {
            let variants = new.names(&inner(post)["variants"]);
            for (name, v) in old.names(&inner(pre)["variants"]) {
                let next = variants.get(name).copied().unwrap_or(&Value::Null);
                if inner(v)["kind"] == "plain" && inner(next)["kind"] != "plain" {
                    emit(
                        "unit-variant",
                        &format!("{path}::{name}"),
                        v,
                        next,
                        format!("let _: {ty} = {path}::{name};"),
                    );
                }
            }
        }
        let left = old.impls(pre);
        let right = new.impls(post);
        if pre["inner"].get("trait").is_some() {
            if shadow && post["inner"].get("trait").is_some() {
                let previous = old.names(&inner(pre)["items"]);
                for (name, added) in new.names(&inner(post)["items"]) {
                    let function = &added["inner"]["function"];
                    let args = list(&function["sig"]["inputs"]);
                    if previous.contains_key(name)
                        || function["has_body"] != true
                        || args.len() != 1
                        || args[0][0] != "self"
                        || args[0][1]["borrowed_ref"]["is_mutable"] != false
                        || syn::parse_str::<syn::Ident>(name).is_err()
                    {
                        continue;
                    }
                    emit(
                        "trait-method-collision",
                        &format!("{path}::{name}"),
                        pre,
                        added,
                        format!(
                            "let _ = {};",
                            crate::slice::collision(&ty, "Extension", name)
                        ),
                    );
                }
            }
            // An extra implementation for a mutable slice may make the
            // element type of an otherwise inferred buffer ambiguous.
            let slices = |items: &[&Value]| {
                items
                    .iter()
                    .copied()
                    .filter(|i| {
                        let r = &i["inner"]["impl"]["for"]["borrowed_ref"];
                        r["is_mutable"] == true && r["type"].get("slice").is_some()
                    })
                    .map(|i| i["id"].clone())
                    .collect::<Vec<_>>()
            };
            let a = slices(&left);
            let b = slices(&right);
            if a.len() == 1 && b.len() > 1 {
                let old_slice = old.item(&a[0]);
                let e = &inner(old_slice)["for"]["borrowed_ref"]["type"]["slice"];
                let added = b
                    .iter()
                    .map(|id| new.item(id))
                    .find(|i| inner(i)["for"]["borrowed_ref"]["type"]["slice"] != *e);
                let methods = old.names(&inner(pre)["items"]);
                let method = methods.iter().find(|(_, m)| {
                    let args = list(&inner(m)["sig"]["inputs"]);
                    args.len() == 2
                        && args[0][0] == "self"
                        && args[1][1]["primitive"] == "u8"
                        && inner(m)["header"]["is_unsafe"] == false
                });
                if let (Some(new_slice), Some((name, _))) = (added, method) {
                    emit("slice-impl-inference",&path,old_slice,new_slice,format!(
                        "use {path};\nlet mut buf = &mut [Default::default(); 8][..];\nbuf.{name}(1);"));
                }
            }
            continue;
        }
        if inference {
            for test in inference::tests(&ty, pre, post, &left, &right) {
                if let Some(body) = inference::explicit(&ty, &test) {
                    controls.insert(test.body.clone(), body);
                }
                emit(test.rule, &path, pre, test.origin, test.body);
            }
        }
        let has_old = |kind: &str| left.iter().any(|x| impl_name(x) == kind);
        for &i in &right {
            match impl_name(i) {
                "Clone" if !has_old("Clone") => {
                    emit(
                        "reference-clone",
                        &path,
                        pre,
                        i,
                        format!("let _ = |value: &{ty}| {{ let _: &{ty} = value.clone(); }};"),
                    );
                }
                "AsRef"
                    if has_old("AsRef")
                        && !left
                            .iter()
                            .any(|v| impl_name(v) == "AsRef" && trait_arg(v) == trait_arg(i)) =>
                {
                    let before = left.iter().find(|v| impl_name(v) == "AsRef").unwrap();
                    let tail = if trait_arg(before) == Some("str") {
                        ".len()"
                    } else {
                        ""
                    };
                    emit(
                        "as-ref-inference",
                        &path,
                        before,
                        i,
                        format!("let _ = |value: {ty}| {{ let _ = value.as_ref(){tail}; }};"),
                    );
                }
                _ => {}
            }
        }
        if has_old("Copy") && !right.iter().any(|v| impl_name(v) == "Copy") {
            emit(
                "copy-removed",
                &path,
                pre,
                post,
                format!("let _ = |value: {ty}| {{ let _first = value; let _second = value; }};"),
            );
        }
        let previous = old.methods(&left);
        let next = new.methods(&right);
        for (&method, &v) in &previous {
            if !next.contains_key(method) {
                let symbol = format!("{path}::{method}");
                emit(
                    "method-removed",
                    &symbol,
                    v,
                    post,
                    format!("let _ = <{ty}>::{method};"),
                );
            }
        }
        if shadow {
            for (method, added) in next {
                if previous.contains_key(method) {
                    continue;
                }
                let args = list(&inner(added)["sig"]["inputs"]);
                if args.is_empty()
                    || args[0][0] != "self"
                    || args[0][1]["borrowed_ref"]["is_mutable"] != false
                {
                    continue;
                }
                let (param, arg) = if args.len() == 1 {
                    (", _: u8", "1")
                } else {
                    ("", "")
                };
                emit("inherent-shadow",&format!("{path}::{method}"),pre,added,format!(
                    "trait Extension {{ fn {method}(&self{param}); }}\nimpl Extension for {ty} {{ fn {method}(&self{param}) {{}} }}\nlet _ = |v: &{ty}| v.{method}({arg});"));
            }
        }
    }
    for proposal in &mut probes {
        proposal.explicit = controls.get(&proposal.body).cloned();
    }
    probes
}

pub fn run(seed: &Path, out: &Path, shadow: bool) -> Result<i32> {
    run_with_inference(seed, out, shadow, false)
}

pub fn run_with_inference(seed: &Path, out: &Path, shadow: bool, inference: bool) -> Result<i32> {
    let mut f = Family::load(seed)?;
    if f.paths.len() != 2
        || f.plan.targets.len() != 1
        || !f.plan.probes.is_empty()
        || f.clients.len() != 1
        || f.clients[0].source.is_some()
        || f.clients[0].project.is_some()
    {
        return Err(
            "discovery expects two revisions, one target and no pre-existing probes or source"
                .into(),
        );
    }
    let _lease = crate::output::Lease::acquire(out)?;
    let mut pending = f.support;
    let mut contexts = vec![];
    let mut partial = false;
    let mut proposals = vec![];
    while pending != NO && contexts.len() < 32 {
        let mask = f.bdd.minimum(pending).unwrap();
        let zone = f.context(mask);
        pending = f.bdd.minus(pending, zone);
        let features = f.dependency_features(mask);
        let guard = f
            .forward
            .iter()
            .map(|(name, &g)| {
                let expr = &f.plan.forward[name];
                if f.bdd.holds(g, mask) {
                    format!("({expr})")
                } else {
                    format!("!({expr})")
                }
            })
            .collect::<Vec<_>>();
        let guard = if guard.is_empty() {
            "true".into()
        } else {
            guard.join(" && ")
        };
        match document::compare(&f, mask, shadow, inference) {
            Ok((changes, formats)) => {
                contexts.push(
                    json!({"features":features,"guard":guard,"proposed":changes.len(),
                    "rustdoc_formats":formats}),
                );
                for item in changes {
                    proposals.push((guard.clone(), item));
                }
            }
            Err(e) => {
                partial = true;
                contexts
                    .push(json!({"features":features,"guard":guard,"unresolved":e.to_string()}));
            }
        }
    }
    partial |= pending != NO || proposals.len() > 256;
    let mut plan = f.plan;
    let seed_support = plan.consumers[0].support.clone();
    plan.consumers.clear();
    let mut alternatives = BTreeMap::new();
    for (i, (guard, proposal)) in proposals.into_iter().take(256).enumerate() {
        let id = format!("d{i:03}-{}", proposal.origin.rule);
        if let Some(body) = proposal.explicit {
            alternatives.insert(id.clone(), body);
        }
        plan.probes.push(Probe {
            id: id.clone(),
            when: "true".into(),
            body: proposal.body,
            origin: Some(proposal.origin),
        });
        plan.consumers.push(Consumer {
            id: id.clone(),
            support: if seed_support == "true" {
                guard
            } else {
                format!("({seed_support}) && ({guard})")
            },
            probes: vec![id],
            source: None,
            project: None,
        });
    }
    for (rev, dir) in plan.revisions.iter_mut().zip(f.paths) {
        rev.path = crate::project::relative(&out.canonicalize()?, &dir);
    }
    let counts = plan.probes.len();
    let mut control_feature = None;
    if let Some((paired, feature)) = inference::controls(&plan, &alternatives) {
        Family::compile(paired.clone(), out)?;
        fs::write(
            out.join("controls.json"),
            serde_json::to_vec_pretty(&paired)?,
        )?;
        control_feature = Some(feature);
    }
    let evidence = json!({"schema":"branchline-discovery/1","contexts":contexts,"partial":partial,
        "unvisited_assignments":f.bdd.count(pending),"probes":counts,"speculative_shadow_probes":shadow,"inference_probes":inference,"control_feature":control_feature});
    fs::write(
        out.join("discovery.json"),
        serde_json::to_vec_pretty(&evidence)?,
    )?;
    if counts > 0 {
        Family::compile(plan.clone(), out)?;
        fs::write(out.join("plan.json"), serde_json::to_vec_pretty(&plan)?)?;
    }
    println!(
        "{counts} proposed consumers · {} contexts · {} unvisited assignments\n{}",
        contexts.len(),
        f.bdd.count(pending),
        out.display()
    );
    if partial || counts == 0 {
        Ok(3)
    } else {
        Ok(0)
    }
}
