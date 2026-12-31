//! The module `struct`. A format describes at most [`MAX_ITEMS`] values in
//! [`MAX_BYTES`] bytes, so each function is one short step.

// The format strings, the sizes, the alignment and the half floats follow
// MicroPython on a 32-bit little-endian board.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modstruct.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014 Paul Sokolovsky
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/binary.c, MIT.
// Copyright (c) 2014-2017 Paul Sokolovsky
// Copyright (c) 2014-2019 Damien P. George

use crate::bind::{Arg, Function, Param};
use crate::heap::Kind;
use crate::module::{Member, Module, ordered};
use crate::names::required;
use crate::string::{self, Text, new_bytes};
use crate::{Context, Error, Fault, Value, bytearray, class, float, int, memoryview, object, ops};

/// The longest format, in bytes.
pub(crate) const MAX_FORMAT: usize = 256;
/// The most values that a format names.
pub(crate) const MAX_ITEMS: usize = 1024;
/// The most bytes that a format describes.
pub(crate) const MAX_BYTES: usize = 8 * 1024;

/// How values are laid out: `@`, the order and alignment of the board, or `<`
/// and `>` without alignment.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Order {
    Native,
    Little,
    Big,
}

/// A format string, copied out of the arena.
struct Format {
    text: [u8; MAX_FORMAT],
    len: usize,
    at: usize,
    order: Order,
}

/// One code of a format with its count.
#[derive(Clone, Copy)]
struct Field {
    count: usize,
    code: u8,
}

impl Format {
    fn new(cx: &mut Context<'_, '_>, value: Value) -> Result<Self, Fault> {
        // Only the start is looked at, so that a long text is one short step.
        let source = match string::text(cx.heap, value)? {
            Some(Text::Str(source) | Text::Bytes(source)) => source,
            None => {
                let name = ops::type_name(cx, value)?;
                return Err(cx.raise(Error::NotStr(name)));
            }
        };
        let source = source.get(..=MAX_FORMAT).unwrap_or(source);
        // What MicroPython reads ends at a null byte.
        let len = source.iter().position(|&b| b == 0).unwrap_or(source.len());
        let mut text = [0; MAX_FORMAT];
        let kept = len.min(MAX_FORMAT);
        let target = text.get_mut(..kept).ok_or(Fault::Corrupt)?;
        target.copy_from_slice(source.get(..kept).ok_or(Fault::Corrupt)?);
        cx.charge(len / 4);
        if len > MAX_FORMAT {
            return Err(cx.raise(Error::StructTooLarge));
        }
        if core::str::from_utf8(target.get(..len).ok_or(Fault::Corrupt)?).is_err() {
            return Err(cx.raise(Error::Raised(object::UNICODE_ERROR)));
        }
        let order = match text.first() {
            Some(b'<') => Order::Little,
            Some(b'>' | b'!') => Order::Big,
            _ => Order::Native,
        };
        // `=` is taken and refuses every code with a size, as MicroPython.
        let at = usize::from(matches!(
            text.first(),
            Some(b'<' | b'>' | b'!' | b'@' | b'=')
        ));
        Ok(Self {
            text,
            len,
            at,
            order,
        })
    }

    fn equals_sign(&self) -> bool {
        self.text.first() == Some(&b'=')
    }

    /// The next field, `None` at the end. A count without a code gives the
    /// code 0.
    fn next(&mut self) -> Option<Field> {
        if self.at >= self.len {
            return None;
        }
        let mut count = None;
        while let Some(digit @ b'0'..=b'9') = self.text.get(self.at).copied() {
            let digit = usize::from(digit - b'0');
            count = Some(
                count
                    .unwrap_or(0_usize)
                    .saturating_mul(10)
                    .saturating_add(digit),
            );
            self.at += 1;
        }
        let code = self.text.get(self.at).copied().unwrap_or(0);
        self.at += 1;
        Some(Field {
            count: count.unwrap_or(1),
            code,
        })
    }

