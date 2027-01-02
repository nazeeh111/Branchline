pub struct Token;
#[cfg(feature = "cold")]
impl Token {
    pub fn cold(&self) -> u32 {
        6
    }
}
