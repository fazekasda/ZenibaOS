//! What `str(exception)` is, made in pieces. Nothing here allocates except
//! [`message_str`], so an exception can be shown when there is no memory.

// The messages and the form of the arguments follow MicroPython, and the
// quoting follows its `uni_print_quoted`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstrunicode.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2016 Paul Sokolovsky

// The names of the error numbers are those of `errno`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/moderrno.c, MIT.
// Copyright (c) 2016 Damien P. George

// Texts of the errors of the VM.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/runtime.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/argcheck.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/bc.c, MIT.
// Copyright (c) 2014 Damien P. George
// Copyright (c) 2014 Paul Sokolovsky

// How `repr` quotes `bytes`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstr.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky

use super::{error_of, is_instance};
use crate::class;
use crate::error::FormatText;
use crate::heap::{Heap, Kind};
use crate::int::{self, PRINT_TEXT, short_decimal};
use crate::names::static_text;
use crate::object;
use crate::ops::{self, BinaryOp, UnaryOp};
use crate::string::{self, Text};
use crate::vm::display::emit;
use crate::{Class, Constant, Context, Error, Fault, Later, Refused, Value};
use crate::{bytearray, float, format, memoryview};

/// The most bytes that one step of [`write_part`] writes.
const CHUNK: usize = 64;

/// The names of `errno` that MicroPython knows, with their numbers.
const ERRNO: &[(i32, &[u8])] = &[
    (1, b"EPERM"),
    (2, b"ENOENT"),
    (5, b"EIO"),
    (9, b"EBADF"),
    (11, b"EAGAIN"),
    (12, b"ENOMEM"),
    (13, b"EACCES"),
    (16, b"EBUSY"),
    (17, b"EEXIST"),
    (19, b"ENODEV"),
    (21, b"EISDIR"),
    (22, b"EINVAL"),
    (95, b"EOPNOTSUPP"),
    (98, b"EADDRINUSE"),
    (103, b"ECONNABORTED"),
    (104, b"ECONNRESET"),
    (105, b"ENOBUFS"),
    (107, b"ENOTCONN"),
    (110, b"ETIMEDOUT"),
    (113, b"EHOSTUNREACH"),
    (114, b"EALREADY"),
    (115, b"EINPROGRESS"),
];

/// One piece of a text.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Part {
    Lit(&'static [u8]),
    /// One byte of a format code. One that is not ASCII is written as `?`,
    /// because a message is a `str`.
    Char(u8),
    /// A byte in hex, without a leading zero.
    Hex(u8),
    /// A number in hex, as MicroPython writes an address.
    Address(u32),
    /// The bytes of a `str`.
    Text(Value),
    Num(u32),
    Int(i32),
    /// The bits of a float.
    Float(u32),
    /// An integer in a block that is short enough to write without memory.
    Big(Value),
    /// A `str` or `bytes` as `repr` writes it.
    Quoted(Value),
    /// A value whose `repr` comes with RS13.
    Unprintable,
}

/// How far a [`Part`] has been written.
#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct Cursor {
    pub(crate) offset: u32,
    pub(crate) quote: u8,
}

/// What scans of chains have used of [`LINKS`] and [`SCAN_WORDS`].
#[derive(Clone, Copy, Default)]
pub(crate) struct Spent {
    pub(crate) links: usize,
    words: usize,
}

impl Spent {
    pub(crate) fn words(self) -> usize {
        self.words
    }
}

