pub trait Meter {
    fn reading(&self) -> u32;

    fn level(&self) -> u32 {
        self.reading() / 10
    }
}

pub fn over_limit(meter: &impl Meter) -> bool {
    meter.level() >= 8
}
