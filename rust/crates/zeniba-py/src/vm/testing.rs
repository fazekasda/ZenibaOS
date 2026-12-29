//! Images made by hand for the tests of the VM: a small assembler of `.mpy`
//! files, and what a test needs to run one.

// The two prelude encoders follow macros of MicroPython.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/bc.h, MIT.
// Copyright (c) 2013, 2014 Damien P. George

extern crate std;

use core::any::Any;
use core::num::NonZeroU64;
use std::string::{String, ToString};
use std::vec::Vec;

use super::*;
use crate::opcode;
use crate::ops::{BinaryOp, UnaryOp};
use crate::string::str_bytes;

/// Bytecode with jumps to labels. Each jump offset takes one byte.
#[derive(Clone, Default)]
pub(super) struct Asm {
    code: Vec<u8>,
    labels: Vec<(u32, usize)>,
    /// Where an offset goes, its label and whether it can be negative.
    jumps: Vec<(usize, u32, bool)>,
}

/// The variable-length number of the format, the highest 7 bits first.
fn number(out: &mut Vec<u8>, n: u32) {
    let mut parts = std::vec![(n & 0x7f) as u8];
    let mut rest = n >> 7;
    while rest != 0 {
        parts.push(0x80 | (rest & 0x7f) as u8);
        rest >>= 7;
    }
    out.extend(parts.iter().rev());
}

impl Asm {
    pub(super) fn op(mut self, op: u8) -> Self {
        self.code.push(op);
        self
    }

    /// An opcode with a number: a count, a local, a name or a constant.
    pub(super) fn with(mut self, op: u8, n: u32) -> Self {
        self.code.push(op);
        number(&mut self.code, n);
        self
    }

    /// A small integer from -16 to 47.
    pub(super) fn small(self, n: i32) -> Self {
        self.op((0x70 + 16 + n) as u8)
    }

    /// A small integer of any size.
    pub(super) fn int(mut self, n: i32) -> Self {
        self.code.push(opcode::LOAD_CONST_SMALL_INT);
        let mut parts = std::vec![(n & 0x7f) as u8];
        let mut rest = n >> 7;
        // The first byte must show the sign in bit 6.
        while !(rest == 0 && parts.last().unwrap() & 0x40 == 0
            || rest == -1 && parts.last().unwrap() & 0x40 != 0)
        {
            parts.push((rest & 0x7f) as u8);
            rest >>= 7;
        }
        for (i, part) in parts.iter().enumerate().rev() {
            self.code.push(part | if i == 0 { 0 } else { 0x80 });
        }
        self
    }

    /// Local `n`, below 16.
    pub(super) fn load(self, n: u8) -> Self {
        self.op(opcode::LOAD_FAST_MULTI + n)
    }

    pub(super) fn store(self, n: u8) -> Self {
        self.op(opcode::STORE_FAST_MULTI + n)
    }

    pub(super) fn binary(self, operator: BinaryOp) -> Self {
        self.op(opcode::BINARY_OP_MULTI + operator as u8)
    }

    pub(super) fn unary(self, operator: UnaryOp) -> Self {
        self.op(opcode::UNARY_OP_MULTI + operator as u8)
    }

    /// Joins code without jumps or labels.
    pub(super) fn append(mut self, other: Self) -> Self {
        assert!(other.labels.is_empty() && other.jumps.is_empty());
        self.code.extend(other.code);
        self
    }

    pub(super) fn label(mut self, label: u32) -> Self {
        self.labels.push((label, self.code.len()));
        self
    }

    /// A jump in either direction.
    pub(super) fn jump(mut self, op: u8, label: u32) -> Self {
        self.code.push(op);
        self.jumps.push((self.code.len(), label, true));
        self.code.push(0);
        self
    }

    /// A byte on its own, such as the count of `UNWIND_JUMP`.
    pub(super) fn byte(mut self, byte: u8) -> Self {
        self.code.push(byte);
        self
    }