    /// The size and the alignment of a code.
    fn size(&self, cx: &mut Context<'_, '_>, code: u8) -> Result<(usize, usize), Fault> {
        let size = match code {
            b'b' | b'B' => 1,
            b'h' | b'H' | b'e' => 2,
            b'i' | b'I' | b'l' | b'L' | b'f' => 4,
            b'q' | b'Q' | b'd' => 8,
            _ => 0,
        };
        if size == 0 || self.equals_sign() {
            return Err(cx.raise(Error::BadTypecode));
        }
        Ok((size, if self.order == Order::Native { size } else { 1 }))
    }
}

fn rounded(at: usize, align: usize) -> usize {
    at.next_multiple_of(align)
}

/// The bytes and the number of values that a format describes.
fn measure(cx: &mut Context<'_, '_>, value: Value) -> Result<(usize, usize), Fault> {
    let mut format = Format::new(cx, value)?;
    let (mut bytes, mut items) = (0_usize, 0_usize);
    while let Some(Field { count, code }) = format.next() {
        match code {
            b'x' => bytes = bytes.saturating_add(count),
            b's' => {
                items += 1;
                bytes = bytes.saturating_add(count);
            }
            _ => {
                let (size, align) = format.size(cx, code)?;
                if count > 0 {
                    bytes = rounded(bytes, align).saturating_add(size.saturating_mul(count));
                    items = items.saturating_add(count);
                }
            }
        }
        if bytes > MAX_BYTES || items > MAX_ITEMS {
            return Err(cx.raise(Error::StructTooLarge));
        }
    }
    Ok((bytes, items))
}

/// Where `offset` points in a buffer of `len` bytes that has to hold `size`
/// more from there.
fn start_at(
    cx: &mut Context<'_, '_>,
    offset: Option<Value>,
    len: usize,
    size: usize,
) -> Result<usize, Fault> {
    let offset = match offset {
        Some(value) if !value.is_null() => <i32 as Arg>::take(cx, value)?,
        _ => 0,
    };
    let start = match usize::try_from(offset) {
        Ok(start) => Some(start),
        Err(_) => len.checked_sub(offset.unsigned_abs() as usize),
    };
    match start {
        Some(start) if start.checked_add(size).is_some_and(|end| end <= len) => Ok(start),
        _ => Err(cx.raise(Error::BufferTooSmall)),
    }
}

/// The half float of a number, rounded half up as in MicroPython. A number
/// that is too large gives an infinity. Unlike there, a rounding that carries
/// and the largest subnormal values come out right.
fn half(x: f32) -> u16 {
    let bits = x.to_bits();
    let mut mantissa = (bits >> 13) & 0x3ff;
    if bits & (1 << 12) != 0 {
        mantissa += 1;
    }
    let mut exponent = ((bits >> 23) & 0xff) as i32;
    if exponent == 0xff {
        exponent = 0x1f;
        mantissa &= 0x3ff;
    } else if exponent != 0 {
        exponent -= 127 - 15;
        if exponent <= 0 {
            if exponent >= -10 {
                // Added, not or: the rounding may have carried into that bit.
                mantissa = (mantissa + 0x400) >> -exponent;
                mantissa = (mantissa >> 1) + (mantissa & 1);
            } else {
                mantissa = 0;
            }
            exponent = 0;
        } else if exponent >= 0x1f {
            exponent = 0x1f;
            mantissa = 0;
        }
    } else {
        mantissa = 0;
    }
    // A mantissa that rounded up to 0x400 carries into the exponent.
    ((bits >> 16) & 0x8000) as u16 | (((exponent as u32) << 10) + mantissa) as u16
}

fn from_half(bits: u16) -> f32 {
    let mut mantissa = u32::from(bits & 0x3ff);
    let mut exponent = u32::from((bits >> 10) & 0x1f);
    if exponent == 0x1f {
        exponent = 0xff;
    } else if exponent != 0 {
        exponent += 127 - 15;
    } else if mantissa != 0 {
        exponent = 127 - 15 + 1;
        while mantissa & 0x400 == 0 {
            mantissa <<= 1;
            exponent -= 1;
        }
        mantissa -= 0x400;
    }
    f32::from_bits((u32::from(bits & 0x8000) << 16) | (exponent << 23) | (mantissa << 13))
}

