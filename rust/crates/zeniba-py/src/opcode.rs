//! The opcodes of bytecode version 6, with MicroPython's numbers and argument
//! formats (`py/bc0.h`, MIT), and the one decoder that everything which reads
//! bytecode shares.
//!
//! An opcode is one byte, then its argument, then for three opcodes one more
//! byte. The groups that keep their argument in the opcode byte itself are
//! decoded to the first opcode of the group and the argument.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/bc0.h, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use crate::Value;

/// How the argument of an opcode is written.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Format {
    /// No argument.
    None,
    /// An entry of the module's name table.
    Name,
    /// An entry of the module's constants.
    Constant,
    /// A function among the children of this one.
    Child,
    /// A local number.
    Local,
    /// A count or a set of flags.
    Uint,
    /// A signed small integer.
    Int,
    /// A jump in either direction.
    Jump,
    /// A jump forward.
    Forward,
    /// The small integer is part of the opcode.
    IntInOpcode,
    /// The local number is part of the opcode.
    LocalInOpcode,
    /// The operator is part of the opcode.
    OperatorInOpcode,
}

/// The argument of a decoded instruction.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Arg {
    None,
    Name(u32),
    Constant(u32),
    Child(u32),
    Local(u32),
    Uint(u32),
    Int(i32),
    /// The offset of the target from the start of the function's bytecode. It
    /// may lie behind the end of a broken function.
    Jump(u32),
}

/// A decoded instruction.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Instruction {
    /// The opcode, or the first opcode of its group.
    pub op: u8,
    pub arg: Arg,
    /// The byte after the argument of `UNWIND_JUMP` (handlers to leave, 0x80
    /// to drop an iterator too) and of `MAKE_CLOSURE` (closed-over values),
    /// otherwise 0.
    pub extra: u8,
    /// The length in bytes, all included.
    pub len: u8,
}

/// The longest instruction: opcode, 5 bytes of argument and the extra byte.
pub const MAX_LEN: usize = 2 + MAX_UINT_BYTES;
/// The bytes of a variable-length number of 32 bits.
const MAX_UINT_BYTES: usize = 5;
/// The opcodes with an extra byte are those that have none of these bits.
const EXTRA_BYTE_MASK: u8 = 0x9e;

/// Why bytes are not an instruction or a number.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum DecodeError {
    UnknownOpcode,
    /// The bytes end too early.
    Truncated,
    /// A number is too large, or a jump leads before the start.
    Argument,
}

#[derive(Clone, Copy)]
struct Entry {
    base: u8,
    format: Format,
}

macro_rules! opcodes {
    ($($name:ident = $code:literal $(* $count:literal)? => $format:ident,)*) => {
        $(pub const $name: u8 = $code;)*

        /// Each opcode byte that means something.
        static TABLE: [Option<Entry>; 256] = table(&[
            $(($code, 1 $(* $count)?, Format::$format),)*
        ]);
    };
}

#[allow(
    clippy::indexing_slicing,
    reason = "evaluated by the compiler, which rejects an index out of range"
)]
const fn table(groups: &[(u8, u32, Format)]) -> [Option<Entry>; 256] {
    let mut table = [None; 256];
    let mut i = 0;
    while i < groups.len() {
        let (base, count, format) = groups[i];
        let mut n = 0;
        while n < count {
            let at = base as usize + n as usize;
            assert!(table[at].is_none(), "two opcodes with one number");
            table[at] = Some(Entry { base, format });
            n += 1;
        }
        i += 1;
    }
    table
}