    /// `JUMP_IF_*_OR_POP`, `FOR_ITER` and the handlers only go forward.
    pub(super) fn forward(mut self, op: u8, label: u32) -> Self {
        self.code.push(op);
        self.jumps.push((self.code.len(), label, false));
        self.code.push(0);
        self
    }

    pub(super) fn end(self) -> Self {
        self.op(opcode::LOAD_CONST_NONE).op(opcode::RETURN_VALUE)
    }

    fn assemble(&self) -> Vec<u8> {
        let mut code = self.code.clone();
        for &(at, label, signed) in &self.jumps {
            let &(_, target) = self.labels.iter().find(|l| l.0 == label).unwrap();
            let offset = target as isize - (at as isize + 1);
            let byte = if signed { offset + 0x40 } else { offset };
            assert!((0..0x80).contains(&byte), "jump too far");
            code[at] = byte as u8;
        }
        code
    }
}

/// One function, or the module.
#[derive(Clone, Default)]
pub(super) struct Func {
    pub(super) name: u32,
    pub(super) n_state: u32,
    pub(super) n_exc_stack: u32,
    pub(super) flags: u32,
    /// Names of the positional parameters, then of the keyword-only ones.
    pub(super) params: Vec<u32>,
    pub(super) kwonly: u32,
    pub(super) defaults: u32,
    pub(super) cells: Vec<u8>,
    /// The line table, as in the format. Empty puts every line at 1.
    pub(super) lines: Vec<u8>,
    pub(super) code: Asm,
    pub(super) children: Vec<Func>,
}

impl Func {
    fn write(&self, out: &mut Vec<u8>) {
        let mut body = Vec::new();
        self.signature(&mut body);
        let mut info = Vec::new();
        number(&mut info, self.name);
        for &param in &self.params {
            number(&mut info, param);
        }
        sizes(&mut body, info.len() + self.lines.len(), self.cells.len());
        body.extend(&info);
        body.extend(&self.lines);
        body.extend(&self.cells);
        body.extend(self.code.assemble());
        let children = u32::from(!self.children.is_empty());
        number(out, (body.len() as u32) << 3 | children << 2);
        out.extend(body);
        if !self.children.is_empty() {
            number(out, self.children.len() as u32);
            for child in &self.children {
                child.write(out);
            }
        }
    }

    /// `MP_BC_PRELUDE_SIG_ENCODE` of `py/bc.h`.
    fn signature(&self, out: &mut Vec<u8>) {
        let mut s = self.n_state - 1;
        let mut e = self.n_exc_stack;
        let mut f = self.flags;
        let mut a = self.params.len() as u32 - self.kwonly;
        let mut k = self.kwonly;
        let mut d = self.defaults;
        let mut z = ((s & 0xf) << 3 | (e & 1) << 2 | (a & 3)) as u8;
        s >>= 4;
        e >>= 1;
        a >>= 2;
        while s | e | f | a | k | d != 0 {
            out.push(0x80 | z);
            z = ((f & 1) << 6 | (s & 3) << 4 | (k & 1) << 3 | (a & 1) << 2 | (e & 1) << 1 | (d & 1))
                as u8;
            s >>= 2;
            e >>= 1;
            f >>= 1;
            a >>= 1;
            k >>= 1;
            d >>= 1;
        }
        out.push(z);
    }
}

/// `MP_BC_PRELUDE_SIZE_ENCODE`.
fn sizes(out: &mut Vec<u8>, mut info: usize, mut cells: usize) {
    loop {
        let mut z = ((info & 0x3f) << 1 | (cells & 1)) as u8;
        cells >>= 1;
        info >>= 6;
        if cells | info != 0 {
            z |= 0x80;
        }
        out.push(z);
        if cells | info == 0 {
            return;
        }
    }
}

/// The names and the constants of one image.
pub(super) struct Image {
    names: Vec<String>,
}

