//! The module `random`, with the generator of MicroPython. `choice` is in
//! `vm/library.rs`, because it asks the sequence.
//!
//! The state is in the block of the process. The first use seeds it from the
//! host, as the import does in MicroPython.

// The generator is Yasmarang by Ilya Levin, in the public domain. The
// functions follow MicroPython.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/extmod/modrandom.c, MIT.
// Copyright (c) 2016 Paul Sokolovsky

use crate::bind::{Arg, Function, Param, Ret};
use crate::heap::{Heap, Kind};
use crate::module::{Member, Module, ordered};
use crate::names::required;
use crate::{Context, Error, Fault, Value, class, int, object, ops, system};

/// The bytes of the state: `pad`, `n`, `d`, `dat` and whether it is seeded.
const BYTES: usize = 14;

struct State {
    pad: u32,
    n: u32,
    d: u32,
    dat: u8,
}

impl State {
    fn seeded(seed: u32) -> Self {
        Self {
            pad: seed,
            n: 69,
            d: 233,
            dat: 0,
        }
    }

    fn next(&mut self) -> u32 {
        self.pad = self
            .pad
            .wrapping_add(u32::from(self.dat).wrapping_add(self.d.wrapping_mul(self.n)));
        self.pad = self.pad.rotate_left(3);
        self.n = self.pad | 2;
        self.d ^= (self.pad << 31).wrapping_add(self.pad >> 1);
        self.dat ^= (self.pad as u8) ^ ((self.d >> 8) as u8) ^ 1;
        self.pad ^ (self.d << 5) ^ (self.pad >> 18) ^ (u32::from(self.dat) << 1)
    }
}

/// The block that holds the state, not seeded.
pub(crate) fn new_state(heap: &mut Heap<'_>) -> Result<Value, Fault> {
    let block = heap.alloc_bytes_uninit(Kind::Bytes, BYTES)?;
    heap.bytes_mut(block)?.fill(0);
    Ok(block)
}

fn block(cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
    let state = cx.modules.state();
    system::get(cx.heap, state, system::RANDOM)
}

fn store(cx: &mut Context<'_, '_>, state: &State) -> Result<(), Fault> {
    let block = block(cx)?;
    let mut bytes = [1; BYTES];
    for (target, byte) in bytes.iter_mut().zip(
        state
            .pad
            .to_le_bytes()
            .into_iter()
            .chain(state.n.to_le_bytes())
            .chain(state.d.to_le_bytes())
            .chain([state.dat]),
    ) {
        *target = byte;
    }
    cx.heap.bytes_mut(block)?.copy_from_slice(&bytes);
    Ok(())
}

fn load(cx: &mut Context<'_, '_>) -> Result<State, Fault> {
    let block = block(cx)?;
    let &[a, b, c, d, e, f, g, h, i, j, k, l, dat, seeded] = cx.heap.bytes(block)? else {
        return Err(Fault::Corrupt);
    };
    if seeded == 0 {
        // Kept at once: a step that runs again must not ask for another seed.
        let state = State::seeded(cx.host.seed());
        store(cx, &state)?;
        return Ok(state);
    }
    Ok(State {
        pad: u32::from_le_bytes([a, b, c, d]),
        n: u32::from_le_bytes([e, f, g, h]),
        d: u32::from_le_bytes([i, j, k, l]),
        dat,
    })
}

/// Draws with `f` and gives what `make` makes of it. The generator moves on
/// only when the result exists: a step that runs out of heap runs again, and
/// has to draw the same.
fn draw(
    cx: &mut Context<'_, '_>,
    f: impl FnOnce(&mut State) -> u32,
    make: impl FnOnce(&mut Context<'_, '_>, u32) -> Result<Value, Fault>,
) -> Result<Value, Fault> {
    let mut state = load(cx)?;
    let drawn = f(&mut state);
    let value = make(cx, drawn)?;
    store(cx, &state)?;
    Ok(value)
}

/// [`draw`] of a number below `limit`, which is not 0.
pub(crate) fn below(
    cx: &mut Context<'_, '_>,
    limit: u32,
    make: impl FnOnce(&mut Context<'_, '_>, u32) -> Result<Value, Fault>,
) -> Result<Value, Fault> {
    // All ones up to the highest bit of the limit.
    let mask = u32::MAX >> limit.leading_zeros().min(31);
    let below = |state: &mut State| loop {
        let n = state.next() & mask;
        if n < limit {
            return n;
        }
    };
    draw(cx, below, make)
}

/// A number in [0, 1), from 23 of the bits.
fn unit(bits: u32) -> f32 {
    f32::from_bits(0x3f80_0000 | (bits & 0x007f_ffff)) - 1.0
}

fn word(cx: &mut Context<'_, '_>, value: Value) -> Result<i64, Fault> {
    <i32 as Arg>::take(cx, value).map(i64::from)
}