/// Where the text of an exception comes from.
#[derive(Clone, Copy)]
pub(crate) enum Shown {
    Nothing,
    Message(Error),
    /// The only argument.
    One(Value),
    /// Several arguments, in a tuple.
    Tuple(Value),
    /// `OSError` with a number that has a name, and the arguments.
    Errno(Value, &'static [u8]),
    /// The chain of exceptions goes on at this one.
    Further(Value),
}

/// The links of a chain of exceptions that one call of [`shown`] follows.
pub(crate) const LINKS: usize = 128;
/// The words that a link costs.
const LINK_WORDS: usize = 12;
/// The words after which a call of [`shown`] follows no further link: a link
/// with a text method to look for costs a look at every class of its order.
const SCAN_WORDS: usize = 4096;
/// The links that the whole text of one exception follows. `__init__` called
/// again can close a chain to a ring, which MicroPython ends when its
/// recursion goes too deep.
pub(crate) const MAX_CHAIN: usize = 4096;

/// What `str(exception)` shows. An only argument that is itself an exception
/// shows its own text, so this follows the chain, [`LINKS`] of it at most. With
/// `hooks` it stops at one whose class has a `__str__` or `__repr__` that `str`
/// calls, for a caller that can run Python.
pub(crate) fn shown(
    cx: &mut Context<'_, '_>,
    exception: Value,
    hooks: bool,
) -> Result<Shown, Fault> {
    Ok(shown_within(cx, exception, hooks, &mut Spent::default())?.0)
}

/// [`shown`], and the last exception of the chain that it got to, for a scan
/// over several values, which share what they have `spent`: the links out of
/// [`LINKS`] and the words out of [`SCAN_WORDS`]. Without any left the chain
/// goes on.
pub(crate) fn shown_within(
    cx: &mut Context<'_, '_>,
    exception: Value,
    hooks: bool,
    spent: &mut Spent,
) -> Result<(Shown, Value), Fault> {
    let (mut at, before) = (exception, spent.links);
    let shown = follow(cx, &mut at, hooks, spent);
    cx.charge((spent.links - before) * LINK_WORDS);
    Ok((shown?, at))
}

/// A message with a name of more bytes than this is written in pieces.
const LONG_NAME: usize = 128;

/// Whether a message has a long name in it, which only a name of the program
/// can be.
pub(crate) fn is_long_message(cx: &Context<'_, '_>, error: Error) -> Result<bool, Fault> {
    let mut n = 0;
    while let Some(part) = error_part(error, n) {
        if let Part::Text(name) = part
            && name.is_reference()
            && string::str_bytes(cx.heap, name)?.len() > LONG_NAME
        {
            return Ok(true);
        }
        n += 1;
    }
    Ok(false)
}

/// [`shown`] to the end of the chain, however long, for what runs to the end
/// anyway. `links` counts towards [`MAX_CHAIN`], and `None` is a longer chain,
/// as a ring is.
pub(crate) fn shown_to_end(
    cx: &mut Context<'_, '_>,
    exception: Value,
    links: &mut usize,
) -> Result<Option<Shown>, Fault> {
    let mut exception = exception;
    loop {
        let mut spent = Spent::default();
        let shown = shown_within(cx, exception, false, &mut spent)?.0;
        *links += spent.links;
        if *links > MAX_CHAIN {
            return Ok(None);
        }
        match shown {
            Shown::Further(next) => exception = next,
            shown => return Ok(Some(shown)),
        }
    }
}

fn follow(
    cx: &mut Context<'_, '_>,
    at: &mut Value,
    hooks: bool,
    spent: &mut Spent,
) -> Result<Shown, Fault> {
    while spent.links < LINKS && spent.words < SCAN_WORDS {
        let exception = *at;
        let args = super::get(cx.heap, exception, super::ARGS)?;
        let value = if args.is_null() {
            match error_of(cx.heap, exception)? {
                Some(Error::Key(key)) => key,
                Some(
                    Error::MemoryError
                    | Error::BadType
                    | Error::Raised(_)
                    | Error::StopIteration(Value::NONE),
                ) => return Ok(Shown::Nothing),
                Some(Error::StopIteration(value)) => value,
                Some(error) => return Ok(Shown::Message(error)),
                None => return Err(Fault::Corrupt),
            }
        } else {
            let count = match args {
                Value::EMPTY_TUPLE => 0,
                _ => cx.heap.values(args)?.len(),
            };
            if let Some(name) = errno(cx, exception, args, count)? {
                return Ok(Shown::Errno(args, name));
            }
            match count {
                0 => return Ok(Shown::Nothing),
                1 => cx.heap.values(args)?.get(0).ok_or(Fault::Corrupt)?,
                _ => return Ok(Shown::Tuple(args)),
            }
        };
        let mut hooked = false;
        if hooks && class::is_instance(cx.heap, value)? {
            spent.words += class::look_words(cx.heap, class::of(cx.heap, value)?)?;
            hooked = class::text_method(cx, value, true)?.is_some();
        }
        if hooked {
            return Ok(Shown::One(value));
        }
        if !is_instance(cx.heap, value)? {
            // An instance with a built-in base shows what that does.
            return Ok(Shown::One(class::native_part(cx.heap, value)?));
        }
        // A ring ends at the limit of the caller.
        spent.links += 1;
        spent.words += LINK_WORDS;
        *at = value;
    }
    Ok(Shown::Further(*at))
}

/// The name of the error number, for an `OSError` itself or one of `ipc` with
/// one or two arguments.
fn errno(
    cx: &Context<'_, '_>,
    exception: Value,
    args: Value,
    count: usize,
) -> Result<Option<&'static [u8]>, Fault> {
    let numbered = [
        object::OS_ERROR,
        object::IPC_TIMEOUT,
        object::IPC_PEER_GONE,
        object::IPC_BUSY,
        object::IPC_MISSING,
    ];
    let class = super::base_class_of(cx.heap, exception)?;
    if !numbered.contains(&class) || !(1..=2).contains(&count) {
        return Ok(None);
    }
    errno_name(cx, args)
}

/// The name of the first of `args`, if it is an error number that has one.
pub(crate) fn errno_name(
    cx: &Context<'_, '_>,
    args: Value,
) -> Result<Option<&'static [u8]>, Fault> {
    let first = cx.heap.values(args)?.get(0).ok_or(Fault::Corrupt)?;
    Ok(first
        .as_int()
        .and_then(|n| ERRNO.iter().find(|e| e.0 == n))
        .map(|e| e.1))
}

/// The parts of an `OSError` with an error number before its second argument.
pub(crate) const ERRNO_PARTS: usize = 5;

/// The second argument of such an `OSError` if it is an exception and part `n`,
/// which would be it, is next. A writer that does not ask for a frame goes on
/// with what that one shows.
pub(crate) fn behind_errno(
    heap: &Heap<'_>,
    shown: Shown,
    n: usize,
) -> Result<Option<Value>, Fault> {
    let Shown::Errno(args, _) = shown else {
        return Ok(None);
    };
    match heap.values(args)?.get(1) {
        Some(second) if n == ERRNO_PARTS && is_instance(heap, second)? => Ok(Some(second)),
        _ => Ok(None),
    }
}

