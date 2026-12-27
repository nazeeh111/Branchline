pub fn __bl_q1() {
use api::BufMut;
let mut buf = &mut [Default::default(); 8][..];
buf.put_u8(1);
}
