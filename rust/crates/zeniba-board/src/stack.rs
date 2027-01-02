//! How deep the two stacks have been. Each is filled with a mark before it is
//! used, and the first word from its bottom that has changed is the deepest.
//! A core reads its own stack alone, as the other writes to its stack at any
//! time.

use core::sync::atomic::{AtomicUsize, Ordering};

use embassy_rp::pac;

const MARK: u32 = 0x5a7a_c4ed;
/// Left alone below the stack pointer, for the painter's own frame.
const ROOM: usize = 64;

/// The bottom and the size in bytes of core 1's stack.
static CORE1_BOTTOM: AtomicUsize = AtomicUsize::new(0);
static CORE1_BYTES: AtomicUsize = AtomicUsize::new(0);
/// What core 1 last found.
static CORE1_DEEPEST: AtomicUsize = AtomicUsize::new(0);

unsafe extern "C" {
    static _stack_end: u32;
    static _stack_start: u32;
}

fn core0() -> (usize, usize) {
    // The addresses of the symbols of `memory.x`, never read through.
    let bottom = (&raw const _stack_end) as usize;
    let top = (&raw const _stack_start) as usize;
    (bottom, top - bottom)
}

/// Marks what core 0 has not used of its stack. Call once, on core 0, first
/// thing in `main`.
pub fn paint_core0() {
    let (bottom, _) = core0();
    let end = cortex_m::register::msp::read() as usize - ROOM;
    for at in (bottom..end).step_by(4) {
        // SAFETY: a word of core 0's stack below the stack pointer, which holds
        // nothing. A handler that comes now has left it again when the write
        // happens.
        unsafe { (at as *mut u32).write_volatile(MARK) };
    }
}

/// Marks the whole stack of core 1, before that core starts.
pub(crate) fn paint_core1(stack: &mut [u8]) {
    CORE1_BOTTOM.store(stack.as_ptr() as usize, Ordering::Relaxed);
    CORE1_BYTES.store(stack.len(), Ordering::Relaxed);
    let (words, _) = stack.as_chunks_mut::<4>();
    for word in words {
        *word = MARK.to_ne_bytes();
    }
}

/// The most bytes that a stack has held, and its size.
#[derive(Clone, Copy, PartialEq, Eq)]
pub struct Depth {
    pub deepest: usize,
    pub size: usize,
}

/// The most bytes that the stack from `bottom` has held. Only for the stack of
/// the calling core.
fn deepest(bottom: usize, size: usize) -> usize {
    let untouched = (bottom..bottom + size)
        .step_by(4)
        // SAFETY: an aligned word of the calling core's stack. A handler that
        // writes it meanwhile is on this core and has left it again.
        .take_while(|&at| unsafe { (at as *const u32).read_volatile() } == MARK)
        .count();
    size - untouched * 4
}

/// Notes how deep core 1's stack has been, for [`depths`]. Call on core 1.
pub fn note_core1() {
    if pac::SIO.cpuid().read() == 1 {
        let bottom = CORE1_BOTTOM.load(Ordering::Relaxed);
        let size = CORE1_BYTES.load(Ordering::Relaxed);
        CORE1_DEEPEST.store(deepest(bottom, size), Ordering::Relaxed);
    }
}

/// What the two stacks have held at their deepest, core 1's as of its last
/// [`note_core1`]. `None` on core 1.
pub fn depths() -> Option<[Depth; 2]> {
    (pac::SIO.cpuid().read() == 0).then(|| {
        let (bottom, size) = core0();
        [
            Depth {
                deepest: deepest(bottom, size),
                size,
            },
            Depth {
                deepest: CORE1_DEEPEST.load(Ordering::Relaxed),
                size: CORE1_BYTES.load(Ordering::Relaxed),
            },
        ]
    })
}