/// Part `n` of the text.
pub(crate) fn part(cx: &Context<'_, '_>, shown: Shown, n: usize) -> Result<Option<Part>, Fault> {
    Ok(match shown {
        Shown::Nothing => None,
        Shown::Further(_) => return Err(Fault::Corrupt),
        Shown::Message(error) => error_part(error, n),
        Shown::One(value) => match n {
            0 => Some(display(cx, value)?),
            _ => None,
        },
        Shown::Tuple(args) => {
            let items = cx.heap.values(args)?;
            match n.checked_sub(1) {
                None => Some(Part::Lit(b"(")),
                Some(at) if at / 2 < items.len() => Some(match at % 2 {
                    0 if at == 0 => Part::Lit(b""),
                    0 => Part::Lit(b", "),
                    _ => repr(cx, items.get(at / 2).ok_or(Fault::Corrupt)?)?,
                }),
                Some(at) if at == 2 * items.len() => Some(Part::Lit(b")")),
                Some(_) => None,
            }
        }
        Shown::Errno(args, name) => {
            let values = cx.heap.values(args)?;
            let second = values.get(1);
            match n {
                0 => Some(Part::Lit(b"[Errno ")),
                1 => {
                    let number = values.get(0).and_then(Value::as_int);
                    Some(Part::Int(number.ok_or(Fault::Corrupt)?))
                }
                2 => Some(Part::Lit(b"] ")),
                3 => Some(Part::Lit(name)),
                4 if second.is_some() => Some(Part::Lit(b": ")),
                5 => match second {
                    Some(value) => Some(display(cx, value)?),
                    None => None,
                },
                _ => None,
            }
        }
    })
}

/// A value as `str` shows it.
fn display(cx: &Context<'_, '_>, value: Value) -> Result<Part, Fault> {
    Ok(match string::text(cx.heap, value)? {
        Some(Text::Str(_)) => Part::Text(value),
        _ => repr(cx, value)?,
    })
}

/// A value as `repr` shows it.
pub(crate) fn repr(cx: &Context<'_, '_>, value: Value) -> Result<Part, Fault> {
    // A view has a buffer and does not show it.
    if memoryview::is(cx.heap, value)? {
        return Ok(Part::Lit(b"<memoryview>"));
    }
    if string::buffer(cx.heap, value)?.is_some() {
        return Ok(Part::Quoted(value));
    }
    Ok(match value.class() {
        Class::Int(n) => Part::Int(n),
        Class::Constant(Constant::None) => Part::Lit(b"None"),
        Class::Constant(Constant::False) => Part::Lit(b"False"),
        Class::Constant(Constant::True) => Part::Lit(b"True"),
        Class::Constant(Constant::Ellipsis) => Part::Lit(b"Ellipsis"),
        Class::Constant(Constant::NotImplemented) => Part::Lit(b"NotImplemented"),
        Class::Constant(Constant::EmptyTuple) => Part::Lit(b"()"),
        Class::Ref(_) if float::is_float(cx.heap, value)? => {
            Part::Float(float::get(cx.heap, value)?.to_bits())
        }
        // The report allocates nothing, so a long integer is left out.
        Class::Ref(_) if int::is_long(cx.heap, value)? => Part::Lit(b"..."),
        Class::Ref(_) if int::is_int(cx.heap, value)? => Part::Big(value),
        _ => Part::Unprintable,
    })
}

/// The names of the unary operators that can fail (`mp_unary_op_method_name`).
fn unary_name(op: UnaryOp) -> &'static [u8] {
    match op {
        UnaryOp::Positive => b"__pos__",
        UnaryOp::Negative => b"__neg__",
        UnaryOp::Invert => b"__invert__",
        UnaryOp::Not | UnaryOp::Bool => b"__bool__",
        UnaryOp::Len => b"__len__",
        UnaryOp::Abs => b"__abs__",
    }
}

/// The names of the binary operators (`mp_binary_op_method_name`), empty where
/// MicroPython has none.
fn binary_name(op: BinaryOp) -> &'static [u8] {
    match op {
        BinaryOp::Less => b"__lt__",
        BinaryOp::More => b"__gt__",
        BinaryOp::Equal => b"__eq__",
        BinaryOp::LessEqual => b"__le__",
        BinaryOp::MoreEqual => b"__ge__",
        BinaryOp::NotEqual => b"__ne__",
        BinaryOp::In => b"__contains__",
        BinaryOp::InplaceAdd => b"__iadd__",
        BinaryOp::InplaceSubtract => b"__isub__",
        BinaryOp::Or => b"__or__",
        BinaryOp::Xor => b"__xor__",
        BinaryOp::And => b"__and__",
        BinaryOp::Lshift => b"__lshift__",
        BinaryOp::Rshift => b"__rshift__",
        BinaryOp::Add => b"__add__",
        BinaryOp::Subtract => b"__sub__",
        BinaryOp::Multiply => b"__mul__",
        BinaryOp::MatMultiply => b"__matmul__",
        BinaryOp::FloorDivide => b"__floordiv__",
        BinaryOp::TrueDivide => b"__truediv__",
        BinaryOp::Modulo => b"__mod__",
        BinaryOp::Power => b"__pow__",
        _ => b"",
    }
}

/// The task that adds what `NotImplementedError` misses.
fn task(part: Later) -> &'static [u8] {
    match part {
        Later::Rs13 => b"RS13",
        Later::Rs32 => b"RS32",
        Later::Rs82 => b"RS82",
    }
}

