//! The flash: its partitions, the rule for DMA and the one service that
//! erases and programs it. `DESIGN.md` states how they fit together.

pub mod dma;
pub mod layout;
mod service;
#[cfg(any(test, feature = "test-support"))]
pub mod sim;

#[cfg(test)]
mod service_tests;

pub use layout::{FLASH_BYTES, PAGE, Part, SECTOR};
pub use service::{
    CLIENTS, Client, Job, PAUSE_US, Port, Progress, QUIESCE_US, Ran, Service, Stats, Timeout, Unit,
};

/// Why a call failed. V1's `ZF_EINVAL` to `ZF_ECLIENT`, in the same order.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    /// Misaligned offset or length, or zero length.
    Invalid,
    /// Outside the partition, or across two partitions.
    Range,
    /// The partition is never written.
    ReadOnly,
    /// DMA or the other core did not become free in time, another job replaced
    /// the staged sector of this one, or the table of clients is full.
    Busy,
    /// Called from an interrupt handler, with interrupts masked or on core 1,
    /// or on a port that allows no change.
    Context,
    /// The flash does not read back what was written.
    Verify,
    /// A client refused to stop its DMA.
    Client,
}

/// The number of [`Error`]s.
pub const ERRORS: usize = 7;
