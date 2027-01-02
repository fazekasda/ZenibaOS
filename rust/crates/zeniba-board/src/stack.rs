//! How deep the two stacks have been. Each is filled with a mark before it is
//! used, and the first word from its bottom that has changed is the deepest.

use core::sync::atomic::{AtomicUsize, Ordering};

const MARK: u32 = 0x5a7a_c4ed;
/// Left alone below the stack pointer, for the painter's own frame.
const ROOM: usize = 64;

/// The bottom and the size in bytes of core 1's stack.
static CORE1_BOTTOM: AtomicUsize = AtomicUsize::new(0);
static CORE1_BYTES: AtomicUsize = AtomicUsize::new(0);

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

/// What the two stacks have held at their deepest.
pub fn depths() -> [Depth; 2] {
    let core1 = (
        CORE1_BOTTOM.load(Ordering::Relaxed),
        CORE1_BYTES.load(Ordering::Relaxed),
    );
    [core0(), core1].map(|(bottom, size)| {
        let untouched = (bottom..bottom + size)
            .step_by(4)
            // SAFETY: an aligned word of a stack, which is SRAM that may be
            // read at any time. The value can be old by the time it is used.
            .take_while(|&at| unsafe { (at as *const u32).read_volatile() } == MARK)
            .count();
        Depth {
            deepest: size - untouched * 4,
            size,
        }
    })
}