/// The message of a wrong format string.
fn format_text(text: FormatText) -> &'static [u8] {
    match text {
        FormatText::Invalid => b"invalid format specifier",
        FormatText::SignInString => b"sign not allowed in string format specifier",
        FormatText::SignWithChar => b"sign not allowed with integer format specifier 'c'",
        FormatText::EqualsInString => b"'=' alignment not allowed in string format specifier",
        FormatText::SingleBrace => b"single '}' encountered in format string",
        FormatText::BadConversion => b"bad conversion specifier",
        FormatText::Unmatched => b"unmatched '{' in format",
        FormatText::ExpectedColon => b"expected ':' after format specifier",
        FormatText::ToManual => {
            b"can't switch from automatic field numbering to manual field specification"
        }
        FormatText::ToAutomatic => {
            b"can't switch from manual field specification to automatic field numbering"
        }
        FormatText::Incomplete => b"incomplete format",
        FormatText::IncompleteKey => b"incomplete format key",
    }
}

/// Part `n` of the message of an error, with MicroPython's text.
fn error_part(error: Error, n: usize) -> Option<Part> {
    use Part::{Lit, Num, Text};
    let one = |text: &'static [u8]| [Some(Lit(text)), None, None, None, None, None, None];
    let around = |before: &'static [u8], value, after: &'static [u8]| {
        [
            Some(Lit(before)),
            Some(value),
            Some(Lit(after)),
            None,
            None,
            None,
            None,
        ]
    };
    let two = |a: &'static [u8], x, b: &'static [u8], y, c: &'static [u8]| {
        [
            Some(Lit(a)),
            Some(x),
            Some(Lit(b)),
            Some(y),
            Some(Lit(c)),
            None,
            None,
        ]
    };
    let parts = match error {
        Error::MemoryError
        | Error::BadType
        | Error::Raised(_)
        | Error::Key(_)
        | Error::StopIteration(_) => [None; 7],
        Error::Load(_) => one(b"incompatible .mpy file"),
        Error::Recursion => one(b"maximum recursion depth exceeded"),
        Error::NameNotDefined(name) => around(b"name '", Text(name), b"' isn't defined"),
        Error::LocalUnbound => one(b"local variable referenced before assignment"),
        Error::ZeroDivision => one(b"divide by zero"),
        Error::NegativeShift => one(b"negative shift count"),
        Error::UnsupportedUnary { op, operand } => two(
            b"unsupported type for ",
            Lit(unary_name(op)),
            b": '",
            Text(operand),
            b"'",
        ),
        Error::UnsupportedBinary { op, left, right } => [
            Some(Lit(b"unsupported types for ")),
            Some(Lit(binary_name(op))),
            Some(Lit(b": '")),
            Some(Text(left)),
            Some(Lit(b"', '")),
            Some(Text(right)),
            Some(Lit(b"'")),
        ],
        Error::NotIterable(class) => around(b"'", Text(class), b"' object isn't iterable"),
        Error::NotSubscriptable(class) => {
            around(b"'", Text(class), b"' object isn't subscriptable")
        }
        Error::NoItemAssignment(class) => around(
            b"'",
            Text(class),
            b"' object doesn't support item assignment",
        ),
        Error::NoItemDeletion(class) => {
            around(b"'", Text(class), b"' object doesn't support item deletion")
        }
        Error::NoLen(class) => around(b"object of type '", Text(class), b"' has no len()"),
        Error::IndexType { class, given } => two(
            b"",
            Text(class),
            b" indices must be integers, not ",
            Text(given),
            b"",
        ),
        Error::IndexRange(class) => around(b"", Text(class), b" index out of range"),
        Error::Unhashable(class) => around(b"unsupported type for __hash__: '", Text(class), b"'"),
        Error::NoAttribute { class, name } => two(
            b"'",
            Text(class),
            b"' object has no attribute '",
            Text(name),
            b"'",
        ),
        Error::TypeNoAttribute { class, name } => two(
            b"type object '",
            Text(class),
            b"' has no attribute '",
            Text(name),
            b"'",
        ),
        Error::TooFewValues(n) => around(b"need more than ", Num(n), b" values to unpack"),
        Error::TooManyValues(n) => around(b"too many values to unpack (expected ", Num(n), b")"),
        Error::SuperNotClass | Error::WrongArgumentType => one(b"argument has wrong type"),
        Error::NotCallable(class) => around(b"'", Text(class), b"' object isn't callable"),
        Error::ArgumentCount { expected, given } => two(
            b"function takes ",
            Num(expected),
            b" positional arguments but ",
            Num(given),
            b" were given",
        ),
        Error::ArgumentsMissing(n) => around(
            b"function missing ",
            Num(n),
            b" required positional arguments",
        ),
        Error::ArgumentsExcess { max, given } => two(
            b"function expected at most ",
            Num(max),
            b" arguments, got ",
            Num(given),
            b"",
        ),
        Error::NoKeywords => one(b"function doesn't take keyword arguments"),
        Error::MultipleValues(name) => around(
            b"function got multiple values for argument '",
            Text(name),
            b"'",
        ),
        Error::UnexpectedKeyword(name) => {
            around(b"unexpected keyword argument '", Text(name), b"'")
        }
        Error::MissingPositional(n) => around(
            b"function missing required positional argument #",
            Num(n),
            b"",
        ),
        Error::MissingKeyword(name) => around(
            b"function missing required keyword argument '",
            Text(name),
            b"'",
        ),
        Error::MissingKeywordOnly => one(b"function missing keyword-only argument"),
        Error::NotStr(class) => around(
            b"can't convert '",
            Text(class),
            b"' object to str implicitly",
        ),
        Error::ExtraKeywords => one(b"extra keyword arguments given"),
        Error::NotException => one(b"exceptions must derive from BaseException"),
        Error::NoActiveException => one(b"no active exception to reraise"),
        Error::NotImplemented(part) => around(b"not supported yet (", Lit(task(part)), b")"),
        Error::NoModule(name) => around(b"no module named '", Text(name), b"'"),
        Error::CannotImportName(name) => around(b"can't import name ", Text(name), b""),
        Error::ArgumentRequired(name) => around(b"'", Text(name), b"' argument required"),
        Error::CannotCreate(name) => around(b"cannot create '", Text(name), b"' instances"),
        Error::CannotMake(name) => around(b"can't create '", Text(name), b"' instances"),
        Error::GeneratorRunning => one(b"generator already executing"),
        Error::GeneratorStopIteration => one(b"generator raised StopIteration"),
        Error::GeneratorIgnoredExit => one(b"generator ignored GeneratorExit"),
        Error::SendNonNone => one(b"can't send non-None value to a just-started generator"),
        Error::NotIterator(class) => around(b"'", Text(class), b"' object isn't an iterator"),
        Error::IntOverflow => one(b"overflow converting long int to machine word"),
        Error::IntTooLarge => one(b"integer too large"),
        Error::ZeroModulus => one(b"divide by zero"),
        Error::NegativeUnsigned => one(b"can't convert negative int to unsigned"),
        Error::BytesOverflow(n) => around(b"value would overflow a ", Num(n), b" byte buffer"),
        Error::InfinityToInt => one(b"can't convert inf to int"),
        Error::NanToInt => one(b"can't convert NaN to int"),
        Error::IntSyntax(base) => around(b"invalid syntax for integer with base ", Num(base), b""),
        Error::IntBase => one(b"int() arg 2 must be >= 2 and <= 36"),
        Error::FloatSyntax => one(b"invalid syntax for number"),
        Error::Complex => one(b"complex values not supported"),
        Error::CannotConvertInt(class) => around(b"can't convert ", Text(class), b" to int"),
        Error::CannotConvertFloat(class) => around(b"can't convert ", Text(class), b" to float"),
        Error::BufferRequired => one(b"object with buffer protocol required"),
        Error::NotBinary(class) => around(
            b"unknown format code 'b' for object of type '",
            Text(class),
            b"'",
        ),
        Error::PowIntegers => one(b"pow() with 3 arguments requires integers"),
        Error::UnsupportedDivmod { left, right } => two(
            b"unsupported types for __divmod__: '",
            Text(left),
            b"', '",
            Text(right),
            b"'",
        ),
        Error::ExtraPositional => one(b"extra positional arguments given"),
        Error::StringIndex(given) => {
            around(b"string indices must be integers, not ", Text(given), b"")
        }
        Error::StringIndexRange => one(b"string index out of range"),
        Error::SliceStep => one(b"only slices with step=1 (aka None) are supported"),
        Error::SliceStepZero => one(b"slice step can't be zero"),
        Error::UnknownEncoding(name) => around(b"unknown encoding: ", Text(name), b""),
        Error::NoEncoding => one(b"string argument without an encoding"),
        Error::WrongArguments => one(b"wrong number of arguments"),
        Error::ByteRange => one(b"bytes value out of range"),
        Error::CharRange => one(b"char not in range(0x110000)"),
        Error::OrdLength(n) => around(
            b"ord() expected a character, but string of length ",
            Num(n),
            b" found",
        ),
        Error::NotBytes(class) => around(
            b"can't convert '",
            Text(class),
            b"' object to bytes implicitly",
        ),
        Error::EmptySeparator => one(b"empty separator"),
        Error::SubstringNotFound => one(b"substring not found"),
        Error::NonHexDigit => one(b"non-hex digit"),
        Error::RsplitNone => one(b"rsplit(None,n)"),
        Error::JoinItem => {
            one(b"join expects a list of str/bytes objects consistent with self object")
        }
        Error::Format(text) => one(format_text(text)),
        Error::UnknownFormat { code, class } => two(
            b"unknown format code '",
            Part::Char(code),
            b"' for object of type '",
            Text(class),
            b"'",
        ),
        Error::UnsupportedFormat { code, index } => [
            Some(Lit(b"unsupported format character '")),
            Some(Part::Char(code)),
            Some(Lit(b"' (0x")),
            Some(Part::Hex(code)),
            Some(Lit(b") at index ")),
            Some(Num(index)),
            None,
        ],
        Error::FormatNeedsDict => one(b"format needs a dict"),
        Error::NotEnoughArguments => one(b"format string needs more arguments"),
        Error::NotAllConverted => one(b"format string didn't convert all arguments"),
        Error::CharNeeded => one(b"%c needs int or char"),
        Error::IntegerNeeded => one(b"integer needed"),
        Error::CharOverflow => one(b"char not in range(0x110000)"),
        Error::AttributesUnsupported => one(b"attributes not supported"),
        Error::ArrayRequired => one(b"array/bytes required on right side"),
        Error::StaleShared => one(b"the shared buffer is gone"),
        Error::SharedView => one(b"copy a shared buffer with bytes() first"),
        Error::Incompatible => one(b"lhs and rhs should be compatible"),
        Error::ViewGone => one(b"the bytes of the view are gone"),
        Error::ZeroStep => one(b"zero step"),
        Error::PopEmpty => one(b"pop from empty list"),
        Error::NotInSequence => one(b"object not in sequence"),
        Error::EmptySequence => one(b"arg is an empty sequence"),
        Error::SortChanged => one(b"list modified during sort"),
        Error::DictChanged => one(b"dictionary changed during lookup"),
        Error::MathDomain => one(b"math domain error"),
        Error::NegativeFactorial => one(b"negative factorial"),
        Error::TooManyBits => one(b"bits must be 32 or less"),
        Error::BufferTooSmall => one(b"buffer too small"),
        Error::BadTypecode => one(b"bad typecode"),
        Error::StructTooLarge => one(b"format too large"),
        Error::TicksOverflow => one(b"ticks interval overflow"),
        Error::MktimeLength => one(b"mktime needs a tuple of length 8 or 9"),
        Error::JsonSyntax => one(b"syntax error in JSON"),
        Error::SeparatorsLength(n) => {
            around(b"requested length 2 but object has length ", Num(n), b"")
        }
        Error::NumberTooLong => one(b"number too long"),
        Error::SeparatorTooLong => one(b"separator too long"),
        Error::EveryRange => one(b"every must be 1 to 8388607"),
        Error::Refused(why) => one(match why {
            Refused::Name => b"bad name",
            Refused::SecondService => b"a program has one service",
            Refused::Value => b"value too long or too deep",
            Refused::Timeout => b"timeout_ms must be 1 to 60000",
            Refused::Offer => b"the offer cannot go with this",
            Refused::Itself => b"an offer goes to another program",
            Refused::End => b"wrong end of the stream",
            Refused::Mode => b"mode is 'r' or 'w'",
            Refused::Size => b"size must be 4096 to 65536",
            Refused::Count => b"n must be at least 1",
            Refused::Full => b"the shared buffer takes no more",
            Refused::Unsealed => b"seal the shared buffer first",
            Refused::BufferSize => b"size must be 1 to 262144",
        }),
        Error::InvalidArgument => one(b"[Errno 22] EINVAL"),
        Error::Busy => one(b"[Errno 16] EBUSY"),
        Error::NotPermitted => one(b"[Errno 1] EPERM"),
        Error::Ipc(2) => one(b"[Errno 2] ENOENT"),
        Error::Ipc(12) => one(b"[Errno 12] ENOMEM"),
        Error::Ipc(104) => one(b"[Errno 104] ECONNRESET"),
        Error::Ipc(105) => one(b"[Errno 105] ENOBUFS"),
        Error::Ipc(110) => one(b"[Errno 110] ETIMEDOUT"),
        Error::Ipc(_) => one(b"[Errno 16] EBUSY"),
        Error::DictEmpty => one(b"popitem(): dictionary is empty"),
        Error::SetEmpty => one(b"pop from an empty set"),
        Error::BaseType(name) => around(b"type '", Text(name), b"' isn't an acceptable base type"),
        Error::InitNotNone(class) => {
            around(b"__init__() should return None, not '", Text(class), b"'")
        }
        Error::TypeArguments => one(b"type takes 1 or 3 arguments"),
        Error::UserType => one(b"arg must be user-type"),
        Error::Unreadable => one(b"unreadable attribute"),
        Error::NoSuchAttribute => one(b"no such attribute"),
        Error::NameTooLong => one(b"name too long"),
        Error::LayoutConflict => one(b"multiple bases have instance lay-out conflict"),
        Error::NotClass => one(b"issubclass() arg 1 must be a class"),
        Error::NotClassInfo => one(b"issubclass() arg 2 must be a class or a tuple of classes"),
        Error::PairLength => one(b"dict update sequence has wrong length"),
        Error::NotTupleOrList(class) => {
            around(b"object '", Text(class), b"' isn't a tuple or list")
        }
    };
    parts.get(n).copied().flatten()
}

