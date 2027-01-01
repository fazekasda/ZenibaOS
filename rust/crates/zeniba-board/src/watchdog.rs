//! The watchdog timer, its feeder and the count of failed starts.
//!
//! The watchdog runs from the first lines of `main` ([`arm`]). Once
//! [`watch`] has started, the SysTick handler of core 0 feeds it every
//! [`CHECK_MS`], but only while no [`Party`] has been silent too long. A silent
//! party ends in a record with its name and a reset.
//!
//! The feeder is an exception of its own and not a task, so that a thread
//! executor that stands still cannot hold it up. It is not Embassy's interrupt
//! executor either: that makes core 0 take the inter-core FIFO interrupt, which
//! would swallow words that core 0 waits for, see [`crate::core1`]. SysTick
//! has the lowest priority, so every interrupt goes first.
//!
//! When the feeder cannot run, because interrupts stay off or an interrupt
//! handler never returns or core 0 is locked up, the timer runs out. The next
//! start then finds that in `WATCHDOG.REASON`, see [`crate::fault::take`].
//!
//! # Times
//!
//! | What | Longest |
//! | --- | --- |
//! | One sector erase, the longest time interrupts are off (W25Q128JV; the badge's part is not confirmed) | 400 ms |
//! | From one feed to the next: that and one check | 450 ms |
//! | Watchdog period | 5,000 ms |
//! | Silence of a party before it counts as stalled | 3,000 ms |
//!
//! A debugger that halts a core pauses the watchdog ([`arm`] sets the three bits
//! of `WATCHDOG.CTRL`) and the timer (the reset value of `TIMER0.DBGPAUSE`).

use core::cell::{RefCell, UnsafeCell};
use core::mem::MaybeUninit;
use core::sync::atomic::{AtomicBool, Ordering};

use cortex_m::peripheral::scb::SystemHandler;
use cortex_m::peripheral::syst::SystClkSource;
use cortex_m_rt::exception;
use critical_section::Mutex;
use embassy_rp::pac;
use embassy_time::Instant;
use zeniba_core::Time;
use zeniba_core::health::boot::{self, PROVEN_AFTER};
pub use zeniba_core::health::boot::{SAFE_AFTER, Start};
use zeniba_core::health::heartbeat::Heartbeats;

use crate::{config, fault, reset};

const PERIOD_US: u32 = 5_000_000;
/// Time between two checks of the parties.
const CHECK_MS: u32 = 50;
/// Longest erase of one 4 KB sector, W25Q128JV data sheet.
const SECTOR_ERASE_MAX_MS: u64 = 400;

/// Who must show a sign of life.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Party {
    /// Core 0's thread executor.
    Shell,
    /// Core 1's thread executor.
    Core1,
    /// The display, on core 0's interrupt executor.
    Screen,
    /// The background processes, on core 1's interrupt executor.
    Background,
}

const PARTIES: [Party; 4] = [Party::Shell, Party::Core1, Party::Screen, Party::Background];
/// Longest silence of each party, in the order of [`Party`].
const LIMITS_MS: [u64; PARTIES.len()] = [3_000; 4];

impl Party {
    const fn name(self) -> &'static str {
        match self {
            Party::Shell => "shell",
            Party::Core1 => "core1",
            Party::Screen => "screen",
            Party::Background => "background",
        }
    }
}

// The times of the table above, checked by the compiler.
const _: () = {
    // `LOAD` has 24 bits.
    assert!(PERIOD_US <= 0x00ff_ffff);
    assert!(PERIOD_US as u64 / 1000 > 4 * (SECTOR_ERASE_MAX_MS + CHECK_MS as u64));
    // SysTick counts down from a 24-bit value.
    assert!(config::SYS_HZ / 1000 * CHECK_MS <= 0x0100_0000);
    let [shell, core1, screen, background] = LIMITS_MS;
    assert!(shell > 4 * SECTOR_ERASE_MAX_MS && core1 > 4 * SECTOR_ERASE_MAX_MS);
    assert!(screen > 4 * SECTOR_ERASE_MAX_MS && background > 4 * SECTOR_ERASE_MAX_MS);
};

static BEATS: Mutex<RefCell<Heartbeats<{ PARTIES.len() }>>> =
    Mutex::new(RefCell::new(Heartbeats::new(LIMITS_MS)));

/// Marks `SCRATCH4` while our watchdog runs, as pico-sdk's `watchdog_enable`
/// does with its own value: a restart that the boot ROM makes through the
/// watchdog writes this register too and is then not taken for a stall.
const ARMED: u32 = 0x5a45_4e57;
/// The timer ran out before this start.
static TIMED_OUT: AtomicBool = AtomicBool::new(false);

