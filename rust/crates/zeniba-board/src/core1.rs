//! The second core, with its own stack and thread executor.

use embassy_executor::Spawner;
use embassy_rp::Peri;
use embassy_rp::executor::Executor;
use embassy_rp::multicore::{Stack, spawn_core1};
use embassy_rp::peripherals::CORE1;
use static_cell::{ConstStaticCell, StaticCell};

use crate::config::CORE1_STACK_BYTES;

static STACK: ConstStaticCell<Stack<CORE1_STACK_BYTES>> = ConstStaticCell::new(Stack::new());
static EXECUTOR: StaticCell<Executor> = StaticCell::new();

/// Starts core 1. `init` runs there and spawns its first tasks.
pub fn start(core1: Peri<'static, CORE1>, init: impl FnOnce(Spawner) + Send + 'static) {
    // Neither cell is taken twice: `core1` is consumed here.
    spawn_core1(core1, STACK.take(), move || {
        EXECUTOR.init(Executor::new()).run(init)
    });
}
