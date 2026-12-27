/// A real module with two functions that share a type.
pub struct Record {
    pub slot: u16,
}

impl Record {
    #[cfg(all(feature = "metrics", not(feature = "debug")))]
    pub fn read(channel: &api::Channel) -> Self {
        Self { slot: channel.slot() }
    }
}

#[cfg(any(feature = "archive", feature = "live"))]
pub fn write(record: Record) -> [u8; 2] {
    api::encode(&api::Channel(record.slot))
}
