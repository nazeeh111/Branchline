use gauge::Token;
pub trait Read {
    fn hot(&self) -> u32;
    fn cold(&self) -> u32;
}
impl Read for Token {
    fn hot(&self) -> u32 {
        0
    }
    fn cold(&self) -> u32 {
        1
    }
}
pub fn sample(π: Token) -> u32 {
    π.hot() + π.cold()
}