/// The bytes of a value, the least significant first.
fn packed(cx: &mut Context<'_, '_>, code: u8, value: Value) -> Result<[u8; 8], Fault> {
    let bits = match code {
        b'e' => u64::from(half(<f32 as Arg>::take(cx, value)?)),
        b'f' => u64::from(<f32 as Arg>::take(cx, value)?.to_bits()),
        b'd' => f64::from(<f32 as Arg>::take(cx, value)?).to_bits(),
        _ => {
            // The low bytes of any `int`: nothing is checked for overflow.
            let number = ops::as_number(class::native_part(cx.heap, value)?);
            if !int::is_int(cx.heap, number)? {
                // Raises the `TypeError` of what is no `int`.
                <i32 as Arg>::take(cx, value)?;
                return Err(Fault::Corrupt);
            }
            match number.as_int() {
                Some(n) => i64::from(n) as u64,
                None => int::low_u64(cx.heap, number)?,
            }
        }
    };
    Ok(bits.to_le_bytes())
}

/// Where the values of a format go or come from.
struct Target {
    /// The value that holds the bytes, a `bytes`, `bytearray` or view.
    value: Value,
    /// Where the format begins in it.
    start: usize,
}

impl Target {
    fn write(&self, cx: &mut Context<'_, '_>, at: usize, bytes: &[u8]) -> Result<(), Fault> {
        let from = self.start.checked_add(at).ok_or(Fault::Corrupt)?;
        let to = from.checked_add(bytes.len()).ok_or(Fault::Corrupt)?;
        let all = match cx.heap.kind(self.value)? {
            Kind::Bytes => cx.heap.bytes_mut(self.value)?,
            _ => memoryview::writable_contents(cx.heap, self.value)?,
        };
        all.get_mut(from..to)
            .ok_or(Fault::Corrupt)?
            .copy_from_slice(bytes);
        Ok(())
    }
}

/// The bytes of a value that has a buffer. Unlike `bind::Buffer` it does not
/// charge for all of them: a function pays for those that the format names.
fn readable<'a>(cx: &'a mut Context<'_, '_>, value: Value) -> Result<&'a [u8], Fault> {
    memoryview::refuse_unreadable(cx, value)?;
    if string::buffer(cx.heap, value)?.is_none() {
        return Err(cx.raise(Error::BufferRequired));
    }
    string::buffer(cx.heap, value)?.ok_or(Fault::Corrupt)
}

/// What `bind::Writable` checks, without its charge.
fn check_writable(cx: &mut Context<'_, '_>, value: Value) -> Result<(), Fault> {
    let view = memoryview::is(cx.heap, value)? && memoryview::writable(cx.heap, value)?.is_some();
    if view {
        return memoryview::refuse_unreadable(cx, value);
    }
    match bytearray::is(cx.heap, value)? {
        true => Ok(()),
        false => Err(cx.raise(Error::BufferRequired)),
    }
}