fn empty<T>(cx: &mut Context<'_, '_>) -> Result<T, Fault> {
    Err(cx.raise(Error::Raised(object::VALUE_ERROR)))
}

fn getrandbits(cx: &mut Context<'_, '_>, bits: Value) -> Result<Value, Fault> {
    let bits = <i32 as Arg>::take(cx, bits)?;
    let mask = match u32::try_from(bits) {
        Ok(0) => return 0_i32.into_value(cx),
        Ok(bits @ 1..=32) => u32::MAX >> (32 - bits),
        _ => return Err(cx.raise(Error::TooManyBits)),
    };
    draw(cx, State::next, |cx, drawn| (drawn & mask).into_value(cx))
}

fn seed(cx: &mut Context<'_, '_>, given: Value) -> Result<Value, Fault> {
    let seed = if given.is_null() || given == Value::NONE {
        cx.host.seed()
    } else {
        // The low bits of any `int`, as `mp_obj_get_int_truncated`.
        let number = ops::as_number(class::native_part(cx.heap, given)?);
        if int::is_int(cx.heap, number)? {
            int::low_u64(cx.heap, number)? as u32
        } else {
            <i32 as Arg>::take(cx, given)? as u32
        }
    };
    store(cx, &State::seeded(seed))?;
    Ok(Value::NONE)
}

/// `start + step * a random index`, for `count` indices.
fn chosen(cx: &mut Context<'_, '_>, start: i64, step: i64, count: i64) -> Result<Value, Fault> {
    let Ok(count @ 1..) = u32::try_from(count) else {
        return empty(cx);
    };
    below(cx, count, |cx, at| {
        (start + step * i64::from(at)).into_value(cx)
    })
}

fn randrange(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let &[first, second, third] = args else {
        return Err(Fault::Corrupt);
    };
    let start = word(cx, first)?;
    if second.is_null() {
        return chosen(cx, 0, 1, start);
    }
    let stop = word(cx, second)?;
    if third.is_null() {
        return chosen(cx, start, 1, stop - start);
    }
    let step = word(cx, third)?;
    let count = match step {
        1.. => (stop - start + step - 1) / step,
        0 => 0,
        _ => (stop - start + step + 1) / step,
    };
    chosen(cx, start, step, count)
}

fn randint(cx: &mut Context<'_, '_>, low: Value, high: Value) -> Result<Value, Fault> {
    let (low, high) = (word(cx, low)?, word(cx, high)?);
    if low > high {
        return empty(cx);
    }
    // All 2^32 numbers: every draw is one of them.
    match u32::try_from(high - low + 1) {
        Ok(count) => chosen(cx, low, 1, i64::from(count)),
        Err(_) => draw(cx, State::next, |cx, at| {
            (low + i64::from(at)).into_value(cx)
        }),
    }
}

fn random(cx: &mut Context<'_, '_>) -> Result<Value, Fault> {
    draw(cx, State::next, |cx, bits| unit(bits).into_value(cx))
}

fn uniform(cx: &mut Context<'_, '_>, a: Value, b: Value) -> Result<Value, Fault> {
    let a = <f32 as Arg>::take(cx, a)?;
    let b = <f32 as Arg>::take(cx, b)?;
    draw(cx, State::next, |cx, bits| {
        (a + (b - a) * unit(bits)).into_value(cx)
    })
}

const fn needed(name: &'static str) -> Param {
    Param {
        name,
        required: true,
    }
}

const fn optional(name: &'static str) -> Param {
    Param {
        name,
        required: false,
    }
}

static GETRANDBITS: Function = Function::new(&[needed("k")], false, false, |cx, a, _| {
    getrandbits(cx, a[0])
});
static SEED: Function = Function::new(&[optional("seed")], false, false, |cx, a, _| seed(cx, a[0]));
static RANDRANGE: Function = Function::new(
    &[needed("start"), optional("stop"), optional("step")],
    false,
    false,
    |cx, a, _| randrange(cx, &a[..3]),
);
static RANDINT: Function = Function::new(&[needed("a"), needed("b")], false, false, |cx, a, _| {
    randint(cx, a[0], a[1])
});
static RANDOM: Function = Function::new(&[], false, false, |cx, _, _| random(cx));
static UNIFORM: Function = Function::new(&[needed("a"), needed("b")], false, false, |cx, a, _| {
    uniform(cx, a[0], a[1])
});

pub(crate) static MODULE: Module = Module::new(required("random"), {
    const MEMBERS: &[(Value, Member)] = &ordered([
        (required("choice"), Member::Value(object::RANDOM_CHOICE)),
        (required("getrandbits"), Member::Function(&GETRANDBITS)),
        (required("randint"), Member::Function(&RANDINT)),
        (required("random"), Member::Function(&RANDOM)),
        (required("randrange"), Member::Function(&RANDRANGE)),
        (required("seed"), Member::Function(&SEED)),
        (required("uniform"), Member::Function(&UNIFORM)),
    ]);
    MEMBERS
});