opcodes! {
    LOAD_CONST_STRING = 0x10 => Name,
    LOAD_NAME = 0x11 => Name,
    LOAD_GLOBAL = 0x12 => Name,
    LOAD_ATTR = 0x13 => Name,
    LOAD_METHOD = 0x14 => Name,
    LOAD_SUPER_METHOD = 0x15 => Name,
    STORE_NAME = 0x16 => Name,
    STORE_GLOBAL = 0x17 => Name,
    STORE_ATTR = 0x18 => Name,
    DELETE_NAME = 0x19 => Name,
    DELETE_GLOBAL = 0x1a => Name,
    IMPORT_NAME = 0x1b => Name,
    IMPORT_FROM = 0x1c => Name,

    MAKE_CLOSURE = 0x20 => Child,
    MAKE_CLOSURE_DEFARGS = 0x21 => Child,
    LOAD_CONST_SMALL_INT = 0x22 => Int,
    LOAD_CONST_OBJ = 0x23 => Constant,
    LOAD_FAST_N = 0x24 => Local,
    LOAD_DEREF = 0x25 => Local,
    STORE_FAST_N = 0x26 => Local,
    STORE_DEREF = 0x27 => Local,
    DELETE_FAST = 0x28 => Local,
    DELETE_DEREF = 0x29 => Local,
    BUILD_TUPLE = 0x2a => Uint,
    BUILD_LIST = 0x2b => Uint,
    BUILD_MAP = 0x2c => Uint,
    BUILD_SET = 0x2d => Uint,
    BUILD_SLICE = 0x2e => Uint,
    STORE_COMP = 0x2f => Uint,

    UNPACK_SEQUENCE = 0x30 => Uint,
    UNPACK_EX = 0x31 => Uint,
    MAKE_FUNCTION = 0x32 => Child,
    MAKE_FUNCTION_DEFARGS = 0x33 => Child,
    CALL_FUNCTION = 0x34 => Uint,
    CALL_FUNCTION_VAR_KW = 0x35 => Uint,
    CALL_METHOD = 0x36 => Uint,
    CALL_METHOD_VAR_KW = 0x37 => Uint,

    UNWIND_JUMP = 0x40 => Jump,
    JUMP = 0x42 => Jump,
    POP_JUMP_IF_TRUE = 0x43 => Jump,
    POP_JUMP_IF_FALSE = 0x44 => Jump,
    JUMP_IF_TRUE_OR_POP = 0x45 => Forward,
    JUMP_IF_FALSE_OR_POP = 0x46 => Forward,
    SETUP_WITH = 0x47 => Forward,
    SETUP_EXCEPT = 0x48 => Forward,
    SETUP_FINALLY = 0x49 => Forward,
    POP_EXCEPT_JUMP = 0x4a => Forward,
    FOR_ITER = 0x4b => Forward,

    LOAD_CONST_FALSE = 0x50 => None,
    LOAD_CONST_NONE = 0x51 => None,
    LOAD_CONST_TRUE = 0x52 => None,
    LOAD_NULL = 0x53 => None,
    LOAD_BUILD_CLASS = 0x54 => None,
    LOAD_SUBSCR = 0x55 => None,
    STORE_SUBSCR = 0x56 => None,
    DUP_TOP = 0x57 => None,
    DUP_TOP_TWO = 0x58 => None,
    POP_TOP = 0x59 => None,
    ROT_TWO = 0x5a => None,
    ROT_THREE = 0x5b => None,
    WITH_CLEANUP = 0x5c => None,
    END_FINALLY = 0x5d => None,
    GET_ITER = 0x5e => None,
    GET_ITER_STACK = 0x5f => None,

    STORE_MAP = 0x62 => None,
    RETURN_VALUE = 0x63 => None,
    RAISE_LAST = 0x64 => None,
    RAISE_OBJ = 0x65 => None,
    RAISE_FROM = 0x66 => None,
    YIELD_VALUE = 0x67 => None,
    YIELD_FROM = 0x68 => None,
    IMPORT_STAR = 0x69 => None,

    LOAD_CONST_SMALL_INT_MULTI = 0x70 * 64 => IntInOpcode,
    LOAD_FAST_MULTI = 0xb0 * 16 => LocalInOpcode,
    STORE_FAST_MULTI = 0xc0 * 16 => LocalInOpcode,
    UNARY_OP_MULTI = 0xd0 * 4 => OperatorInOpcode,
    BINARY_OP_MULTI = 0xd7 * 35 => OperatorInOpcode,
}

/// The integer of the first opcode of `LOAD_CONST_SMALL_INT_MULTI`, negated.
const SMALL_INT_EXCESS: i32 = 16;