/// Writes `values` as the format says, until they or the format end. The
/// bytes that no value names stay as they are.
fn pack_values(
    cx: &mut Context<'_, '_>,
    format: &mut Format,
    target: &Target,
    values: &[Value],
) -> Result<(), Fault> {
    let mut values = values.iter().copied();
    let mut left = values.len();
    let mut at = 0_usize;
    while left > 0 {
        let Some(Field { count, code }) = format.next() else {
            break;
        };
        match code {
            b'x' => {
                for n in 0..count {
                    target.write(cx, at + n, &[0])?;
                }
                at += count;
            }
            b's' => {
                let value = values.next().ok_or(Fault::Corrupt)?;
                let value = class::native_part(cx.heap, value)?;
                left -= 1;
                let len = readable(cx, value)?.len().min(count);
                // Through a small piece: both lie in the arena.
                let mut piece = [0; 32];
                let mut done = 0;
                while done < count {
                    let now = piece.len().min(count - done);
                    let taken = now.min(len.saturating_sub(done));
                    piece = [0; 32];
                    if taken > 0 {
                        let from = readable(cx, value)?.get(done..done + taken);
                        piece
                            .get_mut(..taken)
                            .ok_or(Fault::Corrupt)?
                            .copy_from_slice(from.ok_or(Fault::Corrupt)?);
                    }
                    target.write(cx, at + done, piece.get(..now).ok_or(Fault::Corrupt)?)?;
                    done += now;
                }
                at += count;
            }
            _ => {
                let (size, align) = format.size(cx, code)?;
                for _ in 0..count {
                    let Some(value) = values.next() else {
                        break;
                    };
                    left -= 1;
                    at = rounded(at, align);
                    let mut bytes = packed(cx, code, value)?;
                    let bytes = bytes.get_mut(..size).ok_or(Fault::Corrupt)?;
                    if format.order == Order::Big {
                        bytes.reverse();
                    }
                    target.write(cx, at, bytes)?;
                    at += size;
                }
            }
        }
    }
    Ok(())
}

fn calcsize(cx: &mut Context<'_, '_>, format: Value) -> Result<Value, Fault> {
    let (bytes, _) = measure(cx, format)?;
    i32::try_from(bytes)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)
}

fn pack(cx: &mut Context<'_, '_>, format: Value, values: &[Value]) -> Result<Value, Fault> {
    let (size, items) = measure(cx, format)?;
    let mut format = Format::new(cx, format)?;
    cx.charge(size.saturating_add(items.saturating_mul(16)) / 4);
    let out = cx.heap.alloc_bytes_uninit(Kind::Bytes, size)?;
    cx.heap.bytes_mut(out)?.fill(0);
    let target = Target {
        value: out,
        start: 0,
    };
    pack_values(cx, &mut format, &target, values)?;
    Ok(out)
}

fn pack_into(
    cx: &mut Context<'_, '_>,
    format: Value,
    buffer: Value,
    offset: Value,
    values: &[Value],
) -> Result<Value, Fault> {
    let buffer = class::native_part(cx.heap, buffer)?;
    check_writable(cx, buffer)?;
    let (size, items) = measure(cx, format)?;
    let mut format = Format::new(cx, format)?;
    let len = memoryview::writable_contents(cx.heap, buffer)?.len();
    let start = start_at(cx, Some(offset), len, size)?;
    cx.charge(size.saturating_add(items.saturating_mul(16)) / 4);
    let target = Target {
        value: buffer,
        start,
    };
    pack_values(cx, &mut format, &target, values)?;
    Ok(Value::NONE)
}

fn unpack(
    cx: &mut Context<'_, '_>,
    format: Value,
    buffer: Value,
    offset: Value,
) -> Result<Value, Fault> {
    let (size, items) = measure(cx, format)?;
    let mut format = Format::new(cx, format)?;
    let buffer = class::native_part(cx.heap, buffer)?;
    let len = readable(cx, buffer)?.len();
    let start = start_at(cx, Some(offset), len, size)?;
    cx.charge(size.saturating_add(items.saturating_mul(16)) / 4);
    let out = match items {
        0 => Value::EMPTY_TUPLE,
        _ => cx.heap.alloc(Kind::Tuple, items)?,
    };
    // The values that follow are made while nothing is collected, so the
    // tuple and what it holds stay.
    let (mut at, mut item) = (0_usize, 0_usize);
    let put = |cx: &mut Context<'_, '_>, item: &mut usize, value: Value| -> Result<(), Fault> {
        let done = cx.heap.values_mut(out)?.set(*item, value);
        *item += 1;
        match done {
            true => Ok(()),
            false => Err(Fault::Corrupt),
        }
    };
    while item < items {
        let Some(Field { count, code }) = format.next() else {
            break;
        };
        match code {
            b'x' => at += count,
            b's' => {
                let value = new_field(cx, buffer, start + at, count)?;
                put(cx, &mut item, value)?;
                at += count;
            }
            _ => {
                let (size, align) = format.size(cx, code)?;
                for _ in 0..count {
                    at = rounded(at, align);
                    let mut bytes = [0; 8];
                    let from = start + at..start + at + size;
                    let from = readable(cx, buffer)?.get(from).ok_or(Fault::Corrupt)?;
                    let target = bytes.get_mut(..size).ok_or(Fault::Corrupt)?;
                    target.copy_from_slice(from);
                    if format.order == Order::Big {
                        target.reverse();
                    }
                    let value = unpacked(cx, code, size, bytes)?;
                    put(cx, &mut item, value)?;
                    at += size;
                }
            }
        }
    }
    Ok(out)
}

