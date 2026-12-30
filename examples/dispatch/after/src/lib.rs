pub struct Legacy;
pub struct Compact;

impl core::fmt::Display for Legacy {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.write_str("legacy")
    }
}

mod display;
#[cfg(feature = "fast")]
mod export;
#[cfg(feature = "fast")]
pub use export::Packet;
#[cfg(not(feature = "fast"))]
pub use Legacy as Packet;
#[cfg(feature = "rescue")]
mod rescue;
