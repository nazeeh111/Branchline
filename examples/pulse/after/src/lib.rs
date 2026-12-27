pub struct Channel(pub u16);

impl Channel {
    #[cfg(not(feature = "compact"))]
    pub fn slot(&self) -> u16 { self.0 }
    #[cfg(feature = "compact")]
    pub fn slot(&self) -> u8 { self.0 as u8 }
    pub fn open(slot: u16) -> Self { Channel(slot) }
}

pub fn encode(c: &Channel) -> [u8; 2] { c.0.to_be_bytes() }
pub fn decode(bytes: [u8; 2]) -> Channel { Channel(u16::from_be_bytes(bytes)) }