/// The `bytes` of a field `s`.
fn new_field(
    cx: &mut Context<'_, '_>,
    source: Value,
    from: usize,
    len: usize,
) -> Result<Value, Fault> {
    if len == 0 {
        return new_bytes(cx.heap, b"");
    }
    let out = cx.heap.alloc_bytes_uninit(Kind::Bytes, len)?;
    let mut piece = [0; 32];
    let mut done = 0;
    while done < len {
        let now = piece.len().min(len - done);
        let part = readable(cx, source)?.get(from + done..from + done + now);
        piece
            .get_mut(..now)
            .ok_or(Fault::Corrupt)?
            .copy_from_slice(part.ok_or(Fault::Corrupt)?);
        let target = cx.heap.bytes_mut(out)?.get_mut(done..done + now);
        target
            .ok_or(Fault::Corrupt)?
            .copy_from_slice(piece.get(..now).ok_or(Fault::Corrupt)?);
        done += now;
    }
    Ok(out)
}

/// The value of `size` bytes, the least significant first and the others 0.
fn unpacked(
    cx: &mut Context<'_, '_>,
    code: u8,
    size: usize,
    bytes: [u8; 8],
) -> Result<Value, Fault> {
    let raw = u64::from_le_bytes(bytes);
    match code {
        b'e' => float::new(cx.heap, from_half(raw as u16)),
        b'f' => float::new(cx.heap, f32::from_bits(raw as u32)),
        b'd' => float::new(cx.heap, f64::from_bits(raw) as f32),
        b'b' | b'h' | b'i' | b'l' | b'q' => {
            let unused = 64 - 8 * u32::try_from(size).map_err(|_| Fault::Corrupt)?;
            int::from_i64(cx.heap, ((raw << unused) as i64) >> unused)
        }
        _ => int::from_u64(cx.heap, raw),
    }
}

const fn needed(name: &'static str) -> Param {
    Param {
        name,
        required: true,
    }
}

static CALCSIZE: Function = Function::new(&[needed("fmt")], false, false, |cx, a, _| {
    calcsize(cx, a[0])
});
static PACK: Function = Function::new(&[needed("fmt")], false, true, |cx, a, rest| {
    pack(cx, a[0], rest)
});
static PACK_INTO: Function = Function::new(
    &[needed("fmt"), needed("buffer"), needed("offset")],
    false,
    true,
    |cx, a, rest| pack_into(cx, a[0], a[1], a[2], rest),
);
static UNPACK: Function = Function::new(
    &[
        needed("fmt"),
        needed("buffer"),
        Param {
            name: "offset",
            required: false,
        },
    ],
    false,
    false,
    |cx, a, _| unpack(cx, a[0], a[1], a[2]),
);

pub(crate) static STRUCT: Module = Module::new(required("struct"), {
    const MEMBERS: &[(Value, Member)] = &ordered([
        (required("calcsize"), Member::Function(&CALCSIZE)),
        (required("pack"), Member::Function(&PACK)),
        (required("pack_into"), Member::Function(&PACK_INTO)),
        (required("unpack"), Member::Function(&UNPACK)),
        (required("unpack_from"), Member::Function(&UNPACK)),
    ]);
    MEMBERS
});
