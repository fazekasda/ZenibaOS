//! Faults and panics: stack limits, one crash record, then a chip reset.
//!
//! Every exception that nothing else handles comes to [`entry`], and a panic to
//! [`panic`]. Both move to a fault stack of their core before they call any
//! function, so that a full or broken stack does not matter. Nothing on the way
//! to the reset allocates, locks, logs or panics on purpose.
//!
//! The record lies in `.uninit` SRAM. The chip reset of [`reset::chip`] does
//! not clear SRAM, start-up code does not touch this section, and the boot ROM
//! keeps its own data elsewhere when it boots from flash. After power on the
//! memory holds anything, which the checksum refuses. That the record survives
//! is taken from the hardware documents and has not been tried on a badge.
//!
//! While core 0 writes the flash, the vector table and the handlers cannot be
//! read. The flash service then points core 0 at [`flash_vectors`], a table in
//! SRAM whose every entry marks a watchdog scratch register and stands still.
//! The watchdog resets the chip some seconds later, when the flash chip has
//! long finished its erase or program, and [`take`] makes a record of the mark.
//! It has no registers of the fault.

use core::cell::UnsafeCell;
use core::fmt::Write;
use core::mem::MaybeUninit;
use core::panic::PanicInfo;
use core::sync::atomic::{AtomicBool, AtomicU8, Ordering};

use cortex_m::peripheral::SCB;
use embassy_rp::peripherals::CORE1;
use embassy_rp::{Peri, pac};
use static_cell::ConstStaticCell;
use zeniba_core::health::record::{self, RECORD_BYTES};
pub use zeniba_core::health::record::{Reason, Record};

use crate::{mpu, reset, watchdog};

/// Each core has one of the 4 KB scratch banks as its fault stack.
const FAULT_STACK_BYTES: u32 = 4 * 1024;

// `CCR` bit: a stack limit violation is ignored in HardFault and NMI, where it
// would lock the core up (M33_CCR_STKOFHFNMIGN).
const CCR_STKOFHFNMIGN: u32 = 1 << 10;
// `SHCSR` bits: MemManage, BusFault, UsageFault and SecureFault get their own
// exception instead of becoming a HardFault.
const SHCSR_FAULTS_ENABLED: u32 = 0b1111 << 16;

/// Sets up fault handling and memory protection for the calling core. Each core
/// calls it as the first thing of its own code: `main` on core 0, the closure of
/// [`crate::core1::start`] on core 1. Start-up code, and on core 1 Embassy's
/// set-up, run before it.
///
/// The stack limit is not set here: cortex-m-rt sets `MSPLIM` for core 0 before
/// `main` (feature `set-msplim`) and Embassy for core 1 before its first code.
pub fn init() {
    let scb = SCB::PTR;
    // SAFETY: both registers belong to this core, and the bits only change how
    // faults are reported.
    unsafe {
        (*scb).ccr.modify(|v| v | CCR_STKOFHFNMIGN);
        (*scb).shcsr.modify(|v| v | SHCSR_FAULTS_ENABLED);
    }
    mpu::enable();
}

/// The stored record and the pair of [`record::next_sequence`].
#[repr(C)]
struct Store {
    record: [u8; RECORD_BYTES],
    sequence: [u32; 2],
}

struct Kept(UnsafeCell<MaybeUninit<Store>>);

// SAFETY: written only by the core that holds `OWNER`, and read and cleared by
// `take` while core 1 has not been started.
unsafe impl Sync for Kept {}

#[unsafe(link_section = ".uninit.zeniba_record")]
static KEPT: Kept = Kept(UnsafeCell::new(MaybeUninit::uninit()));

/// `WATCHDOG.SCRATCH0` after a fault during a flash operation. The watchdog
/// reset keeps it, power on does not.
const FLASH_FAULT: u32 = 0x5a45_4646;

