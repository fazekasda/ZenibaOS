//! The second core, with its own stack and thread executor.
//!
//! The flash service stops core 1 while the flash cannot be read, so core 1
//! gets a vector table in SRAM with our own handler of the inter-core FIFO
//! interrupt, which runs from SRAM. `park` and `unpark` are our pause, because
//! Embassy's `pause_core1` has no deadline. The request and the answer are two
//! words in SRAM, so a request that core 0 gave up cannot be taken for a later
//! one. The FIFO word only raises the interrupt.
//!
//! # Waking the other core
//!
//! A core that sets a timer also wakes whatever else is due in the one timer
//! queue of `embassy-time`, so either core can wake any task, also by chance.
//! Both cores therefore take their FIFO interrupt: core 0 with Embassy's
//! handler, which `spawn_core1` turns on, and core 1 with the one here.
//!
//! | Waking | How |
//! | --- | --- |
//! | A thread executor on either core | `SEV` |
//! | An interrupt executor on the same core | NVIC |
//! | An interrupt executor on the other core | A `PEND` word in the FIFO, which the handler there takes, on core 1 also while parked |
//!
//! - The FIFO of core 0 cannot fill up. Core 1 sends a word when the run queue
//!   of an executor stops being empty, and only the executor empties it. The
//!   executor runs below the FIFO interrupt, so while core 0 cannot take a
//!   word, no second one follows it.
//! - Nothing on core 0 may wait for a word in its FIFO, as the handler would
//!   take it. [`park`] waits for `PARKED`. Embassy's `pause_core1` does wait for
//!   one: it and Embassy's flash and OTP drivers must not be used after
//!   [`start`]. Its PSRAM driver calls it before that, where it does nothing.
//! - Embassy's handler clears no flag of a read of an empty or a write to a full
//!   FIFO, which would raise the interrupt without end. Nothing here sets one.
//!
//! The FIFO handlers have the highest priority, the reset value. An interrupt
//! executor must be lower, or parking waits for it.

use core::mem::MaybeUninit;
use core::sync::atomic::{AtomicBool, AtomicU32, Ordering};

use cortex_m::interrupt::InterruptNumber;
use embassy_executor::Spawner;
use embassy_rp::executor::Executor;
use embassy_rp::interrupt::Interrupt;
use embassy_rp::multicore::{Stack, spawn_core1};
use embassy_rp::peripherals::CORE1;
use embassy_rp::{Peri, pac};
use embassy_time::Instant;
use static_cell::{ConstStaticCell, StaticCell};

use crate::config::CORE1_STACK_BYTES;
use crate::{fault, stack};

/// `memory.x` puts it above its guard.
#[unsafe(link_section = ".core1_stack")]
static mut STACK: MaybeUninit<Stack<CORE1_STACK_BYTES>> = MaybeUninit::uninit();
static EXECUTOR: StaticCell<Executor> = StaticCell::new();

/// 16 exceptions and the 52 interrupts of the RP2350.
const VECTOR_COUNT: usize = 68;

/// VTOR needs the next power of two at or above the size.
#[repr(C, align(512))]
struct Vectors([u32; VECTOR_COUNT]);

static VECTORS: ConstStaticCell<Vectors> = ConstStaticCell::new(Vectors([0; VECTOR_COUNT]));
static VECTORS_IN_USE: AtomicBool = AtomicBool::new(false);

/// The request of core 0 that core 1 stays parked: its number, or 0 for none.
static REQUEST: AtomicU32 = AtomicU32::new(0);
/// The request that core 1 is parked for.
static PARKED: AtomicU32 = AtomicU32::new(0);
/// The number of the last request. Core 0 only.
static LAST: AtomicU32 = AtomicU32::new(0);

/// Starts core 1. `init` runs there and spawns its first tasks. From the return
/// on, core 1 can be parked for a flash operation. Core 0 only.
pub fn start(core1: Peri<'static, CORE1>, init: impl FnOnce(Spawner) + Send + 'static) {
    let place = &raw mut STACK;
    // SAFETY: `core1` is consumed here, so this runs once and nothing else
    // refers to the stack. The section is not set up at start, so it is written
    // before it becomes a reference.
    let stack = unsafe { (*place).write(Stack::new()) };
    stack::paint_core1(&mut stack.mem);
    spawn_core1(core1, stack, move || {
        fault::init();
        move_vectors(VECTORS.take());
        VECTORS_IN_USE.store(true, Ordering::Release);
        EXECUTOR.init(Executor::new()).run(init)
    });
    while !VECTORS_IN_USE.load(Ordering::Acquire) {
        core::hint::spin_loop();
    }
}

/// Core 1 did not park before the deadline.
pub(crate) struct Timeout;

/// Stops core 1 in SRAM with its interrupts masked. `Ok(false)` if it was never
/// started. Core 0 only, from thread code. `deadline_us` counts as
/// [`Instant::as_micros`].
pub(crate) fn park(deadline_us: u64) -> Result<bool, Timeout> {
    if !VECTORS_IN_USE.load(Ordering::Acquire) {
        return Ok(false);
    }
    let request = LAST.load(Ordering::Relaxed).wrapping_add(1).max(1);
    LAST.store(request, Ordering::Relaxed);
    REQUEST.store(request, Ordering::Release);
    let fifo = pac::SIO.fifo();
    let mut knocked = false;
    while !knocked || PARKED.load(Ordering::Acquire) != request {
        if !knocked {
            // Interrupts off, so that no handler fills the FIFO between the two.
            cortex_m::interrupt::free(|_| {
                if fifo.st().read().rdy() {
                    fifo.wr().write_value(PARK);
                    cortex_m::asm::sev();
                    knocked = true;
                }
            });
        }
        if Instant::now().as_micros() >= deadline_us {
            unpark();
            return Err(Timeout);
        }
        core::hint::spin_loop();
    }
    Ok(true)
}

