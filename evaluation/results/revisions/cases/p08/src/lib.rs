// Constructed revision 16. The four compatibility edits are independent.
pub fn stable(x: u16) -> u16 { x.wrapping_add(16) }

#[cfg(feature = "compact")]
pub fn count() -> u16 { 1 }
#[cfg(not(feature = "compact"))]
pub fn count() -> u16 { 1 }

#[derive(Clone, Copy)]
pub struct Token(pub u16);
pub fn take(token: Token) -> u16 { token.0 }

#[cfg(not(feature = "compact"))]
pub fn encode(x: u8) -> [u8; 2] { [x; 2] }
#[cfg(feature = "compact")]
pub fn encode(x: u8) -> [u8; 2] { [x; 2] }

#[cfg(not(feature = "compact"))]
pub fn historical() -> u16 { 42 }