/// The digits of a number, at the end of the buffer.
fn digits(n: u32, buffer: &mut [u8; 10]) -> &[u8] {
    let mut rest = n;
    let mut start = buffer.len();
    for (at, byte) in buffer.iter_mut().enumerate().rev() {
        *byte = b'0' + (rest % 10) as u8;
        rest /= 10;
        start = at;
        if rest == 0 {
            break;
        }
    }
    buffer.get(start..).unwrap_or_default()
}

/// The longest part that is made in a buffer: a float such as
/// `-1000000000000000.0`.
const PLAIN: usize = 24;

/// The bytes of a part that is copied as it is.
fn plain<'a>(
    heap: &'a Heap<'_>,
    part: Part,
    buffer: &'a mut [u8; PLAIN],
) -> Result<&'a [u8], Fault> {
    Ok(match part {
        Part::Lit(text) => text,
        Part::Text(value) => string::str_bytes(heap, value)?,
        Part::Num(n) => {
            let mut number = [0; 10];
            let text = digits(n, &mut number);
            let target = buffer.get_mut(..text.len()).ok_or(Fault::Corrupt)?;
            target.copy_from_slice(text);
            target
        }
        Part::Int(n) => {
            let mut number = [0; 10];
            let text = digits(n.unsigned_abs(), &mut number);
            let start = usize::from(n < 0);
            if n < 0 {
                *buffer.first_mut().ok_or(Fault::Corrupt)? = b'-';
            }
            let end = start + text.len();
            let target = buffer.get_mut(start..end).ok_or(Fault::Corrupt)?;
            target.copy_from_slice(text);
            buffer.get(..end).ok_or(Fault::Corrupt)?
        }
        Part::Float(bits) => {
            let text = format::float_repr(f32::from_bits(bits));
            let text = text.as_bytes();
            let target = buffer.get_mut(..text.len()).ok_or(Fault::Corrupt)?;
            target.copy_from_slice(text);
            target
        }
        Part::Unprintable => b"...",
        Part::Char(code) => {
            *buffer.first_mut().ok_or(Fault::Corrupt)? = if code.is_ascii() { code } else { b'?' };
            buffer.get(..1).ok_or(Fault::Corrupt)?
        }
        Part::Hex(byte) => {
            let hex = |n: u8| n + if n < 10 { b'0' } else { b'a' - 10 };
            let both = [hex(byte >> 4), hex(byte & 0xf)];
            let text = both.get(usize::from(byte < 16)..).ok_or(Fault::Corrupt)?;
            let target = buffer.get_mut(..text.len()).ok_or(Fault::Corrupt)?;
            target.copy_from_slice(text);
            target
        }
        Part::Address(n) => {
            let mut hex = [0; 8];
            let mut rest = n;
            let mut start = hex.len();
            for slot in hex.iter_mut().rev() {
                *slot = b"0123456789abcdef"
                    .get((rest & 0xf) as usize)
                    .copied()
                    .ok_or(Fault::Corrupt)?;
                start -= 1;
                rest >>= 4;
                if rest == 0 {
                    break;
                }
            }
            let text = hex.get(start..).ok_or(Fault::Corrupt)?;
            let target = buffer.get_mut(..text.len()).ok_or(Fault::Corrupt)?;
            target.copy_from_slice(text);
            target
        }
        Part::Big(_) | Part::Quoted(_) => return Err(Fault::Corrupt),
    })
}

