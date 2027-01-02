//! The badge image. It protects memory, sets the clock, finds the PSRAM, starts the serial log
//! and core 1, draws a test picture, logs the time of the clock chip and the power
//! and then hands the panel and the buttons to the display. After a fault it
//! shows the page of the fault and no test picture.

#![no_std]
#![no_main]

mod display;
mod drive;
mod system;

use core::hint::black_box;
use core::panic::PanicInfo;

use embassy_executor::Spawner;
use embassy_rp::binary_info::{self, EntryAddr};
use embassy_time::{Instant, Timer};
use static_cell::ConstStaticCell;
use zeniba_board::buttons::Buttons;
use zeniba_board::i2c::{self, Clock, ClockPort, SystemClock, Time};
use zeniba_board::panel::{self, Panel, Picture};
use zeniba_board::power::{self, Battery, Power};
use zeniba_board::watchdog::{self, Party};
use zeniba_board::{clock, core1, executors, fault, flash, log, psram, reset, stack};
use zeniba_core::{Generations, Slot};
use zeniba_store::private::{Memory, Private};
use zeniba_store::public::{self, Public};
use zeniba_ui::{Command, Frame, STRIP, Strip, SystemPage, SystemUi};

use crate::display::COMMANDS;

/// Fills the PSRAM with a pattern and reads it back. Off: turn it on for a
/// bring-up run. It writes nothing to flash, see [`pattern`].
const PSRAM_EXERCISE: bool = false;

/// A failure to plant for a badge run, or `None`. Each must restart the badge and
/// show its record in the log of the next start. It comes [`PLANT_AFTER_MS`]
/// after the start, so that three of them in a row also show a safe start.
const PLANT: Option<Plant> = OF_THE_BUILD;
/// Plants it on core 1 instead of core 0.
const PLANT_ON_CORE1: bool = false;
const PLANT_AFTER_MS: u64 = 5_000;
/// How often each party beats: far inside its limit, see [`watchdog`].
const BEAT_MS: u64 = 250;

/// The test picture's frame, where the app's frame will be later. The low
/// resolution uses its first quarter.
static FRAME: ConstStaticCell<panel::High> =
    ConstStaticCell::new([[0; panel::WIDTH]; panel::HEIGHT]);