// The numbers of opcodes that `bc0.h` defines in each row of 16. Its comments
// draw a letter for each, except in row 0xd0: they draw 16 there, 7 for the
// unary operators, of which only 4 exist.
#[allow(
    clippy::indexing_slicing,
    reason = "evaluated by the compiler, which rejects an index out of range"
)]
const _: () = {
    const ROWS: [u32; 16] = [0, 13, 16, 8, 11, 16, 8, 16, 16, 16, 16, 16, 16, 13, 16, 10];
    let mut row = 0;
    while row < ROWS.len() {
        let mut defined = 0;
        let mut i = 0;
        while i < 16 {
            if TABLE[row * 16 + i].is_some() {
                defined += 1;
            }
            i += 1;
        }
        assert!(defined == ROWS[row]);
        row += 1;
    }
    // MicroPython finds the extra byte by a mask.
    let mut op = 0;
    while op < 256 {
        if TABLE[op].is_some() {
            let code = op as u8;
            let listed =
                code == UNWIND_JUMP || code == MAKE_CLOSURE || code == MAKE_CLOSURE_DEFARGS;
            assert!(has_extra_byte(code) == listed);
        }
        op += 1;
    }
};

const fn has_extra_byte(op: u8) -> bool {
    op & EXTRA_BYTE_MASK == 0
}

/// How the argument of an opcode is written, `None` for a byte that is no
/// opcode.
pub fn format(op: u8) -> Option<Format> {
    TABLE
        .get(usize::from(op))
        .copied()
        .flatten()
        .map(|e| e.format)
}

/// Whether the instruction after this one can run next.
pub fn falls_through(op: u8) -> bool {
    !matches!(
        op,
        RETURN_VALUE | RAISE_LAST | RAISE_OBJ | RAISE_FROM | JUMP | UNWIND_JUMP | POP_EXCEPT_JUMP
    )
}

/// The instruction at offset `at` of a function's bytecode.
pub fn decode(code: &[u8], at: usize) -> Result<Instruction, DecodeError> {
    let byte = *code.get(at).ok_or(DecodeError::Truncated)?;
    let entry = TABLE
        .get(usize::from(byte))
        .copied()
        .flatten()
        .ok_or(DecodeError::UnknownOpcode)?;
    let mut next = at + 1;
    let in_opcode = u32::from(byte - entry.base);
    let arg = match entry.format {
        Format::None => Arg::None,
        Format::Name => Arg::Name(uint(code, &mut next)?),
        Format::Constant => Arg::Constant(uint(code, &mut next)?),
        Format::Child => Arg::Child(uint(code, &mut next)?),
        Format::Local => Arg::Local(uint(code, &mut next)?),
        Format::Uint => Arg::Uint(uint(code, &mut next)?),
        Format::Int => Arg::Int(small_int(code, &mut next)?),
        Format::Jump => Arg::Jump(target(code, &mut next, true)?),
        Format::Forward => Arg::Jump(target(code, &mut next, false)?),
        Format::IntInOpcode => Arg::Int(in_opcode.cast_signed() - SMALL_INT_EXCESS),
        Format::LocalInOpcode => Arg::Local(in_opcode),
        Format::OperatorInOpcode => Arg::Uint(in_opcode),
    };
    let extra = if has_extra_byte(byte) {
        let extra = *code.get(next).ok_or(DecodeError::Truncated)?;
        next += 1;
        extra
    } else {
        0
    };
    Ok(Instruction {
        op: entry.base,
        arg,
        extra,
        len: (next - at) as u8,
    })
}

/// A number of 7 bits per byte, the highest first, with 0x80 in all bytes but
/// the last. Moves `at` behind it.
pub(crate) fn uint(bytes: &[u8], at: &mut usize) -> Result<u32, DecodeError> {
    let mut number: u32 = 0;
    for _ in 0..MAX_UINT_BYTES {
        let byte = *bytes.get(*at).ok_or(DecodeError::Truncated)?;
        *at += 1;
        number = number.checked_mul(1 << 7).ok_or(DecodeError::Argument)? | u32::from(byte & 0x7f);
        if byte & 0x80 == 0 {
            return Ok(number);
        }
    }
    Err(DecodeError::Argument)
}

/// As [`uint`], with the sign in bit 6 of the first byte.
fn small_int(bytes: &[u8], at: &mut usize) -> Result<i32, DecodeError> {
    let first = *bytes.get(*at).ok_or(DecodeError::Truncated)?;
    let mut number: i64 = if first & 0x40 != 0 { -1 } else { 0 };
    for _ in 0..MAX_UINT_BYTES {
        let byte = *bytes.get(*at).ok_or(DecodeError::Truncated)?;
        *at += 1;
        // 5 rounds of 7 bits cannot overflow 64 bits.
        number = (number << 7) | i64::from(byte & 0x7f);
        if byte & 0x80 == 0 {
            return i32::try_from(number)
                .ok()
                .filter(|&n| Value::int(n).is_some())
                .ok_or(DecodeError::Argument);
        }
    }
    Err(DecodeError::Argument)
}