/// The 16 system exceptions. No interrupt can be taken during a flash
/// operation, and a fault then becomes a HardFault.
#[repr(C, align(128))]
struct FlashVectors([u32; 16]);

static FLASH_VECTORS: ConstStaticCell<FlashVectors> = ConstStaticCell::new(FlashVectors([0; 16]));

/// Fills the table and returns its address for `VTOR`. Once.
pub(crate) fn flash_vectors() -> u32 {
    let table = FLASH_VECTORS.take();
    let halt: extern "C" fn() -> ! = flash_halt;
    // Entry 0 is the start value of the stack pointer, read at reset only.
    table.0.fill(halt as usize as u32);
    table.0.as_ptr() as u32
}

#[unsafe(link_section = ".data.ram_func")]
#[inline(never)]
extern "C" fn flash_halt() -> ! {
    pac::WATCHDOG.scratch0().write_value(FLASH_FAULT);
    loop {
        // SAFETY: waits for an event and touches no memory.
        unsafe { core::arch::asm!("wfe") };
    }
}

/// The record of the failure before this start, if there was one. It is cleared.
///
/// A watchdog that ran out leaves no record of its own, so one is made here.
/// [`watchdog::arm`] must have run.
///
/// `_core1` shows that core 1 has not been started.
pub fn take(_core1: &Peri<'static, CORE1>) -> Option<Record> {
    let scratch = pac::WATCHDOG.scratch0();
    let flash_fault = scratch.read() == FLASH_FAULT;
    scratch.write_value(0);
    let store = KEPT.0.get().cast::<Store>();
    // SAFETY: the memory is this static, any bit pattern is a valid byte, and
    // nothing writes it now but a fault on this core, which ends in a reset.
    let bytes = unsafe { (&raw const (*store).record).read_volatile() };
    if let Some(found) = Record::decode(&bytes) {
        // SAFETY: as above.
        unsafe { (&raw mut (*store).record).write_volatile([0; RECORD_BYTES]) };
        return Some(found);
    }
    watchdog::timed_out().then(|| {
        let (reason, text) = if flash_fault {
            (Reason::HardFault, "fault during a flash operation")
        } else {
            (Reason::Watchdog, "the watchdog ran out")
        };
        let mut record = Record::new(reason, 0);
        // SAFETY: as above.
        record.sequence = unsafe { count(store) };
        record.text.push(text);
        record
    })
}

/// The sequence number of a new record.
///
/// # Safety
///
/// `store` is `KEPT`, and nothing else writes it.
unsafe fn count(store: *mut Store) -> u32 {
    // SAFETY: the caller's, and any bit pattern is a valid number.
    unsafe {
        let stored = (&raw const (*store).sequence).read_volatile();
        let (sequence, stored) = record::next_sequence(stored);
        (&raw mut (*store).sequence).write_volatile(stored);
        sequence
    }
}

/// Records that the named parties did not beat in time, and resets the chip.
pub(crate) fn stalled(names: impl Iterator<Item = &'static str>) -> ! {
    cortex_m::interrupt::disable();
    let mut record = Record::new(Reason::Stall, core_number());
    record.uptime_ms = uptime_ms();
    // The core of this record is the one that writes it. A silent party may be
    // on the other one.
    record.text.push("by the recording core, silent:");
    for name in names {
        record.text.push(" ");
        record.text.push(name);
    }
    end(record)
}

/// Records that a queue of messages to a task is full, and resets the chip.
pub fn stuck(text: &str) -> ! {
    cortex_m::interrupt::disable();
    let mut record = Record::new(Reason::Stuck, core_number());
    record.uptime_ms = uptime_ms();
    record.text.push(text);
    end(record)
}

/// Which core writes the record: 0 for none, else the core number plus one.
static OWNER: AtomicU8 = AtomicU8::new(0);