/// What littlefs keeps between two calls on the private volume.
static PRIVATE_MEMORY: ConstStaticCell<Memory> = ConstStaticCell::new(Memory::new());
/// The sector and the name list of the public volume.
static PUBLIC_MEMORY: ConstStaticCell<public::Memory> = ConstStaticCell::new(public::Memory::new());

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
    // Before anything goes deep, see `stack::depths`.
    stack::paint_core0();
    // Core 1 does the same before its first task, see `core1::start`.
    fault::init();
    watchdog::arm();
    // Before anything that can fail, so that such a failure counts.
    let start = watchdog::count_start();
    // Before anything slow: the window of a second tap of RESET opens here.
    let reset = reset::take_kind();
    let p = clock::init();
    // Before any DMA and before core 1 runs.
    let flash = flash::init(p.FLASH, &p.CORE1);
    // From here the feeder runs. PSRAM, USB, core 1 and the panel together take
    // well under the first limit of a party.
    watchdog::watch();
    // The display starts after both volumes are mounted, and a first format is
    // slow. Until then the party of the shell covers core 0.
    watchdog::pause(Party::Screen);
    // Before core 1 starts, see `psram::init`.
    let memory = psram::init(p.QMI_CS1, p.PIN_8, &p.CORE1);
    let crash = fault::take(&p.CORE1);

    log::start(spawner, p.USB);
    log!("reset: {:?}", reset);
    if start.failed > 0 {
        log!("starts that failed before this one: {}", start.failed);
    }
    if !flash.cs1_hidden() {
        // The only other sign is `Error::Context` at the first change.
        log!("flash: the ROM cannot be kept off the PSRAM, no change is possible");
    }
    if start.safe {
        // No app starts, so that one which breaks the start cannot hold the
        // badge in a loop. RS40 leaves out Wi-Fi too.
        log!("safe start");
    }
    if let Some(crash) = crash {
        report(&crash);
    }
    let (saved, memory) = match memory {
        Ok(memory) => {
            log!("psram: {} bytes", memory.len());
            saved_rows(memory)
        }
        // The system goes on without it. A later task shows it on the screen.
        Err(psram::NotFound) => {
            log!("psram: not found");
            (None, None)
        }
    };

    // The processes get the PSRAM that is left, which the exercise then does
    // not have.
    let (processes, memory) = match memory {
        Some(memory) if !PSRAM_EXERCISE => (system::memory(memory), None),
        memory => (None, memory),
    };
    let background = processes;
    core1::start(p.CORE1, move |spawner| {
        system::thread_ran();
        #[cfg(feature = "timers")]
        if let Ok(task) = short_timers() {
            spawner.spawn(task);
        }
        if let (Ok(alive), Ok(task), Ok(job)) = (core1_alive(), core1_task(memory), system::job()) {
            spawner.spawn(alive);
            spawner.spawn(task);
            spawner.spawn(job);
        }
        if let Some((ipc, memory)) = background
            && let Ok(task) = system::back(ipc, memory)
        {
            executors::core1().spawn(task);
        } else {
            watchdog::pause(Party::Background);
        }
    });

    let mut panel = Panel::new(panel::Parts {
        pio: p.PIO1,
        dma: p.DMA_CH0,
        power: p.PIN_41,
        backlight_slice: p.PWM_SLICE5,
        backlight: p.PIN_26,
        te: p.PIN_21,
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
    let frame = FRAME.take();
    if crash.is_none() {
        draw(&mut panel, frame).await;
    }

    let (_, port) = i2c::start(
        i2c::Parts {
            i2c: p.I2C0,
            sda: p.PIN_4,
            scl: p.PIN_5,
        },
        panel.rail(),
    );
    log_time(port).await;
    log_power(&mut Power::new(power::Parts {
        adc: p.ADC,
        usb: p.PIN_12,
        battery: p.PIN_40,
        reference: p.PIN_42,
        light: p.PIN_43,
    }));

    // Mounts it, and formats it if the partition is blank. Later tasks use the
    // volume: preferences (RS81) and apps (RS82).
    let private = Private::open(PRIVATE_MEMORY.take(), flash.blocking(Some(Party::Shell)));
    log!("private volume: {}", private.state());
    // Writes nothing: only a caller formats or makes folders.
    let mut public = Public::new(PUBLIC_MEMORY.take(), flash.blocking(Some(Party::Shell)));
    log!("public volume: {}", public.mount());

    let buttons = Buttons::new(p.PIN_6, p.PIN_11, p.PIN_10, p.PIN_9, p.PIN_7, p.PIN_22);

    // Said before the display runs, so that it is what it sends first. The
    // channel is empty and has room for both.
    let ui = display::compositor(saved);
    let apps = !start.safe && !system::TEST_APPS.is_empty();
    // The app in front is the likely cause of a fault, so after a restart by one,
    // the watchdog's too, it does not start by itself.
    let front = crash.is_none();
    // With programs to run, the supervisor has the frame from the start.
    let mut held = None;
    let said = match crash {
        Some(crash) => {
            held = Some(Frame::High(frame));
            COMMANDS
                .try_send(Command::Show(SystemPage::Fault(crash), 0))
                .is_ok()
        }
        None if apps => {
            held = Some(Frame::High(frame));
            true
        }
        None => {
            // The test picture is the frame of a process that never draws again.
            paint(frame);
            let id = Generations::new().issue(Slot::Foreground);
            COMMANDS.try_send(Command::Start(id)).is_ok()
                && COMMANDS
                    .try_send(Command::Lend(id, Frame::High(frame)))
                    .is_ok()
        }
    };
    if !said {
        log!("display: the first commands did not fit");
    }
    if let Ok(task) = system::supervisor(processes.map(|(ipc, _)| ipc), held) {
        spawner.spawn(task);
    }
    if let Ok(task) = drive::drive(public, apps, front) {
        spawner.spawn(task);
    }
    if let Some((ipc, memory)) = processes
        && let Ok(task) = system::front(ipc, memory)
    {
        spawner.spawn(task);
    }
    if let Ok(task) = shell_alive() {
        spawner.spawn(task);
    }
    if !PLANT_ON_CORE1
        && let Some(failure) = PLANT
        && let Ok(task) = planted(failure)
    {
        spawner.spawn(task);
    }
    if let Ok(task) = screen(panel, buttons, ui) {
        executors::core0().spawn(task);
    }
}

/// The display, above everything on core 0's thread executor.
#[embassy_executor::task]
async fn screen(panel: Panel, buttons: Buttons, ui: &'static mut SystemUi<'static>) {
    display::run(panel, buttons, ui).await
}

/// Core 0's sign of life: it runs as long as the thread executor there does.
/// Every second it also logs how deep the stacks have been, when that has
/// changed.
#[embassy_executor::task]
async fn shell_alive() {
    let mut said = None;
    let mut beats: u32 = 0;
    loop {
        watchdog::beat(Party::Shell);
        beats = beats.wrapping_add(1);
        if beats.is_multiple_of((1000 / BEAT_MS) as u32)
            && let Some(depths) = stack::depths()
            && said != Some(depths)
        {
            said = Some(depths);
            let [core0, core1] = depths;
            // `rust/boot-check` reads this line.
            log!(
                "stack: core 0 {} of {}, core 1 {} of {}",
                core0.deepest,
                core0.size,
                core1.deepest,
                core1.size
            );
        }
        Timer::after_millis(BEAT_MS).await;
    }
}

/// Parts the rows that the compositor saves from the start of the PSRAM.
fn saved_rows(
    memory: &'static mut [u8],
) -> (Option<&'static mut Strip>, Option<&'static mut [u8]>) {
    if memory.len() < size_of::<Strip>() {
        return (None, Some(memory));
    }
    let (rows, rest) = memory.split_at_mut(size_of::<Strip>());
    let rows = bytemuck::try_cast_slice_mut::<u8, u16>(rows)
        .ok()
        .and_then(|pixels| {
            let (rows, _) = pixels.as_chunks_mut::<{ panel::WIDTH }>();
            rows.first_chunk_mut::<STRIP>()
        });
    (rows, Some(rest))
}

#[embassy_executor::task]
async fn planted(failure: Plant) {
    Timer::after_millis(PLANT_AFTER_MS).await;
    plant(failure);
}

/// Logs what the clock chip says.
async fn log_time(port: ClockPort) {
    let start = match Clock::new(port).start().await {
        Ok(start) => start,
        Err(error) => {
            log!("clock: {:?}", error);
            return;
        }
    };
    if start.reset {
        log!("clock: the chip was stopped or in 12-hour mode and was reset");
    }
    let now = Time(Instant::now().as_millis());
    let mut system = SystemClock::new();
    if let Some(time) = start.time {
        system.learn(now, time);
    }
    match system.utc(now) {
        Some(utc) => log!("clock: {} UTC", utc.0),
        None => log!("clock: not set"),
    }
}

/// Logs the battery and USB power once.
fn log_power(power: &mut Power) {
    let reading = power.read();
    match reading.battery() {
        Battery::Percent(percent) => log!("power: battery, about {}%", percent),
        Battery::OnUsb => log!("power: USB"),
        Battery::Unknown => log!("power: battery level unknown"),
    }
    if let Some(millivolts) = reading.millivolts {
        log!("power: {} mV at the battery", millivolts);
    }
}

/// Sends the test picture in the high resolution, then in the low one.
async fn draw(panel: &mut Panel, frame: &mut panel::High) {
    paint(frame);
    panel.send(&Picture::high(frame)).await;
    log_panel(panel);
    // The same picture, in the start of the same memory.
    let (rows, _) = frame
        .as_flattened_mut()
        .as_chunks_mut::<{ panel::LOW_WIDTH }>();
    if let Some(low) = rows.first_chunk_mut::<{ panel::LOW_HEIGHT }>() {
        paint(low);
        panel.send(&Picture::low(low)).await;
        log_panel(panel);
    }
}

/// One plain colour above, eight colour bars below.
fn paint<const W: usize>(rows: &mut [[u16; W]]) {
    const PLAIN: u16 = 0x001f;
    const BARS: [u16; 8] = [
        0xffff, 0xffe0, 0x07ff, 0x07e0, 0xf81f, 0xf800, 0x001f, 0x0000,
    ];
    let half = rows.len() / 2;
    for (y, row) in rows.iter_mut().enumerate() {
        if y < half {
            row.fill(PLAIN);
        } else {
            for (bar, colour) in row.chunks_mut(W / BARS.len()).zip(BARS) {
                bar.fill(colour);
            }
        }
    }
}

fn log_panel(panel: &Panel) {
    let stats = panel.stats();
    log!(
        "panel: {} us, tearing signal {} seen {} missed",
        stats.last_us,
        stats.te_waits,
        stats.te_timeouts,
    );
}

/// A core that sets a timer also wakes what else is due in the one queue. This
/// makes core 1 do so all the time for the tasks of core 0, such as the display.
#[cfg(feature = "timers")]
#[embassy_executor::task]
async fn short_timers() {
    let mut count: u64 = 0;
    loop {
        count = count.wrapping_add(1);
        Timer::after_micros(20 + count % 97).await;
    }
}

/// Core 1's sign of life: it runs as long as the thread executor there does.
#[embassy_executor::task]
async fn core1_alive() {
    loop {
        watchdog::beat(Party::Core1);
        system::thread_ran();
        stack::note_core1();
        Timer::after_millis(BEAT_MS).await;
    }
}

#[embassy_executor::task]
async fn core1_task(memory: Option<&'static mut [u8]>) {
    log!("core 1: started");
    if PLANT_ON_CORE1 && let Some(failure) = PLANT {
        Timer::after_millis(PLANT_AFTER_MS).await;
        plant(failure);
    }
    if PSRAM_EXERCISE && let Some(memory) = memory {
        log!("psram: {} wrong words", pattern(memory));
    }
}

/// Writes a different word to every place, then counts those that read back
/// wrong.
///
/// Both go through the uncached alias, so that every word comes back from the
/// chip and none from the XIP cache.
///
/// The later hardware gate also asks that such a pattern survives 1,000 flash
/// writes. The write part is left out: docs/storage.md lists no flash that is
/// free for it. The reserved tail is never written, and the volumes hold data.
fn pattern(memory: &mut [u8]) -> usize {
    /// From a cached XIP address to its uncached alias (RP2350 data sheet).
    const UNCACHED: usize = 0x0400_0000;
    /// Words between two beats: a quarter of a megabyte.
    const BEAT_WORDS: usize = 64 * 1024;
    let word = |i: usize| (i as u32).wrapping_mul(0x9e37_79b9);
    let words = memory.len() / 4;
    let base = (memory.as_mut_ptr() as usize + UNCACHED) as *mut u32;
    let beat = |i: usize| {
        if i.is_multiple_of(BEAT_WORDS) {
            watchdog::beat(Party::Core1);
        }
    };
    for i in 0..words {
        beat(i);
        // SAFETY: a word inside the PSRAM, which starts at a multiple of 4 and
        // which only this function holds, through its other address.
        unsafe { base.wrapping_add(i).write_volatile(word(i)) };
    }
    cortex_m::asm::dsb();
    (0..words)
        .filter(|&i| {
            beat(i);
            // SAFETY: as above.
            unsafe { base.wrapping_add(i).read_volatile() != word(i) }
        })
        .count()
}

/// Three lines, because a line of the log holds 126 bytes.
fn report(crash: &fault::Record) {
    log!(
        "crash {}: {:?} core {} after {} ms, pc {:08x} lr {:08x}",
        crash.sequence,
        crash.reason,
        crash.core,
        crash.uptime_ms,
        crash.pc,
        crash.lr,
    );
    log!(
        "  exc {} cfsr {:08x} hfsr {:08x} at {:08x}",
        crash.exception,
        crash.cfsr,
        crash.hfsr,
        crash.address,
    );
    if !crash.text.as_str().is_empty() {
        log!("  line {} {}", crash.line, crash.text.as_str());
    }
}

#[derive(Clone, Copy)]
#[allow(dead_code, reason = "PLANT names one of them for a badge run")]
enum Plant {
    /// Recursion without an end.
    Overflow,
    Panic,
    /// A write to code in flash.
    WriteFlash,
    /// A write to code in SRAM.
    WriteRam,
    /// A call into data in SRAM.
    RunData,
    /// A loop that never gives way: the record names the silent party.
    Stall,
    /// The same with interrupts off. On core 0 only the watchdog timer is left,
    /// and the record says so.
    StallMasked,
}

/// Fails on purpose.
fn plant(failure: Plant) {
    log!("planting a failure");
    match failure {
        Plant::Overflow => {
            black_box(recurse(0));
        }
        #[allow(clippy::panic, reason = "the failure that is planted")]
        Plant::Panic => panic!("planted"),
        Plant::WriteFlash => {
            let code = report as *const () as usize & !1;
            // SAFETY: not sound, on purpose. The MPU stops the write.
            unsafe { (code as *mut u16).write_volatile(0) };
        }
        Plant::WriteRam => {
            unsafe extern "C" {
                static mut __sramfunc: u16;
            }
            // SAFETY: as above.
            unsafe { (&raw mut __sramfunc).write_volatile(0) };
        }
        Plant::RunData => {
            // `bx lr`, which would return at once if data could run.
            // Mutable, so that it lies in SRAM: a constant would be in flash,
            // where code runs.
            static mut CODE: [u16; 2] = [0x4770, 0x4770];
            let address = black_box((&raw const CODE).cast::<u16>()) as usize | 1;
            // SAFETY: as above.
            let code = unsafe { core::mem::transmute::<usize, extern "C" fn()>(address) };
            code();
        }
        Plant::Stall => loop {
            core::hint::spin_loop();
        },
        Plant::StallMasked => {
            cortex_m::interrupt::disable();
            loop {
                core::hint::spin_loop();
            }
        }
    }
}

#[inline(never)]
#[allow(unconditional_recursion, reason = "the failure that is planted")]
fn recurse(depth: u32) -> u32 {
    let frame = black_box([depth; 32]);
    let below = recurse(depth.wrapping_add(1));
    // The frame must live across the call, or the compiler makes a loop of it.
    black_box(&frame);
    below.wrapping_add(frame.iter().sum())
}

#[panic_handler]
fn panic(info: &PanicInfo<'_>) -> ! {
    fault::panic(info)
}

/// What [`PLANT`] is: a panic in the second image of `rust/boot-check`. Down
/// here so that no line number of the normal image moves.
const OF_THE_BUILD: Option<Plant> = if cfg!(feature = "plant") {
    Some(Plant::Panic)
} else {
    None
};
