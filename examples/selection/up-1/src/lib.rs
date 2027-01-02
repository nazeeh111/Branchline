pub struct Token;
#[cfg(feature = "hot")]
impl Token {
    pub fn hot(&self) -> u32 {
        5
    }
}
