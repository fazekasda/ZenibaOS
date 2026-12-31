//! The modules `sys`, `gc` and `micropython`, which the VM has itself because
//! they reach its state. What needs a frame is in `vm/system.rs`.

// The names and values of the modules and what the functions do follow
// MicroPython.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modsys.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2017 Paul Sokolovsky
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modgc.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modmicropython.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use crate::bind::Arg;
use crate::heap::{Heap, Kind};
use crate::module::{HostText, Member, Module, ordered};
use crate::names::{self, required};
use crate::object::{self, Builtin};
use crate::{Context, Fault, Value, dict, int, list};

// What the block of a process holds, which the collector keeps.
pub(crate) const ARGV: usize = 0;
pub(crate) const PATH: usize = 1;
/// `sys.modules`: what a program has put there for `import`.
pub(crate) const MODULES: usize = 2;
/// `False` after `gc.disable()`.
pub(crate) const GC_ENABLED: usize = 3;
/// What `gc.threshold` was given, -1 for none.
pub(crate) const GC_THRESHOLD: usize = 4;
/// The state of the generator of `random`.
pub(crate) const RANDOM: usize = 5;
const PARTS: usize = 6;

/// `gc.threshold` counts in blocks of this many bytes, as MicroPython does.
const BLOCK_BYTES: i32 = 16;

pub(crate) static SYS: Module = Module::new(required("sys"), {
    const MEMBERS: &[(Value, Member)] = &ordered([
        (required("argv"), Member::State(ARGV)),
        (required("byteorder"), Member::Str("little")),
        (required("exit"), Member::Value(object::SYS_EXIT)),
        (required("implementation"), Member::Module(&IMPLEMENTATION)),
        (required("maxsize"), Member::Int(i32::MAX as i64)),
        (required("modules"), Member::State(MODULES)),
        (required("path"), Member::State(PATH)),
        (required("platform"), Member::Host(HostText::Platform)),
        (
            required("print_exception"),
            Member::Value(object::SYS_PRINT_EXCEPTION),
        ),
        (required("version"), Member::Str("3.4.0; ZenibaOS")),
        (required("version_info"), Member::Tuple(&VERSION_INFO)),
    ]);
    MEMBERS
});

/// An attribute tuple in MicroPython. Here it is a module, which has the names
/// but no items.
pub(crate) static IMPLEMENTATION: Module = Module::new(required("sys.implementation"), {
    const MEMBERS: &[(Value, Member)] = &ordered([
        (required("_machine"), Member::Host(HostText::Machine)),
        // The version of `.mpy` files, without native code.
        (required("_mpy"), Member::Int(6)),
        (required("name"), Member::Str("micropython")),
        (required("version"), Member::Tuple(&VERSION)),
    ]);
    MEMBERS
});

const fn small(n: i32) -> Value {
    match Value::int(n) {
        Some(value) => value,
        None => Value::NULL,
    }
}

const VERSION_INFO: [Value; 3] = [small(3), small(4), small(0)];
/// The MicroPython that the language follows.
const VERSION: [Value; 4] = [small(1), small(30), small(0), required("preview")];

pub(crate) static GC: Module = Module::new(required("gc"), {
    const MEMBERS: &[(Value, Member)] = &ordered([
        (required("collect"), Member::Value(object::GC_COLLECT)),
        (required("disable"), Member::Value(object::GC_DISABLE)),
        (required("enable"), Member::Value(object::GC_ENABLE)),
        (required("isenabled"), Member::Value(object::GC_ISENABLED)),
        (required("mem_alloc"), Member::Value(object::GC_MEM_ALLOC)),
        (required("mem_free"), Member::Value(object::GC_MEM_FREE)),
        (
            required("threshold"),
            Member::Value(object::GC_THRESHOLD_FN),
        ),
    ]);
    MEMBERS
});

pub(crate) static MICROPYTHON: Module = Module::new(names::MICROPYTHON, {
    const MEMBERS: &[(Value, Member)] = &[(names::CONST, Member::Value(object::MICROPYTHON_CONST))];
    MEMBERS
});

/// The block with `argv`, `path`, `modules` and the settings of `gc`.
pub(crate) fn new_state(heap: &mut Heap<'_>) -> Result<Value, Fault> {
    let argv = list::new_list(heap, &[])?;
    let path = list::new_list(heap, &[])?;
    let modules = dict::new_dict(heap)?;
    let generator = crate::random::new_state(heap)?;
    let state = heap.alloc(Kind::Tuple, PARTS)?;
    for (at, value) in [argv, path, modules, Value::TRUE, small(-1), generator]
        .into_iter()
        .enumerate()
    {
        set(heap, state, at, value)?;
    }
    Ok(state)
}

pub(crate) fn get(heap: &Heap<'_>, state: Value, at: usize) -> Result<Value, Fault> {
    heap.values(state)?.get(at).ok_or(Fault::Corrupt)
}

pub(crate) fn set(heap: &mut Heap<'_>, state: Value, at: usize, value: Value) -> Result<(), Fault> {
    match heap.values_mut(state)?.set(at, value) {
        true => Ok(()),
        false => Err(Fault::Corrupt),
    }
}

const fn builtin(
    name: Value,
    min: u16,
    max: u16,
    function: fn(&mut Context<'_, '_>, &[Value]) -> Result<Value, Fault>,
) -> Builtin {
    Builtin {
        name,
        owner: Value::NULL,
        min,
        max,
        function,
    }
}

pub(crate) static CONST: Builtin = builtin(names::CONST, 1, 1, |_, args| {
    args.first().copied().ok_or(Fault::Corrupt)
});
pub(crate) static ENABLE: Builtin =
    builtin(required("enable"), 0, 0, |cx, _| switch(cx, Value::TRUE));
pub(crate) static DISABLE: Builtin =
    builtin(required("disable"), 0, 0, |cx, _| switch(cx, Value::FALSE));
pub(crate) static ISENABLED: Builtin = builtin(required("isenabled"), 0, 0, |cx, _| {
    let state = cx.modules.state();
    get(cx.heap, state, GC_ENABLED)
});
pub(crate) static MEM_ALLOC: Builtin = builtin(required("mem_alloc"), 0, 0, |cx, _| {
    let (words, _) = cx.heap.usage();
    int::from_u32(cx.heap, words.saturating_mul(4))
});
pub(crate) static MEM_FREE: Builtin = builtin(required("mem_free"), 0, 0, |cx, _| {
    let (_, words) = cx.heap.usage();
    int::from_u32(cx.heap, words.saturating_mul(4))
});
pub(crate) static THRESHOLD: Builtin = builtin(required("threshold"), 0, 1, threshold);

fn switch(cx: &mut Context<'_, '_>, on: Value) -> Result<Value, Fault> {
    let state = cx.modules.state();
    set(cx.heap, state, GC_ENABLED, on)?;
    Ok(Value::NONE)
}

/// The number is kept and given back. It has no effect on when the collector
/// runs.
fn threshold(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let state = cx.modules.state();
    let Some(&given) = args.first() else {
        return get(cx.heap, state, GC_THRESHOLD);
    };
    let n = <i32 as Arg>::take(cx, given)?;
    let kept = match n {
        ..0 => -1,
        _ => (n - n % BLOCK_BYTES).min(Value::INT_MAX - Value::INT_MAX % BLOCK_BYTES),
    };
    let kept = small(kept);
    set(cx.heap, state, GC_THRESHOLD, kept)?;
    Ok(Value::NONE)
}