/// Lets core 1 go on. Also withdraws a request that it has not seen yet.
pub(crate) fn unpark() {
    REQUEST.store(0, Ordering::Release);
    cortex_m::asm::sev();
}

/// Copies this core's vector table to SRAM, with [`fifo_interrupt`] in place of
/// Embassy's handler.
fn move_vectors(vectors: &'static mut Vectors) {
    let scb = cortex_m::peripheral::SCB::PTR;
    // SAFETY: VTOR is this core's own register and reading it has no effect.
    let old = unsafe { (*scb).vtor.read() } as *const u32;
    for (i, entry) in vectors.0.iter_mut().enumerate() {
        // SAFETY: VTOR points at the image's vector table, which has an entry
        // for every exception and interrupt of the chip.
        *entry = unsafe { old.add(i).read_volatile() };
    }
    let handler: unsafe extern "C" fn() = fifo_interrupt;
    let slot = 16 + usize::from(Interrupt::SIO_IRQ_FIFO.number());
    if let Some(entry) = vectors.0.get_mut(slot) {
        *entry = handler as usize as u32;
    }
    cortex_m::asm::dsb();
    // SAFETY: the new table is a complete copy, aligned as VTOR needs and
    // `'static`. Its one changed entry is a handler for the same interrupt.
    unsafe { (*scb).vtor.write(vectors.0.as_ptr() as u32) };
    cortex_m::asm::dsb();
    cortex_m::asm::isb();
}

// The words that Embassy sends between the cores, `multicore.rs` at the pinned
// revision.
const PAUSE: u32 = 0xdead_beef;
const RESUME: u32 = !PAUSE;
const PEND_INTERRUPT: u32 = 0xcafe_0000;
// Ours. It only raises the interrupt.
const PARK: u32 = 0x5a45_0001;

// Origin: https://github.com/embassy-rs/embassy embassy-rp/src/multicore.rs at
// 8d6bfc1a2c7ca3bc932d3f9ac899db6d81b7508f, `SIO_IRQ_FIFO`, MIT OR Apache-2.0.
// Changed for ZenibaOS: runs from SRAM, nothing in it may call into flash, and
// it parks for `park`. The `PAUSE` words stay for Embassy's own `pause_core1`,
// which its flash and unique ID routines call.
#[unsafe(link_section = ".data.ram_func")]
#[inline(never)]
unsafe extern "C" fn fifo_interrupt() {
    let fifo = pac::SIO.fifo();
    fifo.st().write(|w| {
        w.set_wof(true);
        w.set_roe(true);
    });
    while fifo.st().read().vld() {
        let word = fifo.rd().read();
        if word == PAUSE {
            // SAFETY: masking and unmasking interrupts, and the event
            // instructions, touch no memory. Interrupts were on, or this
            // handler would not run. Core 0 sends PAUSE only when it will
            // send RESUME.
            unsafe { core::arch::asm!("cpsid i") };
            echo(PAUSE);
            loop {
                if !fifo.st().read().vld() {
                    // SAFETY: as above.
                    unsafe { core::arch::asm!("wfe") };
                } else {
                    let word = fifo.rd().read();
                    if word == RESUME {
                        break;
                    }
                    pend(word);
                }
            }
            // SAFETY: as above.
            unsafe { core::arch::asm!("cpsie i") };
            echo(RESUME);
        } else {
            pend(word);
        }
    }
    if REQUEST.load(Ordering::Acquire) == 0 {
        return;
    }
    // SAFETY: as above.
    unsafe { core::arch::asm!("cpsid i") };
    loop {
        let request = REQUEST.load(Ordering::Acquire);
        if request == 0 {
            break;
        }
        PARKED.store(request, Ordering::Release);
        while REQUEST.load(Ordering::Acquire) == request {
            // The pending bit stays until interrupts are on again.
            while fifo.st().read().vld() {
                pend(fifo.rd().read());
            }
            // SAFETY: as above. `unpark` sends an event after its store.
            unsafe { core::arch::asm!("wfe") };
        }
    }
    // SAFETY: as above.
    unsafe { core::arch::asm!("cpsie i") };
}

/// Sets the pending bit that a `PEND` word names. Other words are dropped.
#[inline(always)]
fn pend(word: u32) {
    if word & 0xffff_0000 == PEND_INTERRUPT {
        let number = word & 0x1ff;
        // SAFETY: NVIC_ISPR, one bit for each interrupt. Writing sets the
        // pending bit and changes nothing else.
        unsafe {
            let register = (0xe000_e200 as *mut u32).wrapping_add((number / 32) as usize);
            register.write_volatile(1 << (number % 32));
        }
    }
}

#[inline(always)]
fn echo(word: u32) {
    let fifo = pac::SIO.fifo();
    while !fifo.st().read().rdy() {}
    fifo.wr().write_value(word);
    // SAFETY: as in `fifo_interrupt`.
    unsafe { core::arch::asm!("sev") };
}
