//! Observe query results of ordinary source functions in a complete library.
//! An owner is named by rustc's actual dep-node key. A file name and location
//! help readers find it; neither a source label nor a hash permits cache reuse.
use crate::graph;
use rustc_hir::def::DefKind;
use rustc_middle::dep_graph::{DepKind, DepNode};
use rustc_middle::ty::TyCtxt;
use std::io::{BufWriter, Write};
use std::path::Path;

const MAX_FUNCTIONS: usize = 8192;

fn color(tcx: TyCtxt<'_>, node: &DepNode) -> &'static str {
    if tcx.dep_graph.is_green(node) {
        "green"
    } else if tcx.dep_graph.is_red(node) {
        "red"
    } else {
        "unmarked"
    }
}

pub fn save(tcx: TyCtxt<'_>, root: &Path) -> std::io::Result<()> {
    assert!(
        tcx.dep_graph.is_fully_enabled(),
        "expected incremental state"
    );
    let mut output = BufWriter::new(std::fs::File::create_new(root.join("owners.tsv"))?);
    writeln!(output, "branchline-owners-v1")?;
    let mut keys = if root.join("owner-profile").is_file() {
        Some(BufWriter::new(std::fs::File::create_new(
            root.join("owner-profile.tsv"),
        )?))
    } else {
        None
    };
    let (mut non_fn, mut expanded, mut limit, mut count) = (0, 0, 0, 0);
    for id in tcx.hir_body_owners() {
        let kind = match tcx.def_kind(id) {
            DefKind::Fn => "fn",
            DefKind::AssocFn => "method",
            _ => {
                non_fn += 1;
                continue;
            }
        };
        let span = tcx.def_span(id);
        if span.from_expansion() || span.is_dummy() {
            expanded += 1;
            continue;
        }
        if count == MAX_FUNCTIONS {
            limit += 1;
            continue;
        }
        let loc = tcx.sess.source_map().lookup_char_pos(span.lo());
        let name = tcx.item_name(id.to_def_id());
        let key = tcx.def_path_hash(id.to_def_id());
        let [ty, bc] = [DepKind::typeck, DepKind::mir_borrowck]
            .map(|k| DepNode::from_def_path_hash(tcx, key, k));
        assert_eq!(ty.key_fingerprint, bc.key_fingerprint);
        if let Some(dest) = &mut keys {
            // Match the pinned rustc_query_impl profiling_support.rs path,
            // including nonzero disambiguators of unnamed impls.
            let def = id.to_def_id();
            let mut path = tcx.crate_name(def.krate).to_string();
            for segment in tcx.def_path(def).data {
                path.push_str("::");
                path.push_str(&segment.data.to_string());
                if segment.disambiguator != 0 {
                    path.push_str(&format!("[{}]", segment.disambiguator));
                }
            }
            assert!(!path.contains(['\t', '\r', '\n']));
            writeln!(dest, "{}\t{path}", ty.key_fingerprint)?;
        }
        let types = tcx.typeck(id);
        let borrow = tcx.mir_borrowck(id);
        assert!(borrow.is_ok());
        let (ty_fingerprint, borrow_fingerprint) = tcx.with_stable_hashing_context(|mut hcx| {
            (
                rustc_middle::dep_graph::hash_result(&mut hcx, &types),
                rustc_middle::dep_graph::hash_result(&mut hcx, &borrow),
            )
        });
        let [tc, bcalls] = graph::counts(id);
        let file = loc.file.name.short().to_string();
        writeln!(
            output,
            "O\t{}\t{kind}\t{}\t{}\t{}\t{}\t{}\t{}\t{tc}\t{}\t{}\t{bcalls}\t{}\t{}",
            ty.key_fingerprint,
            name.as_str().escape_default(),
            file.escape_default(),
            loc.line,
            loc.col.0 + 1,
            ty_fingerprint,
            borrow_fingerprint,
            color(tcx, &ty),
            usize::from(tcx.dep_graph.debug_was_loaded_from_disk(ty)),
            color(tcx, &bc),
            usize::from(tcx.dep_graph.debug_was_loaded_from_disk(bc))
        )?;
        count += 1;
    }
    writeln!(output, "T\t{count}\t{expanded}\t{non_fn}\t{limit}")?;
    if let Some(dest) = &mut keys {
        dest.flush()?;
    }
    output.flush()
}