impl Image {
    pub(super) fn new() -> Self {
        Self {
            names: std::vec!["t.py".to_string(), "<module>".to_string()],
        }
    }

    pub(super) fn name(&mut self, text: &str) -> u32 {
        if let Some(at) = self.names.iter().position(|name| name == text) {
            return at as u32;
        }
        self.names.push(text.to_string());
        self.names.len() as u32 - 1
    }

    /// The module's function: `n_state` slots and this code.
    pub(super) fn module(n_state: u32, code: Asm) -> Func {
        Func {
            name: 1,
            n_state,
            code,
            ..Func::default()
        }
    }

    pub(super) fn build(&self, module: Func) -> Vec<u8> {
        let mut out = std::vec![b'M', 6, 0, 31];
        number(&mut out, self.names.len() as u32);
        number(&mut out, 0);
        for name in &self.names {
            number(&mut out, (name.len() as u32) << 1);
            out.extend(name.as_bytes());
            out.push(0);
        }
        module.write(&mut out);
        out
    }
}

/// Keeps what the program writes.
#[derive(Default)]
pub(super) struct Output(pub(super) Vec<u8>);

impl Host for Output {
    fn write(&mut self, bytes: &[u8]) {
        self.0.extend(bytes);
    }

    /// Shared buffers, given in pieces of 2: number 7, and number 9, of which
    /// the host has only the first 2 bytes left.
    fn read_shared(
        &mut self,
        _: u16,
        number: NonZeroU64,
        offset: usize,
        into: &mut [u8],
    ) -> Option<usize> {
        let text: &[u8] = match number.get() {
            7 => b"hello",
            9 => b"he",
            _ => return None,
        };
        let rest = text.get(offset..).filter(|rest| !rest.is_empty())?;
        let count = rest.len().min(into.len()).min(2);
        into.get_mut(..count)?.copy_from_slice(rest.get(..count)?);
        Some(count)
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }

    fn as_any_ref(&self) -> &dyn Any {
        self
    }
}

/// How much memory a test lends, and how much fuel each run gets.
#[derive(Clone, Copy)]
pub(super) struct Room {
    pub(super) arena: usize,
    pub(super) stack: usize,
    pub(super) frames: usize,
    pub(super) fuel: u32,
}

impl Default for Room {
    fn default() -> Self {
        Self {
            arena: 16 * 1024,
            stack: 256,
            frames: 16,
            fuel: u32::MAX,
        }
    }
}

/// Starts an image, lets `prepare` act on the VM, runs it to its end and gives
/// both to `check`.
pub(super) fn run_with<R>(
    room: Room,
    image: &[u8],
    prepare: impl FnOnce(&mut Vm<'_>),
    check: impl FnOnce(&mut Vm<'_>, Status) -> R,
) -> R {
    let mut arena = std::vec![0; room.arena];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut output = Output::default();
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut output).unwrap();
    vm.start(image).unwrap();
    prepare(&mut vm);
    for _ in 0..1_000_000 {
        let status = vm.run(room.fuel);
        if status != Status::Spent {
            return check(&mut vm, status);
        }
    }
    panic!("the program does not end");
}

pub(super) fn run<R>(room: Room, image: &[u8], check: impl FnOnce(&mut Vm<'_>, Status) -> R) -> R {
    run_with(room, image, |_| {}, check)
}

impl Vm<'_> {
    /// A global of the module by its name, while the module has a frame or has
    /// just ended.
    pub(super) fn global(&mut self, globals: Value, name: &str) -> Option<Value> {
        let name = self
            .names
            .intern(&mut self.heap, name.as_bytes())
            .ok()?
            .ok()?;
        dict::get(&self.heap, globals, name).unwrap()
    }

    pub(super) fn text(&self, value: Value) -> &[u8] {
        str_bytes(&self.heap, value).unwrap()
    }
}