/// Stores `record` and resets the chip. If both cores fail at once, the first
/// one writes and the other one waits for its reset.
fn end(mut record: Record) -> ! {
    let me = record.core.wrapping_add(1);
    if let Err(owner) = OWNER.compare_exchange(0, me, Ordering::AcqRel, Ordering::Acquire) {
        // A fault while this core was already writing must not wait for itself.
        if owner != me {
            // Far longer than a write. The bound covers a writer that is stuck.
            for _ in 0..25_000_000u32 {
                cortex_m::asm::nop();
            }
        }
        reset::chip();
    }
    let store = KEPT.0.get().cast::<Store>();
    // SAFETY: this core holds `OWNER`, and the other one does not write then.
    unsafe {
        record.sequence = count(store);
        (&raw mut (*store).record).write_volatile(record.encode());
    }
    cortex_m::asm::dsb();
    reset::chip()
}

fn core_number() -> u8 {
    // 0 or 1.
    pac::SIO.cpuid().read() as u8
}

/// Milliseconds since start, 0 while the timer is not running yet. Reads the
/// registers itself: the path must not depend on the time driver's state.
fn uptime_ms() -> u64 {
    if !pac::RESETS.reset_done().read().timer0() {
        return 0;
    }
    let mut high = pac::TIMER0.timerawh().read();
    let mut low = pac::TIMER0.timerawl().read();
    // The low word may have carried between the two reads. Once is enough.
    if pac::TIMER0.timerawh().read() != high {
        high = pac::TIMER0.timerawh().read();
        low = pac::TIMER0.timerawl().read();
    }
    (u64::from(high) << 32 | u64::from(low)) / 1000
}

// Every exception without a handler of its own: HardFault, NMI, the
// configurable faults and interrupts that nothing enabled on purpose.
// `cortex-m-rt` and the device vector table refer to these two names.
//
// The entry uses no stack. It turns interrupts, the stack limit, the MPU
// (`MPU_CTRL`, 0xe000ed94) and lazy stacking of FPU registers (`FPCCR.LSPACT`,
// 0xe000ef34) off, moves to the core's fault stack (`SIO.CPUID` at 0xd0000000
// tells which) and calls `fault_exception` with the old frame, the old limit.
core::arch::global_asm!(
    ".syntax unified",
    ".section .text.zeniba_fault_entry, \"ax\", %progbits",
    ".global HardFault",
    ".global DefaultHandler",
    ".type HardFault, %function",
    ".type DefaultHandler, %function",
    ".thumb_func",
    "HardFault:",
    ".thumb_func",
    "DefaultHandler:",
    "cpsid i",
    // r0: the frame, on the stack that EXC_RETURN bit 2 names.
    "tst lr, #4",
    "ite eq",
    "mrseq r0, msp",
    "mrsne r0, psp",
    // r1: the stack limit at the time of the fault.
    "mrs r1, msplim",
    "movs r2, #0",
    "msr msplim, r2",
    "ldr r3, =0xe000ed94",
    "str r2, [r3]",
    "ldr r3, =0xe000ef34",
    "ldr r2, [r3]",
    "bic r2, r2, #1",
    "str r2, [r3]",
    "dsb",
    "isb",
    "ldr r2, =0xd0000000",
    "ldr r2, [r2]",
    "ldr r3, =__fault_stack0_top",
    "cbz r2, 1f",
    "ldr r3, =__fault_stack1_top",
    "1:",
    "msr msp, r3",
    "sub r3, r3, #{size}",
    "msr msplim, r3",
    "b {handler}",
    ".ltorg",
    size = const FAULT_STACK_BYTES,
    handler = sym fault_exception,
);

