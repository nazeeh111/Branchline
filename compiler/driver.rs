//! Optional pinned rustc extension. Each consumer reads the compiler's real
//! owner queries under its own guard. No compiler reference leaves this session.
#![feature(rustc_private)]
#![forbid(unsafe_code)]

extern crate rustc_driver;
extern crate rustc_hir;
extern crate rustc_interface;
extern crate rustc_middle;
extern crate rustc_span;

use rustc_driver::{Callbacks, Compilation};
use rustc_hir::{ExprKind, HirId, Node};
use rustc_interface::interface;
use rustc_middle::ty::{self, TyCtxt};
use std::collections::BTreeMap;
use std::fmt::Write as _;
use std::path::Path;
use std::process::ExitCode;
use std::{env, fs, ptr};

mod dispatch;
mod graph;
mod inputs;
mod owners;

struct Branchline(Option<inputs::Inputs>);

// Deliberately coarse, pre-adjustment type categories. Do not compare pretty
// printed generic arguments, regions or crate-local definition IDs.
fn shape(t: ty::Ty<'_>) -> &'static str {
    match t.kind() {
        ty::Ref(_, _, m) if m.is_mut() => "mut-ref",
        ty::Ref(..) => "ref",
        ty::Adt(..) => "adt",
        ty::Bool => "bool",
        ty::Char => "char",
        ty::Int(kind) => kind.name_str(),
        ty::Uint(kind) => kind.name_str(),
        ty::Float(kind) => kind.name_str(),
        _ => "other",
    }
}

impl Callbacks for Branchline {
    fn config(&mut self, config: &mut interface::Config) {
        if let Some(input) = &self.0 {
            input.configure(config);
        }
        if env::var_os("BRANCHLINE_QUERY_DIR")
            .is_some_and(|root| Path::new(&root).join("trace-queries").is_file())
        {
            graph::configure(config);
        }
    }
    fn after_analysis<'tcx>(
        &mut self,
        _compiler: &interface::Compiler,
        tcx: TyCtxt<'tcx>,
    ) -> Compilation {
        // Only issue positive receipts for a successful analysis. A failing
        // batch will be separated and compiled again by the coordinator.
        if tcx.dcx().has_errors().is_some() {
            return Compilation::Continue;
        }
        let Some(directory) = env::var_os("BRANCHLINE_QUERY_DIR") else {
            return Compilation::Continue;
        };
        let root = Path::new(&directory);
        if root.join("project-owners").is_file() {
            owners::save(tcx, root).expect("record downstream function queries");
            if root.join("observe-dispatch").is_file() {
                dispatch::save(tcx, root).expect("record downstream method lookups");
            }
            return Compilation::Continue;
        }
        let input = fs::read_to_string(root.join("demands.tsv")).expect("read guarded demands");
        let mut owners = BTreeMap::new();
        for owner in tcx.hir_body_owners() {
            let path = tcx.def_path_str(owner.to_def_id());
            let name = path.rsplit("::").next().unwrap();
            if let Some(q) = name
                .strip_prefix("__bl_q")
                .and_then(|s| s.parse::<usize>().ok())
            {
                assert!(
                    owners.insert(q, owner).is_none(),
                    "duplicate compiler owner"
                );
            }
        }

        let mut output = String::from("branchline-queries-v1\n");
        let mut answers = BTreeMap::new();
        let trace = root.join("trace-queries").is_file();
        let mut fingerprints = BTreeMap::new();
        let observe = root.join("observe-types").is_file();
        let mut calls = String::from("branchline-methods-v1\n");
        for row in input.lines() {
            let q = row
                .split('\t')
                .next()
                .unwrap()
                .parse::<usize>()
                .expect("query id");
            let owner = owners[&q];
            // Two requests for the same body MUST see the identical allocations
            // in this TyCtxt. Identical formatted results would not suffice.
            let types = tcx.typeck(owner);
            let checked = tcx.mir_borrowck(owner);
            let loans = checked.expect("successful analysis");
            let shared = usize::from(answers.contains_key(&q));
            let (first_types, first_loans) = answers.entry(q).or_insert((types, loans));
            assert!(ptr::eq(types, *first_types) && ptr::eq(loans, *first_loans));
            if trace && shared == 0 {
                // Hash the return values here, not the dep-node key. No private
                // table or borrowed reference is carried into another session.
                let hash = tcx.with_stable_hashing_context(|mut hcx| {
                    rustc_middle::dep_graph::hash_result(&mut hcx, &types)
                });
                let borrow = tcx.with_stable_hashing_context(|mut hcx| {
                    rustc_middle::dep_graph::hash_result(&mut hcx, &checked)
                });
                fingerprints.insert(q, (hash.to_string(), borrow.to_string()));
            }
            if observe && shared == 0 {
                // Generated carriers put one LF immediately after the opening
                // brace. Offsets in this side table refer to the query text.
                let base = tcx.hir_body_owned_by(owner).value.span.lo().0 + 2;
                write!(calls, "{q}").unwrap();
                for (local_id, def) in types.type_dependent_defs().items_in_stable_order() {
                    if def.is_err() {
                        continue;
                    }
                    let id = HirId {
                        owner: types.hir_owner,
                        local_id,
                    };
                    let Node::Expr(expr) = tcx.hir_node(id) else {
                        continue;
                    };
                    let ExprKind::MethodCall(segment, ..) = expr.kind else {
                        continue;
                    };
                    if expr.span.from_expansion() || expr.span.lo().0 < base {
                        continue;
                    }
                    let start = expr.span.lo().0 - base;
                    let end = expr.span.hi().0 - base;
                    let name = segment.ident.name;
                    let kind = shape(types.expr_ty(expr));
                    write!(calls, "\t{start}:{end}:{name}:{kind}").unwrap();
                }
                calls.push('\n');
            }
            let nodes = types.node_types().items_in_stable_order().len();
            write!(output, "{row}\t{nodes}\t{shared}").unwrap();
            for (_, def) in types.type_dependent_defs().items_in_stable_order() {
                if let Ok((_, id)) = def {
                    let name = tcx.def_path_str(*id);
                    write!(output, "\t{}", name.escape_default()).unwrap();
                }
            }
            output.push('\n');
        }
        assert_eq!(answers.len(), owners.len(), "unclaimed compiler owner");
        if trace {
            graph::save(tcx, root, &owners, &fingerprints).expect("write query graph");
        }
        if observe {
            fs::write(root.join("methods.tsv"), calls).expect("write method observations");
        }
        fs::write(root.join("answers.tsv"), output).expect("write guarded query evidence");
        Compilation::Continue
    }
}

fn main() -> ExitCode {
    let mut args: Vec<_> = env::args().collect();
    if !args
        .iter()
        .any(|a| a == "--sysroot" || a.starts_with("--sysroot="))
    {
        args.extend([
            "--sysroot".to_owned(),
            env!("BRANCHLINE_SYSROOT").to_owned(),
        ]);
    }
    let mut callbacks = Branchline(inputs::Inputs::requested());
    let code =
        rustc_driver::catch_with_exit_code(|| rustc_driver::run_compiler(&args, &mut callbacks));
    if code == ExitCode::SUCCESS {
        if let Some(trace) = callbacks.0 {
            trace.finish().expect("save compiler inputs");
        }
    }
    code
}
