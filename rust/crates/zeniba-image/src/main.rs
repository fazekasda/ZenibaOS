//! The badge image. It sets the clock, finds the PSRAM, starts the serial log
//! and core 1, and idles.

#![no_std]
#![no_main]

use core::panic::PanicInfo;

use cortex_m_rt::{ExceptionFrame, exception};
use embassy_executor::Spawner;
use embassy_rp::binary_info::{self, EntryAddr};
use zeniba_board::{clock, core1, log, psram, reset};

/// What `picotool info` shows.
// SAFETY: the section holds only binary info entries, which is what the linker
// script and the boot information expect there.
#[unsafe(link_section = ".bi_entries")]
#[used]
static PICOTOOL_ENTRIES: [EntryAddr; 3] = [
    binary_info::rp_program_name!(c"ZenibaOS Rust experiment"),
    binary_info::rp_cargo_version!(),
    binary_info::rp_program_build_attribute!(),
];

#[embassy_executor::main(
    executor = "embassy_rp::executor::Executor",
    entry = "cortex_m_rt::entry"
)]
async fn main(spawner: Spawner) {
    let p = clock::init();
    // Before core 1 starts, see `psram::init`.
    let memory = psram::init(p.QMI_CS1, p.PIN_8, &p.CORE1);

    log::start(spawner, p.USB);
    match memory {
        Ok(memory) => log!("psram: {} bytes", memory.len()),
        // The system goes on without it. A later task shows it on the screen.
        Err(psram::NotFound) => log!("psram: not found"),
    }

    core1::start(p.CORE1, |spawner| {
        if let Ok(task) = core1_task() {
            spawner.spawn(task);
        }
    });

    core::future::pending::<()>().await;
}

#[embassy_executor::task]
async fn core1_task() {
    log!("core 1: started");
}

// RS20 replaces these three with a panic record and a fault page. cortex-m-rt's
// own fault handlers loop, which would leave one core stuck for good.
#[panic_handler]
fn panic(_info: &PanicInfo<'_>) -> ! {
    reset::chip()
}

// SAFETY: it does not return and uses nothing of the interrupted code.
#[exception]
unsafe fn HardFault(_frame: &ExceptionFrame) -> ! {
    reset::chip()
}

/// Every other exception or interrupt that nothing handles.
// SAFETY: as for `HardFault`.
#[exception]
unsafe fn DefaultHandler(_number: i16) -> ! {
    reset::chip()
}
