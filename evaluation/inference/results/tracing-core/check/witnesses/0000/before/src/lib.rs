pub fn __bl_q1() {
let _ = |value: api::Level, text: &str| text.parse().is_ok_and(|x| value == x);
}
