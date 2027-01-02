pub struct Token;
#[cfg(feature = "hot")]
impl Token {
    pub fn hot(&self) -> u32 {
        5
    }
}
#[cfg(feature = "cold")]
impl Token {
    pub fn cold(&self) -> u32 {
        6
    }
}
