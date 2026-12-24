//! The badge image. Today it starts Embassy and idles.

#![no_std]
#![no_main]

use core::panic::PanicInfo;

use embassy_executor::Spawner;
use embassy_rp::binary_info::{self, EntryAddr};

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
async fn main(_spawner: Spawner) {
    let _peripherals = embassy_rp::init(Default::default());
    core::future::pending::<()>().await;
}

// RS20 replaces this with a panic record and a fault page.
#[panic_handler]
fn panic(_info: &PanicInfo<'_>) -> ! {
    cortex_m::peripheral::SCB::sys_reset()
}