/// Called by the entry above, on the fault stack.
extern "C" fn fault_exception(frame: *const u32, limit: u32) -> ! {
    let exception: u32;
    // SAFETY: reading IPSR has no effect.
    unsafe { core::arch::asm!("mrs {}, ipsr", out(reg) exception) };
    let scb = SCB::PTR;
    // SAFETY: reading this core's fault status registers has no effect.
    let (cfsr, hfsr, mmfar, bfar) = unsafe {
        (
            (*scb).cfsr.read(),
            (*scb).hfsr.read(),
            (*scb).mmfar.read(),
            (*scb).bfar.read(),
        )
    };
    let mut record = Record::new(Reason::of_fault(exception, cfsr), core_number());
    record.exception = exception as u8;
    record.cfsr = cfsr;
    record.hfsr = hfsr;
    record.address = record::fault_address(cfsr, mmfar, bfar);
    record.uptime_ms = uptime_ms();
    let at = frame as u32;
    // Eight words of SRAM, or there is nothing to read.
    if record::frame_stacked(cfsr, at, limit)
        && at.is_multiple_of(4)
        && (0x2000_0000..=0x2008_2000 - 32).contains(&at)
    {
        // SAFETY: inside SRAM and aligned, checked above, and the MPU is off.
        // Words 5 and 6 of the frame are LR and the return address.
        unsafe {
            record.lr = frame.add(5).read_volatile();
            record.pc = frame.add(6).read_volatile();
        }
    }
    end(record)
}

/// The panic handler of the image. Moves to the fault stack first, so that a
/// panic near the end of a stack keeps its message.
pub fn panic(info: &PanicInfo<'_>) -> ! {
    cortex_m::interrupt::disable();
    let core = core_number();
    // A second panic of this core comes from formatting the first one's message.
    // It is on the fault stack already, and moving to the top of it again would
    // overwrite its own `info`. It records the place without the message.
    if PANICKING
        .get(usize::from(core))
        .is_some_and(|panicking| panicking.swap(true, Ordering::Relaxed))
    {
        panicked_again(info);
    }
    let top: u32;
    // SAFETY: loads the address of a symbol of `memory.x` for this core.
    unsafe {
        core::arch::asm!(
            "ldr {top}, =__fault_stack0_top",
            "cbz r0, 1f",
            "ldr {top}, =__fault_stack1_top",
            "1:",
            // `cbz` takes a low register only.
            in("r0") u32::from(core),
            top = out(reg) top,
        );
    }
    // SAFETY: nothing returns to the old stack, which stays untouched, so
    // `info` remains readable. The new stack is this core's own scratch bank.
    // Interrupts are off, and the limit is off while the two registers change.
    unsafe {
        core::arch::asm!(
            "movs r1, #0",
            "msr msplim, r1",
            "msr msp, r2",
            "msr msplim, r3",
            "b {handler}",
            handler = sym panic_record,
            // Named registers, so that none is r1, which the first line uses.
            in("r0") core::ptr::from_ref(info),
            in("r2") top,
            in("r3") top - FAULT_STACK_BYTES,
            options(noreturn),
        )
    }
}

/// The second panic of a core. Its record lies in this frame and not in the
/// one of [`panic`], which runs on the stack that may be nearly full.
#[inline(never)]
fn panicked_again(info: &PanicInfo<'_>) -> ! {
    end(located(info))
}

/// Set by the first panic of each core.
static PANICKING: [AtomicBool; 2] = [AtomicBool::new(false), AtomicBool::new(false)];

/// A record of a panic with its place in the source and no message.
fn located(info: &PanicInfo<'_>) -> Record {
    let mut record = Record::new(Reason::Panic, core_number());
    record.uptime_ms = uptime_ms();
    if let Some(location) = info.location() {
        record.line = location.line();
        record.text.push_path(location.file());
        record.text.push(": ");
    }
    record
}

/// Called by [`panic`], on the fault stack.
extern "C" fn panic_record(info: *const PanicInfo<'_>) -> ! {
    // SAFETY: the reference that `panic` got, whose memory nothing has touched.
    let info = unsafe { &*info };
    let mut record = located(info);
    // A `Display` that panics comes back through `panic`, which then records the
    // place alone. `Text` itself never fails.
    let _ = write!(record.text, "{}", info.message());
    end(record)
}
