//! Optional pinned rustc extension. Each consumer reads the compiler's real
//! owner queries under its own guard. No compiler reference leaves this session.
#![feature(rustc_private)]
#![forbid(unsafe_code)]

extern crate rustc_driver;
extern crate rustc_interface;
extern crate rustc_middle;

use rustc_driver::{Callbacks, Compilation};
use rustc_interface::interface;
use rustc_middle::ty::TyCtxt;
use std::collections::BTreeMap;
use std::fmt::Write as _;
use std::path::Path;
use std::process::ExitCode;
use std::{env, fs, ptr};

struct Branchline;

impl Callbacks for Branchline {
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
            let loans = tcx.mir_borrowck(owner).expect("successful analysis");
            let shared = usize::from(answers.contains_key(&q));
            let (first_types, first_loans) = answers.entry(q).or_insert((types, loans));
            assert!(ptr::eq(types, *first_types) && ptr::eq(loans, *first_loans));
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
    rustc_driver::catch_with_exit_code(|| rustc_driver::run_compiler(&args, &mut Branchline))
}
