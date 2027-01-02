//! Tufty pins, drivers, flash service and radio and USB set-up.
//!
//! `unsafe` is allowed here. Each block says why it is sound.

#![no_std]

pub mod buttons;
pub mod clock;
pub mod config;
pub mod core1;
pub mod executors;
pub mod fault;
pub mod flash;
pub mod i2c;
mod irq;
pub mod lights;
pub mod log;
mod mpu;
pub mod panel;
pub mod power;
pub mod psram;
pub mod reset;
pub mod stack;
pub mod watchdog;
