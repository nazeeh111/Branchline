pub fn __bl_q0() {
trait Extension { fn cmp_precedence(&self); }
impl Extension for api::Version { fn cmp_precedence(&self) {} }
let _ = |v: &api::Version| v.cmp_precedence();
}
