//! The interrupt executor of each core, above its thread executor.
//!
//! What runs there goes before everything on the thread executor of its core.
//! `core1` says which way of waking the other core is safe: core 1 must never
//! wake a task of core 0's interrupt executor, so such a task waits only for
//! what core 0 sends.

use embassy_executor::SendSpawner;
use embassy_rp::executor::InterruptExecutor;
use embassy_rp::interrupt::{self, InterruptExt, Priority};

/// Below the handlers of the pins, the DMA and the timer, and below core 1's
/// FIFO handler, which has to be able to park the core.
const PRIORITY: Priority = Priority::P2;

static CORE0: InterruptExecutor = InterruptExecutor::new();
static CORE1: InterruptExecutor = InterruptExecutor::new();

#[embassy_rp::interrupt]
unsafe fn SWI_IRQ_0() {
    // SAFETY: the handler of the interrupt that `core0` started it with.
    unsafe { CORE0.on_interrupt() }
}

#[embassy_rp::interrupt]
unsafe fn SWI_IRQ_1() {
    // SAFETY: as above, for `core1`.
    unsafe { CORE1.on_interrupt() }
}

/// Starts core 0's interrupt executor. Call once, on core 0.
pub fn core0() -> SendSpawner {
    interrupt::SWI_IRQ_0.set_priority(PRIORITY);
    CORE0.start(interrupt::SWI_IRQ_0)
}

/// Starts core 1's interrupt executor. Call once, on core 1.
pub fn core1() -> SendSpawner {
    interrupt::SWI_IRQ_1.set_priority(PRIORITY);
    CORE1.start(interrupt::SWI_IRQ_1)
}
