#[cfg_attr(feature = "wire", derive(serde::Deserialize))]
pub struct Queue {
    pub workers: usize,
}

pub fn key() -> &'static str {
    branchline_settings::setting_name()
}