/// The escape that `repr` writes for a byte: the bytes and their number.
pub(crate) fn escape(byte: u8, quote: u8, is_bytes: bool) -> ([u8; 4], usize) {
    let short = |c| ([b'\\', c, 0, 0], 2);
    match byte {
        _ if byte == quote || byte == b'\\' => short(byte),
        b'\n' => short(b'n'),
        b'\r' => short(b'r'),
        b'\t' => short(b't'),
        // The bytes of other characters of a `str` pass as they are.
        _ if byte >= 0x20 && byte != 0x7f && (byte < 0x80 || !is_bytes) => ([byte, 0, 0, 0], 1),
        _ => {
            let hex = |n: u8| n + if n < 10 { b'0' } else { b'a' - 10 };
            ([b'\\', b'x', hex(byte >> 4), hex(byte & 0xf)], 4)
        }
    }
}

/// Writes the next piece of a part to the host. `true` when the part is done.
pub(crate) fn write_part(
    cx: &mut Context<'_, '_>,
    part: Part,
    cursor: &mut Cursor,
) -> Result<bool, Fault> {
    write_part_to(cx, part, cursor, Value::NULL)
}

/// As [`write_part`], into a `bytearray` or to the host, for a `sink` of
/// `NULL` or `display::PRINTED`.
/// A piece is written whole or not at all. The cursor has moved on then also.
pub(crate) fn write_part_to(
    cx: &mut Context<'_, '_>,
    part: Part,
    cursor: &mut Cursor,
    sink: Value,
) -> Result<bool, Fault> {
    cx.charge(CHUNK / 4);
    let done = cursor.offset as usize;
    if let Part::Big(value) = part {
        let mut buffer = [0; PRINT_TEXT];
        let text = short_decimal(cx.heap, value, &mut buffer)?.ok_or(Fault::Corrupt)?;
        let rest = text.get(done..).ok_or(Fault::Corrupt)?;
        let piece = rest.get(..CHUNK).unwrap_or(rest);
        let (len, last) = (piece.len(), piece.len() == rest.len());
        emit(cx, sink, piece)?;
        cursor.offset += len as u32;
        return Ok(last);
    }
    let Part::Quoted(value) = part else {
        let mut buffer = [0; PLAIN];
        let text = plain(cx.heap, part, &mut buffer)?;
        let rest = text.get(done..).ok_or(Fault::Corrupt)?;
        // A copy, because the text may lie in the heap that the sink is in.
        let mut piece = [0; CHUNK];
        let len = rest.len().min(CHUNK);
        let target = piece.get_mut(..len).ok_or(Fault::Corrupt)?;
        target.copy_from_slice(rest.get(..len).ok_or(Fault::Corrupt)?);
        let last = len == rest.len();
        emit(cx, sink, target)?;
        cursor.offset += len as u32;
        return Ok(last);
    };
    // The look for the quote is a call of its own, so that no step both reads
    // a long text for it and writes.
    if !matches!(cursor.quote, b'\'' | b'"') {
        choose_quote(cx, value, cursor)?;
        return Ok(false);
    }
    let done = cursor.offset as usize;
    let array = bytearray::is(cx.heap, value)?;
    let (text, is_bytes) = match string::text(cx.heap, value)? {
        Some(Text::Str(text)) => (text, false),
        Some(Text::Bytes(text)) => (text, true),
        None if array => (bytearray::contents(cx.heap, value)?, true),
        None => return Err(Fault::Corrupt),
    };
    let mut buffer = [0; CHUNK];
    let mut len = 0;
    let mut put = |bytes: &[u8], len: &mut usize| -> Result<(), Fault> {
        let target = buffer.get_mut(*len..*len + bytes.len());
        target.ok_or(Fault::Corrupt)?.copy_from_slice(bytes);
        *len += bytes.len();
        Ok(())
    };
    // Offset 0 is the opening quote, offset `n + 1` is byte `n`.
    if done == 0 {
        if array {
            put(b"bytearray(b", &mut len)?;
        } else if is_bytes {
            put(b"b", &mut len)?;
        }
        put(&[cursor.quote], &mut len)?;
        cursor.offset = 1;
    }
    let mut at = cursor.offset as usize - 1;
    let mut closed = false;
    while len + 4 <= CHUNK {
        let Some(&byte) = text.get(at) else {
            put(&[cursor.quote], &mut len)?;
            if array {
                put(b")", &mut len)?;
            }
            closed = true;
            break;
        };
        let (bytes, count) = escape(byte, cursor.quote, is_bytes);
        put(bytes.get(..count).ok_or(Fault::Corrupt)?, &mut len)?;
        at += 1;
    }
    cursor.offset = at as u32 + 1;
    emit(cx, sink, buffer.get(..len).ok_or(Fault::Corrupt)?)?;
    Ok(closed)
}

