use branchline_meter::Meter;

pub trait DisplayLevel {
    fn level(&self) -> u32;
}

impl<T: Meter> DisplayLevel for T {
    fn level(&self) -> u32 {
        self.reading().min(100)
    }
}

#[cfg(feature = "panel")]
pub fn pixel<T: Meter + DisplayLevel>(sensor: T) -> u32 {
    sensor.level()
}
