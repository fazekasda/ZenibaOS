//! The second core, with its own stack and thread executor.
//!
//! Embassy's flash routines pause core 1 through an interrupt. Its handler is
//! in flash at the pinned revision, so core 1 would wait in flash while the
//! flash cannot be read. Core 1 therefore gets a vector table in SRAM with our
//! copy of the handler, which runs from SRAM.

use core::mem::MaybeUninit;
use core::sync::atomic::{AtomicBool, Ordering};

use cortex_m::interrupt::InterruptNumber;
use embassy_executor::Spawner;
use embassy_rp::executor::Executor;
use embassy_rp::interrupt::Interrupt;
use embassy_rp::multicore::{Stack, spawn_core1};
use embassy_rp::peripherals::CORE1;
use embassy_rp::{Peri, pac};
use static_cell::{ConstStaticCell, StaticCell};

use crate::config::CORE1_STACK_BYTES;
use crate::fault;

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

/// Starts core 1. `init` runs there and spawns its first tasks. From the return
/// on, core 1 can be paused for a flash operation.
pub fn start(core1: Peri<'static, CORE1>, init: impl FnOnce(Spawner) + Send + 'static) {
    let place = &raw mut STACK;
    // SAFETY: `core1` is consumed here, so this runs once and nothing else
    // refers to the stack. The section is not set up at start, so it is written
    // before it becomes a reference.
    let stack = unsafe { (*place).write(Stack::new()) };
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

// Origin: https://github.com/embassy-rs/embassy embassy-rp/src/multicore.rs at
// 8d6bfc1a2c7ca3bc932d3f9ac899db6d81b7508f, `SIO_IRQ_FIFO`, MIT OR Apache-2.0.
// Changed for ZenibaOS: runs from SRAM, and nothing in it may call into flash.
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
                } else if fifo.rd().read() == RESUME {
                    break;
                }
            }
            // SAFETY: as above.
            unsafe { core::arch::asm!("cpsie i") };
            echo(RESUME);
        } else if word & 0xffff_0000 == PEND_INTERRUPT {
            let number = (word & 0x1ff) as usize;
            // SAFETY: NVIC_ISPR, one bit for each interrupt. Writing sets the
            // pending bit and changes nothing else.
            unsafe {
                let register = (0xe000_e200 as *mut u32).wrapping_add(number / 32);
                register.write_volatile(1 << (number % 32));
            }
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