/// The bytes that one call of [`choose_quote`] looks at.
const SCAN: usize = 16 * 1024;

/// Chooses the quote of a `str` or `bytes`, `"` for one that has a `'` and no
/// `"`. While a long one is not read to its end, the cursor has the position,
/// and 1 for a quote if a `'` was seen.
fn choose_quote(cx: &mut Context<'_, '_>, value: Value, cursor: &mut Cursor) -> Result<(), Fault> {
    let text = match string::text(cx.heap, value)? {
        Some(Text::Str(text) | Text::Bytes(text)) => text,
        None => bytearray::contents(cx.heap, value)?,
    };
    // A call from outside can have made a `bytearray` shorter.
    let rest = text.get(cursor.offset as usize..).unwrap_or_default();
    let piece = rest.get(..SCAN).unwrap_or(rest);
    let (double, single) = (piece.contains(&b'"'), piece.contains(&b'\''));
    let (read, last) = (piece.len(), piece.len() == rest.len());
    cx.charge(read / 4);
    let single = single || cursor.quote == 1;
    if !double && !last {
        cursor.offset += read as u32;
        cursor.quote = u8::from(single);
        return Ok(());
    }
    cursor.offset = 0;
    cursor.quote = if single && !double { b'"' } else { b'\'' };
    Ok(())
}

