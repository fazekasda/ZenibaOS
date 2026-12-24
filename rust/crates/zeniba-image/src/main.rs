//! The badge image. It sets the clock, finds the PSRAM, starts the serial log
//! and core 1, draws a test picture and logs the buttons.

#![no_std]
#![no_main]

use core::panic::PanicInfo;

use cortex_m_rt::{ExceptionFrame, exception};
use embassy_executor::Spawner;
use embassy_rp::binary_info::{self, EntryAddr};
use embassy_time::Timer;
use static_cell::ConstStaticCell;
use zeniba_board::buttons::Buttons;
use zeniba_board::panel::{self, Panel};
use zeniba_board::{clock, core1, log, psram, reset};

/// Fills the PSRAM with a pattern and reads it back. Off: turn it on for a
/// bring-up run. It writes nothing to flash, see [`pattern`].
const PSRAM_EXERCISE: bool = false;

/// Rows drawn at a time.
const STRIP_ROWS: usize = 40;
static STRIP: ConstStaticCell<[u16; panel::WIDTH * STRIP_ROWS]> =
    ConstStaticCell::new([0; panel::WIDTH * STRIP_ROWS]);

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
    let memory = match memory {
        Ok(memory) => {
            log!("psram: {} bytes", memory.len());
            Some(memory)
        }
        // The system goes on without it. A later task shows it on the screen.
        Err(psram::NotFound) => {
            log!("psram: not found");
            None
        }
    };

    core1::start(p.CORE1, |spawner| {
        if let Ok(task) = core1_task(memory) {
            spawner.spawn(task);
        }
    });

    let mut panel = Panel::new(panel::Parts {
        pio: p.PIO1,
        dma: p.DMA_CH0,
        power: p.PIN_41,
        backlight_slice: p.PWM_SLICE5,
        backlight: p.PIN_26,
        cs: p.PIN_27,
        dc: p.PIN_28,
        wr: p.PIN_30,
        rd: p.PIN_31,
        d0: p.PIN_32,
        d1: p.PIN_33,
        d2: p.PIN_34,
        d3: p.PIN_35,
        d4: p.PIN_36,
        d5: p.PIN_37,
        d6: p.PIN_38,
        d7: p.PIN_39,
    })
    .await;
    panel.set_backlight(230);
    if draw(&mut panel, STRIP.take()).await.is_err() {
        log!("panel: a strip does not fit");
    }

    let buttons = Buttons::new(p.PIN_6, p.PIN_11, p.PIN_10, p.PIN_9, p.PIN_7, p.PIN_22);
    let mut last = buttons.read();
    loop {
        Timer::after_millis(20).await;
        let now = buttons.read();
        if now != last {
            log!("buttons: {:06b}", now.bits());
            last = now;
        }
    }
}

/// One plain colour above, eight colour bars below.
async fn draw(panel: &mut Panel, strip: &mut [u16]) -> Result<(), panel::BadArea> {
    const PLAIN: u16 = 0x001f;
    const BARS: [u16; 8] = [
        0xffff, 0xffe0, 0x07ff, 0x07e0, 0xf81f, 0xf800, 0x001f, 0x0000,
    ];
    for y in (0..panel::HEIGHT).step_by(STRIP_ROWS) {
        if y < panel::HEIGHT / 2 {
            strip.fill(PLAIN);
        } else {
            for row in strip.as_chunks_mut::<{ panel::WIDTH }>().0 {
                for (bar, colour) in row
                    .as_chunks_mut::<{ panel::WIDTH / BARS.len() }>()
                    .0
                    .iter_mut()
                    .zip(BARS)
                {
                    bar.fill(colour);
                }
            }
        }
        panel.write_rows(y, strip).await?;
    }
    Ok(())
}

#[embassy_executor::task]
async fn core1_task(memory: Option<&'static mut [u8]>) {
    log!("core 1: started");
    if PSRAM_EXERCISE && let Some(memory) = memory {
        log!("psram: {} wrong words", pattern(memory));
    }
}

/// Writes a different word to every place, then counts those that read back
/// wrong.
///
/// The later hardware gate also asks that such a pattern survives 1,000 flash
/// writes. The write part is left out: docs/storage.md lists no flash that is
/// free for it. The reserved tail is never written, and the volumes hold data.
fn pattern(memory: &mut [u8]) -> usize {
    let word = |i: usize| (i as u32).wrapping_mul(0x9e37_79b9).to_le_bytes();
    for (i, place) in memory.as_chunks_mut::<4>().0.iter_mut().enumerate() {
        *place = word(i);
    }
    memory
        .as_chunks::<4>()
        .0
        .iter()
        .enumerate()
        .filter(|&(i, place)| *place != word(i))
        .count()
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