/// A jump offset of one or two bytes, as an absolute offset. It counts from the
/// end of these bytes, before any extra byte.
fn target(code: &[u8], at: &mut usize, signed: bool) -> Result<u32, DecodeError> {
    let low = *code.get(*at).ok_or(DecodeError::Truncated)?;
    *at += 1;
    let (mut offset, bias) = (i64::from(low & 0x7f), 0x40);
    let bias = if low & 0x80 != 0 {
        let high = *code.get(*at).ok_or(DecodeError::Truncated)?;
        *at += 1;
        offset |= i64::from(high) << 7;
        0x4000
    } else {
        bias
    };
    if signed {
        offset -= bias;
    }
    u32::try_from(*at as i64 + offset).map_err(|_| DecodeError::Argument)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn one(bytes: &[u8]) -> (u8, Arg, u8, u8) {
        let i = decode(bytes, 0).unwrap();
        (i.op, i.arg, i.extra, i.len)
    }

    #[test]
    fn every_format_of_argument() {
        assert_eq!(one(&[0x63]), (RETURN_VALUE, Arg::None, 0, 1));
        assert_eq!(one(&[0x11, 0x81, 0x00]), (LOAD_NAME, Arg::Name(128), 0, 3));
        assert_eq!(
            one(&[0x22, 0x7f]),
            (LOAD_CONST_SMALL_INT, Arg::Int(-1), 0, 2)
        );
        // 64 needs a byte of its own for the sign.
        assert_eq!(
            one(&[0x22, 0x80, 0x40]),
            (LOAD_CONST_SMALL_INT, Arg::Int(64), 0, 3)
        );
        let multi = LOAD_CONST_SMALL_INT_MULTI;
        assert_eq!(one(&[0x70]), (multi, Arg::Int(-16), 0, 1));
        assert_eq!(one(&[0xaf]), (multi, Arg::Int(47), 0, 1));
        assert_eq!(one(&[0xc3]), (STORE_FAST_MULTI, Arg::Local(3), 0, 1));
        assert_eq!(one(&[0xf9]), (BINARY_OP_MULTI, Arg::Uint(34), 0, 1));
        assert_eq!(
            one(&[0x20, 0x01, 0x02]),
            (MAKE_CLOSURE, Arg::Child(1), 2, 3)
        );
    }

    #[test]
    fn jumps_count_from_the_end_of_their_offset() {
        // At offset 1: JUMP back by 3, to offset 0.
        let back = [0x51, 0x42, 0x40 - 3];
        assert_eq!(decode(&back, 1).map(|i| i.arg), Ok(Arg::Jump(0)));
        assert_eq!(one(&[0x42, 0x41]), (JUMP, Arg::Jump(3), 0, 2));
        assert_eq!(one(&[0x42, 0x81, 0x80]), (JUMP, Arg::Jump(4), 0, 3));
        assert_eq!(one(&[0x4b, 0x80, 0x01]), (FOR_ITER, Arg::Jump(131), 0, 3));
        assert_eq!(
            one(&[0x40, 0x42, 0x81]),
            (UNWIND_JUMP, Arg::Jump(4), 0x81, 3)
        );
        assert_eq!(decode(&[0x42, 0x00], 0), Err(DecodeError::Argument));
    }

    #[test]
    fn what_is_no_instruction() {
        assert_eq!(decode(&[0x00], 0), Err(DecodeError::UnknownOpcode));
        assert_eq!(decode(&[0xd4], 0), Err(DecodeError::UnknownOpcode));
        assert_eq!(decode(&[0xfa], 0), Err(DecodeError::UnknownOpcode));
        assert_eq!(decode(&[0x11], 0), Err(DecodeError::Truncated));
        assert_eq!(decode(&[0x11, 0x80], 0), Err(DecodeError::Truncated));
        assert_eq!(decode(&[0x40, 0x40], 0), Err(DecodeError::Truncated));
        assert_eq!(
            decode(&[0x11, 0x90, 0x80, 0x80, 0x80, 0x00], 0),
            Err(DecodeError::Argument)
        );
        // 2^30 does not fit a small integer.
        assert_eq!(
            decode(&[0x22, 0x84, 0x80, 0x80, 0x80, 0x00], 0),
            Err(DecodeError::Argument)
        );
    }
}
