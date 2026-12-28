pub trait Meter {
    fn reading(&self) -> u32;
}