/// `print` of an exception, all at once, as for a `str`. It allocates
/// nothing.
pub(crate) fn print(cx: &mut Context<'_, '_>, exception: Value) -> Result<(), Fault> {
    let Some(shown) = shown_to_end(cx, exception, &mut 0)? else {
        return Err(cx.raise(Error::Recursion));
    };
    let mut n = 0;
    while let Some(part) = part(cx, shown, n)? {
        if part == Part::Unprintable {
            return ops::not_yet(cx, Later::Rs13);
        }
        let mut cursor = Cursor::default();
        while !write_part(cx, part, &mut cursor)? {}
        n += 1;
    }
    Ok(())
}

/// The message of an error as a `str`, `None` for an error without one.
pub(super) fn message_str(cx: &mut Context<'_, '_>, error: Error) -> Result<Option<Value>, Fault> {
    let mut len = 0;
    let mut count = 0;
    while let Some(part) = error_part(error, count) {
        let mut buffer = [0; PLAIN];
        len += plain(cx.heap, part, &mut buffer)?.len();
        count += 1;
    }
    if count == 0 {
        return Ok(None);
    }
    cx.charge(len / 4);
    let text = cx.heap.alloc_bytes_uninit(Kind::Str, len)?;
    let mut at = 0;
    for n in 0..count {
        match error_part(error, n).ok_or(Fault::Corrupt)? {
            // A name in the arena is copied from block to block.
            Part::Text(name) if name.is_reference() => {
                let count = string::str_bytes(cx.heap, name)?.len();
                cx.heap.copy_bytes(name, 0, text, at, count)?;
                at += count;
            }
            Part::Text(name) => {
                let Class::Name(id) = name.class() else {
                    return Err(Fault::Corrupt);
                };
                let name = static_text(id).ok_or(Fault::Corrupt)?;
                put_at(cx.heap, text, &mut at, name)?;
            }
            part => {
                let mut buffer = [0; PLAIN];
                let bytes = match part {
                    Part::Lit(bytes) => bytes,
                    Part::Num(n) => digits(n, buffer.first_chunk_mut().ok_or(Fault::Corrupt)?),
                    Part::Char(_) | Part::Hex(_) => {
                        let mut own = [0; PLAIN];
                        let text = plain(cx.heap, part, &mut own)?;
                        buffer
                            .get_mut(..text.len())
                            .ok_or(Fault::Corrupt)?
                            .copy_from_slice(text);
                        buffer.get(..text.len()).ok_or(Fault::Corrupt)?
                    }
                    _ => return Err(Fault::Corrupt),
                };
                put_at(cx.heap, text, &mut at, bytes)?;
            }
        }
    }
    Ok(Some(text))
}

/// Writes bytes into a `str` block and moves on.
fn put_at(heap: &mut Heap<'_>, text: Value, at: &mut usize, bytes: &[u8]) -> Result<(), Fault> {
    let target = heap.bytes_mut(text)?.get_mut(*at..*at + bytes.len());
    target.ok_or(Fault::Corrupt)?.copy_from_slice(bytes);
    *at += bytes.len();
    Ok(())
}