/// Starts the watchdog. The first thing `main` does after [`fault::init`], and
/// once: it reads why the chip was reset.
pub fn arm() {
    let watchdog = pac::WATCHDOG;
    let ran_out = watchdog.reason().read().timer() && watchdog.scratch4().read() == ARMED;
    TIMED_OUT.store(ran_out, Ordering::Relaxed);
    // The watchdog counts microsecond ticks of the reference clock, which the
    // boot ROM leaves on the ring oscillator: about 11 MHz, and coarse. Clock
    // set-up then moves it to the 12 MHz crystal and writes this value again.
    pac::TICKS
        .watchdog_cycles()
        .write(|w| w.set_watchdog_cycles(12));
    pac::TICKS.watchdog_ctrl().write(|w| w.set_enable(true));
    // A debugger that halts a core stops the watchdog. Set here because
    // [`reset::chip`] writes `CTRL` without these bits, and the register keeps
    // what it had over that reset.
    watchdog.ctrl().modify(|w| {
        w.set_enable(false);
        w.set_pause_jtag(true);
        w.set_pause_dbg0(true);
        w.set_pause_dbg1(true);
    });
    reset::select_stages();
    feed();
    watchdog.scratch4().write_value(ARMED);
    watchdog.ctrl().modify(|w| w.set_enable(true));
}

/// Whether the watchdog timer ran out before this start.
pub(crate) fn timed_out() -> bool {
    TIMED_OUT.load(Ordering::Relaxed)
}

fn feed() {
    pac::WATCHDOG
        .load()
        .write_value(pac::watchdog::regs::Load(PERIOD_US));
}

/// Starts the feeder on core 0. From here on every [`Party`] has its longest
/// silence to beat for the first time, which covers the rest of the start.
///
/// Call after [`crate::clock::init`], on core 0.
pub fn watch() {
    let now = now();
    critical_section::with(|cs| BEATS.borrow_ref_mut(cs).start(now));
    // SAFETY: SysTick and its priority belong to this core, and nothing else in
    // the image uses them: Embassy's time driver uses TIMER0.
    unsafe {
        let mut core = cortex_m::Peripherals::steal();
        // The lowest priority.
        core.SCB.set_priority(SystemHandler::SysTick, 0xf0);
        core.SYST.set_clock_source(SystClkSource::Core);
        core.SYST.set_reload(config::SYS_HZ / 1000 * CHECK_MS - 1);
        core.SYST.clear_current();
        core.SYST.enable_interrupt();
        core.SYST.enable_counter();
    }
}

fn now() -> Time {
    Time(Instant::now().as_millis())
}

/// A sign of life. Safe on both cores.
pub fn beat(party: Party) {
    let now = now();
    critical_section::with(|cs| BEATS.borrow_ref_mut(cs).beat(party as usize, now));
}

/// Stops watching a party before a wait that has no limit. A paused party that
/// dies is not noticed until something resumes it.
pub fn pause(party: Party) {
    critical_section::with(|cs| BEATS.borrow_ref_mut(cs).pause(party as usize));
}

/// Watches a paused party again.
pub fn resume(party: Party) {
    let now = now();
    critical_section::with(|cs| BEATS.borrow_ref_mut(cs).resume(party as usize, now));
}

#[exception]
fn SysTick() {
    let now = now();
    let silent = critical_section::with(|cs| BEATS.borrow_ref(cs).silent(now));
    if !silent.is_empty() {
        let names = PARTIES
            .into_iter()
            .filter(|&party| silent.contains(party as usize))
            .map(Party::name);
        fault::stalled(names);
    }
    feed();
    reset::close_window(now);
    if now >= PROVEN_AFTER && !PROVEN.load(Ordering::Relaxed) {
        PROVEN.store(true, Ordering::Relaxed);
        critical_section::with(|_| BOOTS.write(boot::survived()));
    }
}

static PROVEN: AtomicBool = AtomicBool::new(false);

/// The pair of [`boot`], in `.uninit` SRAM like the crash record, which a reset
/// keeps and which reads as no failures after power on.
struct Boots(UnsafeCell<MaybeUninit<[u32; 2]>>);

// SAFETY: core 0 writes it at the start, before anything else can. Later
// writers, SysTick on core 0 and `restart` on either core, hold the critical
// section.
unsafe impl Sync for Boots {}

#[unsafe(link_section = ".uninit.zeniba_boots")]
static BOOTS: Boots = Boots(UnsafeCell::new(MaybeUninit::uninit()));

impl Boots {
    fn read(&self) -> [u32; 2] {
        // SAFETY: the memory is this static, and any bit pattern is a number.
        unsafe { self.0.get().cast::<[u32; 2]>().read_volatile() }
    }

    fn write(&self, pair: [u32; 2]) {
        // SAFETY: as in `read`.
        unsafe { self.0.get().cast::<[u32; 2]>().write_volatile(pair) };
    }
}

/// Counts this start and says whether it is a safe one. Once, early in `main`,
/// so that a failure in the start counts too.
pub fn count_start() -> Start {
    let (start, pair) = boot::start(BOOTS.read());
    BOOTS.write(pair);
    start
}

/// Restarts the badge on purpose. It does not count as a failed start.
pub fn restart() -> ! {
    cortex_m::interrupt::disable();
    // The lock is never given back, so that core 0's feeder cannot write over
    // this between here and the reset.
    critical_section::with(|_| {
        BOOTS.write(boot::planned(BOOTS.read()));
        reset::chip()
    })
}
