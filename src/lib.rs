#![forbid(unsafe_code)]
pub mod guard;
mod init;
mod isolate;
pub mod model;
pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;
pub mod compiler;
pub mod conditional;
pub mod engine;
pub mod evidence;

mod cases;
mod cli;
pub mod closure;
pub mod feature_repair;
mod frontier;
mod history;
mod observe;
mod output;
mod owners;
mod patch;
mod repair;
pub mod report;
pub mod source;
mod suite;
mod trace;
mod upgrades;
mod values;
pub use cli::entry;
pub mod cause;
pub mod discover;
pub mod project;
pub mod slice;

pub mod web;
