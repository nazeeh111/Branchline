//! Observe method lookup in the caller's own unmodified HIR. The receipt
//! describes compile-time selection, never the runtime target of a vtable.
use rustc_hir::def::{DefKind, Res};
use rustc_hir::{ExprKind, HirId, Node, QPath};
use rustc_middle::ty::{self, TyCtxt, TypeVisitableExt};
use rustc_span::Span;
use std::collections::BTreeSet;
use std::io::{self, Write};
use std::path::Path;

fn place(tcx: TyCtxt<'_>, root: &Path, span: Span) -> Option<String> {
    if span.from_expansion() || span.is_dummy() {
        return None;
    }
    let pos = tcx.sess.source_map().lookup_char_pos(span.lo());
    let name = pos.file.name.clone().into_local_path()?;
    let name = name
        .strip_prefix(root)
        .ok()?
        .to_str()?
        .replace(std::path::MAIN_SEPARATOR, "/");
    if name.contains(['\t', '\n', '\r']) {
        return None;
    }
    Some(format!("{name}\t{}\t{}", pos.line, pos.col.0 + 1))
}

pub fn save(tcx: TyCtxt<'_>, folder: &Path) -> io::Result<()> {
    let manifest = std::env::var_os("CARGO_MANIFEST_DIR").ok_or(io::ErrorKind::NotFound)?;
    let root = Path::new(&manifest);
    // The type printer embeds absolute local paths in closure locations.
    // Keep local positions, independent of the report's temporary directory.
    let local_path = format!("@{}/", root.display());
    let mut rows = BTreeSet::new();
    let mut skipped = 0usize;
    let mut bytes = 0usize;
    let mut duplicates = 0usize;
    // Closures can share a TypeckResults with an enclosing function. Visit
    // each table once, including a constant or static with its own table.
    let mut tables = std::collections::HashSet::new();
    for owner in tcx.hir_body_owners() {
        if !matches!(
            tcx.def_kind(owner),
            DefKind::Fn
                | DefKind::AssocFn
                | DefKind::Const { .. }
                | DefKind::Static { .. }
                | DefKind::AssocConst { .. }
                | DefKind::AnonConst
                | DefKind::InlineConst
        ) {
            continue;
        }
        let results = tcx.typeck(owner);
        if !tables.insert(results.hir_owner.def_id) {
            continue;
        }
        for (local_id, _) in results.node_types().items_in_stable_order() {
            let id = HirId {
                owner: results.hir_owner,
                local_id,
            };
            let Node::Expr(expr) = tcx.hir_node(id) else {
                continue;
            };
            let (kind, ident, did, receiver, call_id) = match expr.kind {
                ExprKind::MethodCall(segment, recv, _, _) => {
                    let Some(did) = results.type_dependent_def_id(id) else {
                        skipped += 1;
                        continue;
                    };
                    ("dot", segment.ident, did, Some(recv), id)
                }
                ExprKind::Call(callee, args) => {
                    let ExprKind::Path(ref path) = callee.kind else {
                        continue;
                    };
                    let Res::Def(DefKind::AssocFn, did) = results.qpath_res(path, callee.hir_id)
                    else {
                        continue;
                    };
                    let segment = match path {
                        QPath::Resolved(_, p) => p.segments.last().unwrap(),
                        QPath::TypeRelative(_, p) => *p,
                    };
                    let receiver = if tcx.associated_item(did).is_method() {
                        args.first()
                    } else {
                        None
                    };
                    ("qualified", segment.ident, did, receiver, callee.hir_id)
                }
                ExprKind::Path(ref path) => {
                    let Res::Def(DefKind::AssocFn, did) = results.qpath_res(path, id) else {
                        continue;
                    };
                    if let Node::Expr(parent) = tcx.parent_hir_node(id) {
                        if matches!(parent.kind,ExprKind::Call(f,_) if f.hir_id==id) {
                            continue;
                        }
                    }
                    let segment = match path {
                        QPath::Resolved(_, p) => p.segments.last().unwrap(),
                        QPath::TypeRelative(_, p) => *p,
                    };
                    ("reference", segment.ident, did, None, id)
                }
                _ => continue,
            };
            if expr.span.from_expansion() {
                skipped += 1;
                continue;
            }
            let Some(at) = place(tcx, root, ident.span) else {
                skipped += 1;
                continue;
            };
            let tr = tcx.trait_of_assoc(did);
            // A trait declaration alone can hide a change between two
            // implementations for the same receiver (e.g. Rule<u8> and
            // Rule<u16>). Use the argument list on the callee for UFCS.
            let env = ty::TypingEnv::post_analysis(tcx, owner);
            let params = results.node_args(call_id);
            let normalized = tcx.try_normalize_erasing_regions(env, params).ok();
            let args = normalized.unwrap_or(params);
            let arguments = args
                .iter()
                .filter(|a| a.as_region().is_none())
                .map(|a| a.to_string())
                .collect::<Vec<_>>()
                .join(", ");
            let mut instance = String::new();
            let mut implementation = None;
            if normalized.is_some()
                && !args.has_non_region_param()
                && !args.has_escaping_bound_vars()
            {
                if let Ok(Some(item)) = ty::Instance::try_resolve(tcx, env, did, args) {
                    if let ty::InstanceKind::Item(method) = item.def {
                        instance = tcx.def_path_str(method);
                        if method.is_local() {
                            implementation = place(tcx, root, tcx.def_span(method));
                            if implementation.is_none() {
                                instance.clear();
                            }
                        }
                    }
                }
            }
            let origin = implementation.as_deref().unwrap_or("\t0\t0");
            let local = did.is_local();
            let decl = if local {
                place(tcx, root, tcx.def_span(did))
            } else {
                None
            };
            let krate = tcx.crate_name(did.krate);
            let path = tcx.def_path_str(did);
            let ty = results.expr_ty(expr);
            let raw = receiver
                .map(|r| results.expr_ty(r).to_string())
                .unwrap_or_default();
            let adjusted = receiver
                .map(|r| results.expr_ty_adjusted(r).to_string())
                .unwrap_or_default();
            let trait_name = tr.map(|t| tcx.item_name(t).to_string()).unwrap_or_default();
            let own = usize::from(local);
            let location = decl.as_deref().unwrap_or("\t0\t0");
            let name = ident.name;
            // The fields after 'location' are presentation text from rustc.
            // Reject control characters rather than treating them as columns.
            let value = ty.to_string();
            if [&path, &raw, &adjusted, &value, &instance, &arguments]
                .iter()
                .any(|s| s.contains(['\t', '\n', '\r']))
            {
                skipped += 1;
                continue;
            }
            let row=format!("{at}\t{kind}\t{name}\t{own}\t{krate}\t{path}\t{trait_name}\t{location}\t{raw}\t{adjusted}\t{value}\t{arguments}\t{instance}\t{origin}").replace(&local_path,"@");
            if rows.len() >= 32768 || bytes + row.len() > 8 * 1024 * 1024 {
                skipped += 1;
                continue;
            }
            bytes += row.len();
            if !rows.insert(row) {
                duplicates += 1;
            }
        }
    }
    let mut out = io::BufWriter::new(std::fs::File::create_new(folder.join("dispatch.tsv"))?);
    writeln!(out, "branchline-dispatch-v2")?;
    for row in &rows {
        writeln!(out, "{row}")?;
    }
    writeln!(out, "T\t{}\t{skipped}\t{duplicates}", rows.len())?;
    out.flush()
}
