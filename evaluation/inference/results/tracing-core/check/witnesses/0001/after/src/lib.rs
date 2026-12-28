pub fn __bl_q4() {
let _ = |value: api::metadata::Level, text: &str| text.parse().is_ok_and(|x| value == x);
}
