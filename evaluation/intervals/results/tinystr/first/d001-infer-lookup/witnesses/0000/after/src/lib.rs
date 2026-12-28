pub fn __bl_q0() {
let _ = |table: &::std::collections::HashMap<api::TinyAsciiStr<16>, u32>, text: &str| -> Option<u32> {
    table.get(&text.parse().ok()?).copied()
};
}
