// SPDX-License-Identifier: Apache-2.0
//! JSON codec for `/system/wifi.json`. `decode` reads a file as V1's
//! `zeniba_wifi._load` and `_decode` read it, and `encode` writes the bytes of
//! V1's `_encode`. The split of the rules between this module and `profile` is
//! in the module comment of `profile`.
//!
//! V1 hands the file to MicroPython's `json.loads` (`extmod/modjson.c`), which
//! is far more lenient than JSON. `decode` is a port of its state machine, so
//! it accepts and refuses the same files. V1's leniencies, all kept on purpose:
//!
//! - `,` and `:` count as white space anywhere between values. `{"v" 1}` and
//!   `[1 2]` are valid, and so is `{,"v":,1,}`.
//! - `]` closes an object and `}` closes a list.
//! - A key without a value before the end of its object is dropped. The key
//!   stays pending: the next value stored in any object, even an outer one,
//!   gets it as its name.
//! - A key can be any value but an object or a list. A key that is not a string
//!   is an unknown field.
//! - Strings may hold raw control bytes. `\` before any byte other than `b`,
//!   `f`, `n`, `r`, `t` and `u` stands for that byte. `\u` takes the next four
//!   bytes, whatever they are, and combines them as V1's hex conversion does
//!   with wrapping byte arithmetic. A lone surrogate is a valid string.
//! - A NUL byte ends the input, except where an escape consumes it as data.
//!   Bytes after the end of the value and its trailing white space are ignored
//!   if a NUL follows them directly.
//! - Numbers are the bytes `-+.eE` and digits after a leading `-` or digit, as
//!   MicroPython's `int` and `float` parse them: `01`, `1.`, `-.`, `-e5` and
//!   `1.e3` are numbers, `1e`, `1-2` and `1.2.3` are not JSON.
//! - Duplicate field names: the last value wins.
//! - `v` is 1 for the integer 1, `true` and a float that the badge reads as 1,
//!   such as `1.0`, `10e-1`, `0.1e1`, but also `1.0000004` and `0.99999999`
//!   (see `float_is_one`).
//!
//! Every string in the file must hold bytes that MicroPython accepts as a
//! string (see `profile::chars`), or the file is not JSON. That includes field
//! names, unknown fields, values that a later field replaces, and strings too
//! long for their field.
//!
//! A float `v` is compared with 1 as the Tufty firmware compares it, which
//! differs from the unix port that the host tests of V1 run on. The badge
//! (rp2 port, `MICROPY_FLOAT_IMPL_FLOAT`, `MICROPY_OBJ_REPR_C`) parses with a
//! 32-bit mantissa, scales with single-precision `powf` from MicroPython's
//! `lib/libm`, and stores a float without its two lowest bits. The unix port
//! uses doubles, a 64-bit mantissa and boxed floats, so it reads `1.0000004`
//! as not 1 and `1.0000000000000001` as 1. Where the two differ, this module
//! follows the badge. It uses integers only.
//!
//! No heap, no `unsafe`, no floating point. The caller owns the scratch space,
//! which holds decoded strings, keys among them, and is erased after each
//! decode.

use core::hint::black_box;

use super::profile::{
    Builder, MAX_BYTES, MAX_NETWORKS, Malformed, NetworkProblem, PASSPHRASE_MAX, Record, SSID_MAX,
    VERSION, Value, chars,
};

/// The byte order mark that V1 skips.
const BOM: &[u8] = b"\xef\xbb\xbf";

/// Working memory for `decode`: decoded strings and the container stack. About
/// 2.3 KB; keep it in fixed storage, not on the stack.
pub struct Scratch {
    /// A decoded string starts at the offset of its first byte in the input.
    /// It never needs more bytes than its source, so strings never overlap.
    text: [u8; MAX_BYTES],
    /// One bit per open container below the current one: set for an object.
    kinds: [u8; MAX_BYTES / 8],
}

impl Scratch {
    pub const fn new() -> Self {
        Self {
            text: [0; MAX_BYTES],
            kinds: [0; MAX_BYTES / 8],
        }
    }

    /// Zero every byte. Best effort, as `profile`'s erase.
    fn erase(&mut self) {
        self.text.fill(0);
        self.kinds.fill(0);
        black_box(&*self);
    }
}

impl Default for Scratch {
    fn default() -> Self {
        Self::new()
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        self.erase();
    }
}

impl core::fmt::Debug for Scratch {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.write_str("Scratch(..)")
    }
}

/// Reads `data` as V1 reads the file. A file of more than `MAX_BYTES` bytes is
/// `TooLarge`, counting a byte order mark, which is then skipped.
pub fn decode(data: &[u8], scratch: &mut Scratch) -> Result<Record, Malformed> {
    let mut record = Record::empty();
    decode_into(data, scratch, &mut record)?;
    Ok(record)
}

/// `decode` into a record of the caller. It is empty after an error.
pub fn decode_into(
    data: &[u8],
    scratch: &mut Scratch,
    record: &mut Record,
) -> Result<(), Malformed> {
    record.clear();
    if data.len() > MAX_BYTES {
        return Err(Malformed::TooLarge);
    }
    let body = data.strip_prefix(BOM).unwrap_or(data);
    let result = match parse(body, scratch) {
        Some(doc) => doc.record(&scratch.text, record),
        None => Err(Malformed::NotJson),
    };
    scratch.erase();
    result
}

/// Longest output of `encode`. A string doubles at most its `"` and `\` bytes:
/// an SSID has no control character and a key only printable characters, whose
/// other bytes are copied. A key of overlong forms has up to 252 bytes.
pub const MAX_ENCODED: usize = {
    let ssid = 2 + 2 * SSID_MAX;
    let key = 2 + 4 * PASSPHRASE_MAX;
    let network = b"{\"ssid\": ".len() + ssid + b", \"key\": ".len() + key + b"}".len();
    b"{\"selected\": ".len()
        + ssid
        + b", \"networks\": [".len()
        + MAX_NETWORKS * network
        + (MAX_NETWORKS - 1) * b", ".len()
        + b"], \"v\": 1}".len()
};

const _: () = assert!(MAX_ENCODED <= MAX_BYTES);
const _: () = assert!(VERSION == 1);

/// Writes `record` as V1's `_encode` does, byte for byte: MicroPython's
/// `json.dumps` with its separators and its key order, which follows the hash
/// table (`selected`, `networks`, `v`; `ssid`, `key`). Returns the length.
/// `MAX_ENCODED` bounds it, so V1's "record larger than 2048 bytes" cannot
/// happen.
pub fn encode(record: &Record, out: &mut [u8; MAX_BYTES]) -> usize {
    let mut w = Writer { out, len: 0 };
    w.put(b"{\"selected\": ");
    match record.selected() {
        Some(network) => w.string(network.ssid().as_bytes()),
        None => w.put(b"null"),
    }
    w.put(b", \"networks\": [");
    for (index, network) in record.networks().enumerate() {
        if index > 0 {
            w.put(b", ");
        }
        w.put(b"{\"ssid\": ");
        w.string(network.ssid().as_bytes());
        w.put(b", \"key\": ");
        w.string(network.key().secret());
        w.put(b"}");
    }
    w.put(b"], \"v\": 1}");
    w.len
}

struct Writer<'a> {
    out: &'a mut [u8; MAX_BYTES],
    len: usize,
}

impl Writer<'_> {
    /// Bytes past `MAX_BYTES` are dropped; `MAX_ENCODED` shows none are.
    fn put(&mut self, bytes: &[u8]) {
        for &byte in bytes {
            if let Some(slot) = self.out.get_mut(self.len) {
                *slot = byte;
                self.len += 1;
            }
        }
    }

    /// MicroPython's `mp_str_print_json`, one byte at a time.
    fn string(&mut self, bytes: &[u8]) {
        const HEX: &[u8; 16] = b"0123456789abcdef";
        self.put(b"\"");
        for &byte in bytes {
            match byte {
                b'"' | b'\\' => self.put(&[b'\\', byte]),
                0x20.. => self.put(&[byte]),
                b'\n' => self.put(b"\\n"),
                b'\r' => self.put(b"\\r"),
                b'\t' => self.put(b"\\t"),
                _ => self.put(&[
                    b'\\',
                    b'u',
                    b'0',
                    b'0',
                    HEX[usize::from(byte >> 4)],
                    HEX[usize::from(byte & 0xf)],
                ]),
            }
        }
        self.put(b"\"");
    }
}

/// A decoded string: offset and length in `Scratch::text`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
struct Span {
    start: usize,
    len: usize,
}

/// A value just parsed.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Item {
    Null,
    Bool(bool),
    Number { one: bool },
    Text(Span),
    List,
    Object,
}

impl Item {
    /// Whether V1's `== 1` holds.
    fn is_one(self) -> bool {
        matches!(self, Self::Bool(true) | Self::Number { one: true })
    }

    fn slot(self) -> Slot {
        match self {
            Self::Null => Slot::Null,
            Self::Text(span) => Slot::Text(span),
            _ => Slot::Other,
        }
    }
}

/// What a field holds, as `profile::Value` without the borrow.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Slot {
    Missing,
    Null,
    Text(Span),
    Other,
}

impl Slot {
    fn value(self, text: &[u8]) -> Value<'_> {
        match self {
            Self::Missing => Value::Missing,
            Self::Null => Value::Null,
            Self::Text(span) => {
                Value::Text(text.get(span.start..span.start + span.len).unwrap_or(&[]))
            }
            Self::Other => Value::Other,
        }
    }
}

/// A field name, as far as the record cares.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Field {
    V,
    Selected,
    Networks,
    Ssid,
    Key,
    Other,
}

impl Field {
    fn of(item: Item, text: &[u8]) -> Self {
        let Item::Text(span) = item else {
            return Self::Other;
        };
        match text.get(span.start..span.start + span.len) {
            Some(b"v") => Self::V,
            Some(b"selected") => Self::Selected,
            Some(b"networks") => Self::Networks,
            Some(b"ssid") => Self::Ssid,
            Some(b"key") => Self::Key,
            _ => Self::Other,
        }
    }
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Entry {
    NotObject,
    Object {
        unknown: bool,
        ssid: Slot,
        key: Slot,
    },
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Networks {
    Missing,
    NotList,
    List,
}

/// What the parse found that the record needs. Only the last value of each
/// field counts.
struct Doc {
    root_is_object: bool,
    unknown: bool,
    one: bool,
    selected: Slot,
    networks: Networks,
    /// Entries of the last `networks` list, all counted, the first four kept.
    count: usize,
    entries: [Entry; MAX_NETWORKS],
    /// The open container at depth 1 is the latest `networks` list.
    in_list: bool,
    /// The open container at depth 2 is the object at `entries[entry]`.
    in_entry: bool,
    entry: usize,
}

impl Doc {
    const fn new() -> Self {
        Self {
            root_is_object: false,
            unknown: false,
            one: false,
            selected: Slot::Missing,
            networks: Networks::Missing,
            count: 0,
            entries: [Entry::NotObject; MAX_NETWORKS],
            in_list: false,
            in_entry: false,
            entry: 0,
        }
    }

    /// `item` stored under `field` in the object at `depth`.
    fn store(&mut self, depth: usize, field: Field, item: Item) {
        if depth == 0 {
            match field {
                Field::V => self.one = item.is_one(),
                Field::Selected => self.selected = item.slot(),
                Field::Networks if item == Item::List => {
                    self.networks = Networks::List;
                    self.count = 0;
                    self.in_list = true;
                }
                Field::Networks => self.networks = Networks::NotList,
                _ => self.unknown = true,
            }
        } else if depth == 2 && self.in_entry {
            if let Some(Entry::Object { unknown, ssid, key }) = self.entries.get_mut(self.entry) {
                match field {
                    Field::Ssid => *ssid = item.slot(),
                    Field::Key => *key = item.slot(),
                    _ => *unknown = true,
                }
            }
        }
    }

    /// `item` appended to the list at `depth`.
    fn append(&mut self, depth: usize, item: Item) {
        if depth != 1 || !self.in_list {
            return;
        }
        if let Some(entry) = self.entries.get_mut(self.count) {
            *entry = match item {
                Item::Object => {
                    self.in_entry = true;
                    self.entry = self.count;
                    Entry::Object {
                        unknown: false,
                        ssid: Slot::Missing,
                        key: Slot::Missing,
                    }
                }
                _ => Entry::NotObject,
            };
        }
        self.count += 1;
    }

    /// The container at `depth` closes.
    fn close(&mut self, depth: usize) {
        match depth {
            1 => self.in_list = false,
            2 => self.in_entry = false,
            _ => {}
        }
    }

    fn record(&self, text: &[u8], record: &mut Record) -> Result<(), Malformed> {
        if !self.root_is_object {
            return Err(Malformed::NotObject);
        }
        let mut builder = Builder::on(record);
        if self.unknown {
            builder.refuse(Malformed::UnknownField);
        }
        match self.networks {
            Networks::Missing => {}
            Networks::NotList => builder.refuse(Malformed::NetworksNotList),
            Networks::List => {
                if self.count > MAX_NETWORKS {
                    builder.refuse(Malformed::TooManyNetworks);
                }
                for entry in self.entries.iter().take(self.count) {
                    match *entry {
                        Entry::NotObject => builder.refuse_network(NetworkProblem::NotObject),
                        Entry::Object { unknown: true, .. } => {
                            builder.refuse_network(NetworkProblem::UnknownField);
                        }
                        Entry::Object { ssid, key, .. } => {
                            builder.network(ssid.value(text), key.value(text));
                        }
                    }
                }
            }
        }
        let version = if self.one { Some(VERSION) } else { None };
        builder.settle(version, self.selected.value(text))
    }
}

/// MicroPython's stream over a buffer: `cur` is 0 at the end, as for a NUL.
struct Reader<'a> {
    data: &'a [u8],
    /// Index of `cur` in `data`; `data.len()` once past the end.
    at: usize,
    next: usize,
    cur: u8,
}

impl<'a> Reader<'a> {
    fn new(data: &'a [u8]) -> Self {
        let mut reader = Self {
            data,
            at: 0,
            next: 0,
            cur: 0,
        };
        reader.advance();
        reader
    }

    /// `S_NEXT`.
    fn advance(&mut self) -> u8 {
        self.at = self.next;
        self.cur = self.data.get(self.next).copied().unwrap_or(0);
        if self.next < self.data.len() {
            self.next += 1;
        }
        self.cur
    }

    /// `S_END`.
    fn end(&self) -> bool {
        self.cur == 0
    }
}

/// The port of `mod_json_load`. `None` where V1 raises.
fn parse(data: &[u8], scratch: &mut Scratch) -> Option<Doc> {
    let mut r = Reader::new(data);
    let mut doc = Doc::new();
    // Containers below the current one, which is `top`.
    let mut depth = 0;
    let mut top: Option<bool> = None; // Some(true) for an object
    let mut key: Option<Field> = None;
    loop {
        if r.end() {
            return None;
        }
        let start = r.at;
        let cur = r.cur;
        r.advance();
        let item = match cur {
            b',' | b':' | b' ' | b'\t' | b'\n' | b'\r' => continue,
            b'n' => literal(&mut r, b"ull", Item::Null)?,
            b'f' => literal(&mut r, b"alse", Item::Bool(false))?,
            b't' => literal(&mut r, b"rue", Item::Bool(true))?,
            b'"' => Item::Text(string(&mut r, &mut scratch.text)?),
            b'-' | b'0'..=b'9' => {
                while matches!(r.cur, b'.' | b'e' | b'E' | b'+' | b'-' | b'0'..=b'9') {
                    r.advance();
                }
                let token = data.get(start..r.at)?;
                Item::Number {
                    one: number(token)?,
                }
            }
            b'[' => Item::List,
            b'{' => Item::Object,
            b'}' | b']' => {
                top?;
                if depth == 0 {
                    break;
                }
                doc.close(depth);
                depth -= 1;
                let bits = scratch.kinds.get(depth / 8)?;
                top = Some(bits >> (depth % 8) & 1 == 1);
                continue;
            }
            _ => return None,
        };
        let enter = matches!(item, Item::List | Item::Object);
        match top {
            None => {
                doc.root_is_object = item == Item::Object;
                top = Some(item == Item::Object);
                if !enter {
                    break;
                }
                continue;
            }
            Some(false) => doc.append(depth, item),
            Some(true) => match key.take() {
                None => {
                    if enter {
                        return None;
                    }
                    key = Some(Field::of(item, &scratch.text));
                }
                Some(field) => doc.store(depth, field, item),
            },
        }
        if enter {
            let bits = scratch.kinds.get_mut(depth / 8)?;
            let bit = 1 << (depth % 8);
            if top == Some(true) {
                *bits |= bit;
            } else {
                *bits &= !bit;
            }
            depth += 1;
            top = Some(item == Item::Object);
        }
    }
    // Trailing white space, as `unichar_isspace`.
    while matches!(r.cur, b'\t'..=b'\r' | b' ') {
        r.advance();
    }
    if !r.end() || depth != 0 {
        return None;
    }
    Some(doc)
}

/// The rest of `null`, `false` or `true`, compared as V1 does: it stops at the
/// first byte that differs.
fn literal(r: &mut Reader<'_>, rest: &[u8], item: Item) -> Option<Item> {
    let mut expected = rest.iter();
    if Some(&r.cur) != expected.next() {
        return None;
    }
    for &byte in expected {
        if r.advance() != byte {
            return None;
        }
    }
    r.advance();
    Some(item)
}

/// A string after its opening quote, decoded into `text` at the offset of its
/// first byte. `None` if it does not end or MicroPython refuses its bytes.
fn string(r: &mut Reader<'_>, text: &mut [u8]) -> Option<Span> {
    let start = r.at;
    let mut len = 0;
    let mut put = |text: &mut [u8], byte: u8| -> Option<()> {
        *text.get_mut(start + len)? = byte;
        len += 1;
        Some(())
    };
    while !r.end() && r.cur != b'"' {
        let mut c = r.cur;
        if c == b'\\' {
            c = r.advance();
            match c {
                b'b' => c = 0x08,
                b'f' => c = 0x0c,
                b'n' => c = b'\n',
                b'r' => c = b'\r',
                b't' => c = b'\t',
                b'u' => {
                    let mut num: u32 = 0;
                    for _ in 0..4 {
                        let mut digit = (r.advance() | 0x20).wrapping_sub(b'0');
                        if digit > 9 {
                            digit = digit.wrapping_sub(b'a' - (b'9' + 1));
                        }
                        num = num << 4 | u32::from(digit);
                    }
                    for byte in utf8(num).as_slice() {
                        put(text, *byte)?;
                    }
                    r.advance();
                    continue;
                }
                _ => {}
            }
        }
        put(text, c)?;
        r.advance();
    }
    if r.end() {
        return None;
    }
    r.advance();
    let span = Span { start, len };
    chars(text.get(start..start + len)?, |_| ())?;
    Some(span)
}

/// Up to four bytes.
struct Encoded {
    bytes: [u8; 4],
    len: usize,
}

impl Encoded {
    fn as_slice(&self) -> &[u8] {
        self.bytes.get(..self.len).unwrap_or(&[])
    }
}

/// `vstr_add_char`. `num` is below 0x100000 here, since each of the four
/// steps adds at most one byte, so the lead byte is at most 0xf3.
fn utf8(num: u32) -> Encoded {
    let low = |shift: u32| (num >> shift & 0x3f) as u8 | 0x80;
    let (bytes, len) = if num < 0x80 {
        ([num as u8, 0, 0, 0], 1)
    } else if num < 0x800 {
        ([(num >> 6) as u8 | 0xc0, low(0), 0, 0], 2)
    } else if num < 0x10000 {
        ([(num >> 12) as u8 | 0xe0, low(6), low(0), 0], 3)
    } else {
        ([(num >> 18) as u8 | 0xf0, low(12), low(6), low(0)], 4)
    };
    Encoded { bytes, len }
}

/// Mantissa limit of MicroPython's `mp_parse_float_internal` with the 32-bit
/// mantissa of single-precision builds (`MICROPY_FLOAT_FORMAT_IMPL_APPROX`).
/// Digits past it only move the exponent.
const MANTISSA_MAX: u32 = 0x1999_9998;
/// Where `mp_parse_float_internal` stops adding exponent digits.
const EXPONENT_STOP: i64 = (i32::MAX as i64 / 2 - 9) / 10;

/// A number token: `None` if MicroPython's `int` or `float` refuses it,
/// otherwise whether it equals 1.
fn number(token: &[u8]) -> Option<bool> {
    if !token.iter().any(|byte| matches!(byte, b'.' | b'e' | b'E')) {
        // `mp_parse_num_integer` in base 10: an optional sign, then digits.
        let (negative, digits) = match token.strip_prefix(b"-") {
            Some(digits) => (true, digits),
            None => (false, token),
        };
        if digits.is_empty() || !digits.iter().all(u8::is_ascii_digit) {
            return None;
        }
        let first = digits.iter().position(|&d| d != b'0');
        return Some(!negative && first.and_then(|i| digits.get(i..)) == Some(b"1"));
    }
    // `mp_parse_num_float` and `mp_parse_float_internal`.
    let (negative, body) = match token.strip_prefix(b"-") {
        Some(body) => (true, body),
        None => (false, token),
    };
    #[derive(PartialEq)]
    enum Part {
        Whole,
        Fraction,
        Exponent,
    }
    let mut part = Part::Whole;
    let mut mantissa: u32 = 0;
    let mut extra: i64 = 0;
    let mut exponent: i64 = 0;
    let mut exponent_negative = false;
    let mut zeros_whole: i64 = 0;
    let mut zeros_fraction: i64 = 0;
    let mut rest = body;
    while let Some((&byte, tail)) = rest.split_first() {
        rest = tail;
        match byte {
            b'0'..=b'9' if part == Part::Exponent => {
                if exponent < EXPONENT_STOP {
                    exponent = 10 * exponent + i64::from(byte - b'0');
                }
            }
            b'0'..=b'9' => {
                let digit = u32::from(byte - b'0');
                if digit == 0 || mantissa >= MANTISSA_MAX {
                    if part == Part::Whole {
                        zeros_whole += 1;
                    } else {
                        zeros_fraction += 1;
                    }
                } else {
                    // Deferred zeros first, as `accept_digit` takes them.
                    for _ in 0..zeros_whole {
                        mantissa = accept(mantissa, 0, &mut extra, true);
                    }
                    zeros_whole = 0;
                    for _ in 0..zeros_fraction {
                        mantissa = accept(mantissa, 0, &mut extra, false);
                    }
                    zeros_fraction = 0;
                    mantissa = accept(mantissa, digit, &mut extra, part == Part::Whole);
                }
            }
            b'.' if part == Part::Whole => part = Part::Fraction,
            b'e' | b'E' if part != Part::Exponent => {
                part = Part::Exponent;
                match rest.split_first() {
                    Some((b'+', tail)) => rest = tail,
                    Some((b'-', tail)) => {
                        rest = tail;
                        exponent_negative = true;
                    }
                    _ => {}
                }
                if rest.is_empty() {
                    return None;
                }
            }
            // An unknown byte ends the number, and nothing may follow it.
            _ => return None,
        }
    }
    if body.is_empty() {
        return None;
    }
    if exponent_negative {
        exponent = -exponent;
    }
    let exponent = exponent + extra + zeros_whole;
    Some(!negative && float_is_one(mantissa, exponent))
}

/// `(float)mantissa`, rounded to nearest even, as `significand * 2^exponent`.
fn to_single(mantissa: u32) -> (u64, i64) {
    let bits = 32 - mantissa.leading_zeros();
    if bits <= 24 {
        return (u64::from(mantissa), 0);
    }
    let shift = bits - 24;
    let mut significand = u64::from(mantissa >> shift);
    let rest = mantissa & ((1 << shift) - 1);
    let half = 1 << (shift - 1);
    if rest > half || (rest == half && significand & 1 == 1) {
        significand += 1;
    }
    if significand == 1 << 24 {
        return (1 << 23, i64::from(shift) + 1);
    }
    (significand, i64::from(shift))
}

/// Whether the badge's `mp_decimal_exp(mantissa, exponent)`, boxed as a
/// `MICROPY_OBJ_REPR_C` float, equals 1.
///
/// With `MICROPY_FLOAT_FORMAT_IMPL_APPROX` the badge converts the mantissa to
/// a float, adds `exponent` to its binary exponent, then divides by
/// `powf(5, -exponent)` for exponents from -10 to -1, where `powf` is exact,
/// or multiplies by `powf(5, exponent)` otherwise. Each step rounds to nearest
/// even. Boxing clears the two lowest bits of the float, so results from 1.0 up
/// to three units above it all read as 1.
///
/// A positive exponent gives at least 10. The mantissa is below 2^32, so an
/// exponent below -10 gives less than 0.43 whatever `powf` returns there, and
/// only the exact powers of 5 matter.
fn float_is_one(mantissa: u32, exponent: i64) -> bool {
    if mantissa == 0 || !(-10..=0).contains(&exponent) {
        return false;
    }
    if exponent == 0 {
        return mantissa == 1;
    }
    let (significand, scale) = to_single(mantissa);
    // The quotient significand * 2^(scale + exponent) / 5^-exponent rounds into
    // [1, 1 + 3 * 2^-23] when it lies in [1 - 2^-25, 1 + 7 * 2^-24). Neither
    // end is reachable: a quotient equal to either would need an odd
    // significand of 2^25 - 1 or 2^24 + 7, above 2^24. Scaled by 2^25 and the
    // divisor, with a shift from -14 to 33:
    let divisor = 5u64.pow((-exponent) as u32);
    let low = ((1u64 << 25) - 1) * divisor;
    let high = ((1u64 << 25) + 14) * divisor;
    let shift = scale + exponent + 25;
    let (value, low, high) = if shift >= 0 {
        (
            u128::from(significand) << shift,
            u128::from(low),
            u128::from(high),
        )
    } else {
        (
            u128::from(significand),
            u128::from(low) << -shift,
            u128::from(high) << -shift,
        )
    };
    low <= value && value < high
}

/// `accept_digit`.
fn accept(mantissa: u32, digit: u32, extra: &mut i64, whole: bool) -> u32 {
    if mantissa < MANTISSA_MAX {
        if !whole {
            *extra -= 1;
        }
        10 * mantissa + digit
    } else {
        if whole {
            *extra += 1;
        }
        mantissa
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::net::profile::Key;

    fn decode_new(data: &[u8]) -> Result<Record, Malformed> {
        decode(data, &mut Scratch::new())
    }

    fn reason(data: &[u8]) -> Option<Malformed> {
        decode_new(data).err()
    }

    /// The networks of a record as (ssid, key) pairs and the selected SSID.
    fn parts(record: &Record) -> (Vec<(Vec<u8>, Vec<u8>)>, Option<Vec<u8>>) {
        (
            record
                .networks()
                .map(|n| (n.ssid().as_bytes().to_vec(), n.key().secret().to_vec()))
                .collect(),
            record.selected().map(|n| n.ssid().as_bytes().to_vec()),
        )
    }

    fn ok(data: &[u8]) -> (Vec<(Vec<u8>, Vec<u8>)>, Option<Vec<u8>>) {
        parts(&decode_new(data).unwrap())
    }

    fn net(position: u8, problem: NetworkProblem) -> Option<Malformed> {
        Some(Malformed::Network { position, problem })
    }

    /// V1's `rec()` helper: `json.dumps` of a record, as `_encode` writes it.
    fn v1(selected: Option<&str>, networks: &[(&str, &str)]) -> Vec<u8> {
        let mut out = b"{\"selected\": ".to_vec();
        match selected {
            Some(s) => out.extend(format!("\"{s}\"").bytes()),
            None => out.extend(b"null"),
        }
        out.extend(b", \"networks\": [");
        let items: Vec<String> = networks
            .iter()
            .map(|(s, k)| format!("{{\"ssid\": \"{s}\", \"key\": \"{k}\"}}"))
            .collect();
        out.extend(items.join(", ").bytes());
        out.extend(b"], \"v\": 1}");
        out
    }

    const NET_A: (&str, &str) = ("Synthetic-A", "passphrase-a");
    const NET_B: (&str, &str) = ("Synthetic-B", "");

    fn owned(pairs: &[(&str, &str)]) -> Vec<(Vec<u8>, Vec<u8>)> {
        pairs
            .iter()
            .map(|(s, k)| (s.as_bytes().to_vec(), k.as_bytes().to_vec()))
            .collect()
    }

    /// V1 `wifi_storage` MALFORMED table, every row.
    #[test]
    fn v1_malformed_table() {
        let too_many: Vec<(String, &str)> = (0..5).map(|i| (format!("n{i}"), "")).collect();
        let too_many: Vec<(&str, &str)> = too_many.iter().map(|(s, k)| (s.as_str(), *k)).collect();
        let mut oversized = vec![b' '; 2100];
        oversized.extend(b"{}");
        let cases: [(&str, Vec<u8>, Option<Malformed>); 12] = [
            ("not JSON", b"{\"v\": 1, \"networks\": [".to_vec(), Some(Malformed::NotJson)),
            ("not an object", b"[1, 2]".to_vec(), Some(Malformed::NotObject)),
            (
                "version 2",
                b"{\"v\": 2, \"selected\": null, \"networks\": []}".to_vec(),
                Some(Malformed::Version),
            ),
            (
                "unknown field",
                b"{\"v\": 1, \"selected\": null, \"networks\": [{\"ssid\": \"x\", \"password\": \"y\"}]}"
                    .to_vec(),
                net(1, NetworkProblem::UnknownField),
            ),
            ("bad key", v1(None, &[(NET_A.0, "short")]), net(1, NetworkProblem::KeyForm)),
            (
                "bad ssid",
                v1(None, &[(&"x".repeat(40), "")]),
                net(1, NetworkProblem::SsidLength),
            ),
            (
                "selected missing",
                v1(Some(NET_B.0), &[NET_A]),
                Some(Malformed::Selection),
            ),
            ("duplicate", v1(None, &[NET_A, NET_A]), net(2, NetworkProblem::Repeated)),
            ("too many", v1(None, &too_many), Some(Malformed::TooManyNetworks)),
            ("oversized", oversized, Some(Malformed::TooLarge)),
            ("empty", Vec::new(), Some(Malformed::NotJson)),
            (
                "top-level typo",
                b"{\"v\": 1, \"selcted\": null, \"networks\": []}".to_vec(),
                Some(Malformed::UnknownField),
            ),
        ];
        for (name, data, expected) in cases {
            assert_eq!(reason(&data), expected, "{name}");
        }
    }

    /// V1 case "remount: the host's edit (BOM, CRLF, upper-case name) loads".
    #[test]
    fn host_edit_with_bom_and_crlf() {
        let data = format!(
            "\u{feff}{{\r\n  \"v\": 1,\r\n  \"selected\": \"{b}\",\r\n  \"networks\": [\r\n    \
             {{\"ssid\": \"{a}\", \"key\": \"{ak}\"}},\r\n    {{\"ssid\": \"{b}\", \"key\": \"{bk}\"}}\r\n  ]\r\n}}\r\n",
            a = NET_A.0,
            ak = NET_A.1,
            b = NET_B.0,
            bk = NET_B.1
        );
        assert!(data.as_bytes().starts_with(BOM));
        assert_eq!(
            ok(data.as_bytes()),
            (owned(&[NET_A, NET_B]), Some(NET_B.0.as_bytes().to_vec()))
        );
        // Only one mark is skipped, and only at the start.
        let twice = [BOM, data.as_bytes()].concat();
        assert_eq!(reason(&twice), Some(Malformed::NotJson));
        let inside = format!(" {data}");
        assert_eq!(reason(inside.as_bytes()), Some(Malformed::NotJson));
    }

    #[test]
    fn size_limit_counts_the_bom() {
        let body = v1(None, &[NET_A]);
        for (total, expected) in [
            (2047, None),
            (2048, None),
            (2049, Some(Malformed::TooLarge)),
        ] {
            let mut data = body.clone();
            data.resize(total, b' ');
            assert_eq!(data.len(), total);
            assert_eq!(reason(&data), expected, "{total} bytes");
            let mut marked = BOM.to_vec();
            marked.extend(&body);
            marked.resize(total, b' ');
            assert_eq!(reason(&marked), expected, "{total} bytes with a mark");
        }
        assert_eq!(reason(&[b' '; 10_000]), Some(Malformed::TooLarge));
    }

    #[test]
    fn v_is_one_as_v1_compares_it() {
        for v in [
            "1",
            "true",
            "1.0",
            "1.",
            "01",
            "0001",
            "1e0",
            "1E0",
            "1e+0",
            "1e-0",
            "10e-1",
            "0.1e1",
            "100e-2",
            "1.000",
            "0.01e2",
            "1.00000000000000000000001",
            "1.e0",
            "1e0000000000000000000000000",
            // Not 1, but 1 on the badge (pinned MicroPython, single precision,
            // `lib/libm` powf, two bits dropped by the object representation).
            "1.0000001",
            "1.0000003",
            "1.0000004",
            "1.00000035",
            "1.00000036",
            "1.00000001",
            "0.99999996",
            "0.99999997",
            "0.99999999",
            "0.99999999999999999999",
            "1.0000000000000001",
            "100000004e-8",
            "999999970e-9",
            "1000000000000000000000e-21",
            "0.000000000000000000000000000000000000001e39",
        ] {
            let data = format!("{{\"v\": {v}}}");
            assert!(decode_new(data.as_bytes()).is_ok(), "{v}");
        }
        for v in [
            "2",
            "0",
            "-1",
            "-1.0",
            "false",
            "null",
            "\"1\"",
            "[1]",
            "{}",
            "1.1",
            "0.9",
            "11e-1",
            "1e1",
            "0",
            "-0",
            "0.0",
            "1.0000005",
            "0.9999999",
            "0.99999994",
            "123456789e-8",
            "5e-1",
            "0.2e1",
            "1e-65",
            "1e-100",
            "-e5",
            "-.",
        ] {
            let data = format!("{{\"v\": {v}}}");
            assert_eq!(reason(data.as_bytes()), Some(Malformed::Version), "{v}");
        }
        assert_eq!(reason(b"{}"), Some(Malformed::Version));
    }

    /// The steps of the badge's conversion, checked against values from the
    /// badge-precision interpreter.
    #[test]
    fn float_matches_badge_conversion() {
        // `(float)u32` rounds to nearest even.
        assert_eq!(to_single(1), (1, 0));
        assert_eq!(to_single((1 << 24) - 1), ((1 << 24) - 1, 0));
        assert_eq!(to_single((1 << 24) + 1), (1 << 23, 1));
        assert_eq!(to_single((1 << 24) + 3), ((1 << 23) + 2, 1));
        assert_eq!(to_single((1 << 25) + 2), (1 << 23, 2));
        assert_eq!(to_single((1 << 25) + 6), ((1 << 23) + 2, 2));
        assert_eq!(to_single(u32::MAX), (1 << 23, 9));
        // Mantissa 10^9, exponent -9: the division path, exactly 1.
        assert!(float_is_one(1_000_000_000, -9));
        assert!(float_is_one(100_000_000, -8));
        // The largest mantissa with an exponent of -10 is below 1.
        assert!(!float_is_one(u32::MAX, -10));
        assert!(!float_is_one(u32::MAX, -11));
        assert!(float_is_one(1, 0));
        assert!(!float_is_one(2, 0));
        assert!(!float_is_one(1, 1));
        assert!(!float_is_one(0, 0));
        // The edges of the boxing window, from the interpreter.
        assert!(float_is_one(100_000_036, -8));
        assert!(!float_is_one(100_000_050, -8));
        assert!(float_is_one(99_999_996, -8));
        assert!(!float_is_one(99_999_994, -8));
        assert!(!float_is_one(1, -65));
    }

    #[test]
    fn numbers_follow_micropython() {
        // Valid numbers anywhere: the version check sees a wrong value.
        for n in [
            "-0", "1.", "-.", "-e5", "1.e3", "1e5", "1e-5", "1E+5", "-.5", "0.", "007",
        ] {
            let data = format!("{{\"v\": 1, \"x\": {n}}}");
            assert_eq!(
                reason(data.as_bytes()),
                Some(Malformed::UnknownField),
                "{n}"
            );
        }
        // Tokens MicroPython refuses.
        for n in [
            "-", "1-2", "1+", "1e", "1E", "1e+", "1e-", "1.2.3", "1e5e3", "1e5.0", "1e+-5", "--1",
            "-+1", "1.5-", "-E", "1ee5", "1e.5",
        ] {
            let data = format!("{{\"v\": 1, \"x\": {n}}}");
            assert_eq!(reason(data.as_bytes()), Some(Malformed::NotJson), "{n}");
        }
        assert_eq!(number(b"9999999999999999999999999"), Some(false));
        assert_eq!(number(b"1"), Some(true));
    }

    #[test]
    fn duplicate_fields_last_wins() {
        let data = b"{\"v\": 2, \"v\": 1, \"selected\": \"x\", \"selected\": null, \
            \"networks\": 5, \"networks\": [{\"ssid\": \"a\", \"key\": 1, \"key\": \"\"}]}";
        assert_eq!(ok(data), (owned(&[("a", "")]), None));
        assert_eq!(
            reason(b"{\"v\": 1, \"v\": 2}"),
            Some(Malformed::Version),
            "a later wrong value replaces a right one"
        );
        // A replaced `networks` list does not count, nor do its entries.
        let data = b"{\"v\": 1, \"networks\": [1, 2, 3, 4, 5], \"networks\": [{\"ssid\": \"a\"}]}";
        assert_eq!(ok(data), (owned(&[("a", "")]), None));
        let data = b"{\"v\": 1, \"networks\": [{\"ssid\": \"a\"}], \"networks\": {}}";
        assert_eq!(reason(data), Some(Malformed::NetworksNotList));
        // Lists and objects elsewhere at the same depths are not entries.
        let data = b"{\"networks\": [{\"ssid\": \"a\"}], \"v\": [1, 2, 3, 4, 5], \"v\": 1}";
        assert_eq!(ok(data), (owned(&[("a", "")]), None));
        let data = b"{\"networks\": [{\"ssid\": \"a\"}], \"v\": [{\"x\": 1}], \"v\": 1}";
        assert_eq!(ok(data), (owned(&[("a", "")]), None));
        // A replaced SSID in an entry.
        let data =
            b"{\"v\": 1, \"networks\": [{\"ssid\": \"a\", \"ssid\": \"b\"}], \"selected\": \"b\"}";
        assert_eq!(ok(data), (owned(&[("b", "")]), Some(b"b".to_vec())));
    }

    #[test]
    fn escapes_follow_micropython() {
        let cases: [(&[u8], &[u8]); 10] = [
            (b"\\\"\\\\\\/", b"\"\\/"),
            (b"\\b\\f\\n\\r\\t", b"\x08\x0c\n\r\t"),
            (b"\\x\\q\\ ", b"xq "),
            (b"\\u0041", b"A"),
            (b"\\u00e9", b"\xc3\xa9"),
            (b"\\u20AC", b"\xe2\x82\xac"),
            (b"\\ud800", b"\xed\xa0\x80"),
            // Not hex: V1's conversion with wrapping bytes.
            (b"\\u12g4", b"\xe1\x8c\x84"),
            (b"\\u0 41", b"\xec\xa5\x81"),
            (b"\\uzzzz", b"\xf0\xa3\x8c\xb3"),
        ];
        for (escaped, decoded) in cases {
            let mut source = b"\"".to_vec();
            source.extend(escaped);
            source.extend(b"\"");
            let mut scratch = Scratch::new();
            let mut r = Reader::new(&source);
            r.advance();
            let span = string(&mut r, &mut scratch.text).unwrap();
            assert_eq!(&scratch.text[span.start..span.start + span.len], decoded);
            assert!(r.end());
        }
        // Raw control bytes are allowed in a string.
        let data = b"{\"v\": 1, \"networks\": [{\"ssid\": \"a\x01b\"}]}";
        assert_eq!(reason(data), net(1, NetworkProblem::SsidControl));
        // `\u` escapes in a field name and an SSID.
        let data = b"{\"\\u0076\": 1, \"networks\": [{\"\\u0073sid\": \"\\u0041\"}]}";
        assert_eq!(ok(data), (owned(&[("A", "")]), None));
    }

    /// The finding on #105: a string MicroPython refuses makes the file not JSON
    /// wherever it is. F8 80 80 80 is the four-byte case that N16's tests miss.
    #[test]
    fn invalid_string_bytes_are_not_json() {
        let bad: [&[u8]; 9] = [
            b"\x80",
            b"a\xc3",
            b"\xe2\x82",
            b"\xc3a",
            b"\xf8\x80\x80\x80",
            b"\xf8\x80\x80\x80\x80",
            b"\xfc\x80\x80\x80\x80\x80",
            b"\xff",
            b"\xf0\x80\x80",
        ];
        for bytes in bad {
            let s = |text: &str| -> Vec<u8> {
                let mut out = Vec::new();
                for part in text.split('@') {
                    if !out.is_empty() {
                        out.extend(bytes);
                    }
                    out.extend(part.as_bytes());
                }
                out
            };
            for template in [
                "{\"v\": 1, \"networks\": [{\"ssid\": \"@\"}]}",
                "{\"v\": 1, \"networks\": [{\"ssid\": \"a\", \"key\": \"@xxxxxxxx\"}]}",
                "{\"v\": 1, \"selected\": \"@\", \"networks\": [{\"ssid\": \"a\"}]}",
                "{\"v\": 1, \"@\": 1}",
                "{\"v\": 1, \"networks\": [{\"@\": 1}]}",
                "{\"v\": 1, \"networks\": [{\"ssid\": \"@\", \"ssid\": \"a\"}]}",
                "{\"v\": 1, \"selected\": \"@\", \"selected\": null}",
                "{\"v\": 1, \"networks\": [{\"ssid\": \"@xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx\"}]}",
                "{\"v\": 2, \"x\": [\"@\"]}",
                "[\"@\"]",
                "\"@\"",
                "{\"v\": 1, \"networks\": [{\"ssid\": \"a\"}, {\"ssid\": \"a\"}, 1, 2, 3, \"@\"]}",
            ] {
                assert_eq!(reason(&s(template)), Some(Malformed::NotJson), "{template}");
            }
        }
        // An escape cannot produce such bytes: `\u` always writes whole forms.
        let data = b"{\"v\": 1, \"networks\": [{\"ssid\": \"\\u00ff\"}]}";
        assert!(decode_new(data).is_ok());
        // Valid lax forms pass: lone surrogate, overlong, above U+10FFFF.
        for good in [
            &b"\xed\xa0\x80"[..],
            b"\xc1\x81",
            b"\xf5\x80\x80\x80",
            b"\xf7\xbf\xbf\xbf",
        ] {
            let mut data = b"{\"v\": 1, \"networks\": [{\"ssid\": \"".to_vec();
            data.extend(good);
            data.extend(b"\"}]}");
            assert!(decode_new(&data).is_ok(), "{good:x?}");
        }
    }

    #[test]
    fn separators_and_brackets_are_lax() {
        let expected = (owned(&[("a", "")]), Some(b"a".to_vec()));
        for data in [
            &b"{\"v\" 1 \"selected\" \"a\" \"networks\" [{\"ssid\" \"a\"}]}"[..],
            b"{,,\"v\"::1,,\"selected\",\"a\",\"networks\":[,{\"ssid\":,\"a\",},]}",
            b"{\"v\": 1, \"selected\": \"a\", \"networks\": [{\"ssid\": \"a\"]]}",
            b"{\"v\": 1, \"selected\": \"a\", \"networks\": [{\"ssid\": \"a\"}}]",
            b"\t\n\r {\"v\":1,\"selected\":\"a\",\"networks\":[{\"ssid\":\"a\"}]} \t\n\r\x0b\x0c",
        ] {
            assert_eq!(ok(data), expected, "{}", String::from_utf8_lossy(data));
        }
        // Not white space before or inside the value.
        assert_eq!(reason(b"\x0b{\"v\": 1}"), Some(Malformed::NotJson));
        assert_eq!(reason(b"{\"v\":\x0c1}"), Some(Malformed::NotJson));
        // One value only.
        for data in [
            &b"{\"v\": 1}}"[..],
            b"{\"v\": 1} {}",
            b"{\"v\": 1} x",
            b"}",
            b"]",
            b" ",
        ] {
            assert_eq!(reason(data), Some(Malformed::NotJson));
        }
    }

    #[test]
    fn pending_key_rules() {
        // A key without a value is dropped, even an unknown one.
        assert!(decode_new(b"{\"v\": 1, \"other\"}").is_ok());
        // It names the next value stored in any object: here `v` in the root.
        assert!(decode_new(b"{\"v\": [{\"v\"}], 1}").is_ok());
        assert_eq!(reason(b"{\"v\": [{\"v\"}]}"), Some(Malformed::Version));
        // And here `ssid` in an entry, from a dangling name in an earlier entry.
        let data = b"{\"v\": 1, \"networks\": [{\"ssid\": \"a\", \"ssid\"}, {\"b\"}]}";
        assert_eq!(ok(data), (owned(&[("a", ""), ("b", "")]), None));
        // Non-string keys are unknown fields.
        for data in [
            &b"{\"v\": 1, 1: 2}"[..],
            b"{\"v\": 1, null: 2}",
            b"{\"v\": 1, true: 2}",
        ] {
            assert_eq!(reason(data), Some(Malformed::UnknownField));
        }
        // An object or a list as a key is not JSON.
        assert_eq!(reason(b"{\"v\": 1, {}: 2}"), Some(Malformed::NotJson));
        assert_eq!(reason(b"{\"v\": 1, []: 2}"), Some(Malformed::NotJson));
    }

    #[test]
    fn nul_ends_the_input() {
        assert!(decode_new(b"{\"v\": 1}\0garbage").is_ok());
        assert!(decode_new(b"{\"v\": 1} \0}}").is_ok());
        assert_eq!(reason(b"{\"v\": 1\0}"), Some(Malformed::NotJson));
        assert_eq!(reason(b"\0{\"v\": 1}"), Some(Malformed::NotJson));
        // An escape consumes a NUL as data.
        let data = b"{\"v\": 1, \"networks\": [{\"ssid\": \"a\\\0b\"}]}";
        assert_eq!(reason(data), net(1, NetworkProblem::SsidControl));
        let data = b"{\"v\": 1, \"networks\": [{\"ssid\": \"\\u0\00041\"}]}";
        assert!(decode_new(data).is_ok());
        // An escape at the end reads zeros, and the string does not end.
        for data in [&b"\"\\"[..], b"\"\\u", b"\"\\u00", b"\"\\u0041"] {
            assert_eq!(reason(data), Some(Malformed::NotJson));
        }
    }

    #[test]
    fn literals_and_structure() {
        for data in [
            &b"{\"v\": nul}"[..],
            b"{\"v\": tru}",
            b"{\"v\": fals}",
            b"{\"v\": nulll}",
            b"{\"v\": x}",
        ] {
            assert_eq!(reason(data), Some(Malformed::NotJson));
        }
        for data in [
            &b"1"[..],
            b"\"x\"",
            b"null",
            b"true",
            b"[]",
            b"[{\"v\": 1}]",
        ] {
            assert_eq!(reason(data), Some(Malformed::NotObject));
        }
        assert_eq!(
            reason(b"{\"v\": 1, \"networks\": null}"),
            Some(Malformed::NetworksNotList)
        );
        assert_eq!(
            reason(b"{\"v\": 1, \"networks\": \"\"}"),
            Some(Malformed::NetworksNotList)
        );
        assert!(decode_new(b"{\"v\": 1, \"selected\": null, \"networks\": []}").is_ok());
        // Entries that are not objects, and wrong types in entries.
        let data = b"{\"v\": 1, \"networks\": [[{\"ssid\": \"a\"}]]}";
        assert_eq!(reason(data), net(1, NetworkProblem::NotObject));
        for (field, problem) in [
            ("\"ssid\": 1", NetworkProblem::SsidNotString),
            ("\"ssid\": null", NetworkProblem::SsidNotString),
            ("\"ssid\": {}", NetworkProblem::SsidNotString),
            ("\"key\": \"\"", NetworkProblem::SsidNotString),
            (
                "\"ssid\": \"a\", \"key\": null",
                NetworkProblem::KeyNotString,
            ),
            ("\"ssid\": \"a\", \"key\": []", NetworkProblem::KeyNotString),
            (
                "\"ssid\": \"a\", \"key\": false",
                NetworkProblem::KeyNotString,
            ),
        ] {
            let data = format!("{{\"v\": 1, \"networks\": [{{{field}}}]}}");
            assert_eq!(reason(data.as_bytes()), net(1, problem), "{field}");
        }
        // `selected` of another type names no network.
        assert_eq!(
            reason(b"{\"v\": 1, \"selected\": 1, \"networks\": [{\"ssid\": \"a\"}]}"),
            Some(Malformed::Selection)
        );
        // Deep nesting inside an unknown value is still parsed.
        let mut deep = b"{\"v\": 1, \"networks\": [{\"ssid\": \"a\", \"key\": ".to_vec();
        deep.extend([b'['; 900]);
        deep.extend([b']'; 900]);
        deep.extend(b"}]}");
        assert_eq!(reason(&deep), net(1, NetworkProblem::KeyNotString));
        let mut deep = vec![b'['; 1024];
        deep.extend([b']'; 1024]);
        assert_eq!(reason(&deep), Some(Malformed::NotObject));
        deep.pop();
        assert_eq!(reason(&deep), Some(Malformed::NotJson));
    }

    #[test]
    fn first_v1_reason_wins() {
        let cases: [(&[u8], Option<Malformed>); 6] = [
            (b"{\"x\": 1, \"v\": 2, \"networks\": 3}", Some(Malformed::UnknownField)),
            (b"{\"v\": 2, \"networks\": 3}", Some(Malformed::Version)),
            (b"{\"v\": 1, \"networks\": 3, \"selected\": \"q\"}", Some(Malformed::NetworksNotList)),
            (
                b"{\"v\": 1, \"networks\": [1, 2, 3, 4, 5], \"selected\": \"q\"}",
                Some(Malformed::TooManyNetworks),
            ),
            (
                b"{\"v\": 1, \"networks\": [{\"ssid\": \"a\"}, 1, {\"x\": 1}], \"selected\": \"q\"}",
                net(2, NetworkProblem::NotObject),
            ),
            (
                b"{\"v\": 1, \"networks\": [{\"ssid\": \"a\", \"x\": 1, \"key\": \"short\"}]}",
                net(1, NetworkProblem::UnknownField),
            ),
        ];
        for (data, expected) in cases {
            assert_eq!(reason(data), expected, "{}", String::from_utf8_lossy(data));
        }
        // Exactly four networks is fine.
        let four = v1(None, &[("a", ""), ("b", ""), ("c", ""), ("d", "")]);
        assert_eq!(ok(&four).0.len(), 4);
    }

    fn record(selected: Option<usize>, networks: &[(&[u8], &[u8])]) -> Record {
        let mut builder = Builder::new();
        for (ssid, key) in networks {
            builder.network(Value::Text(ssid), Value::Text(key));
        }
        let selected = match selected {
            Some(i) => Value::Text(networks[i].0),
            None => Value::Null,
        };
        builder.finish(Some(VERSION), selected).unwrap()
    }

    #[test]
    fn encode_matches_v1_bytes() {
        let mut out = [0; MAX_BYTES];
        let empty = Record::empty();
        let n = encode(&empty, &mut out);
        assert_eq!(
            &out[..n],
            b"{\"selected\": null, \"networks\": [], \"v\": 1}"
        );
        let r = record(
            Some(1),
            &[
                (NET_A.0.as_bytes(), NET_A.1.as_bytes()),
                (NET_B.0.as_bytes(), b""),
            ],
        );
        let n = encode(&r, &mut out);
        assert_eq!(&out[..n], v1(Some(NET_B.0), &[NET_A, NET_B]).as_slice());
        // Escapes as `mp_str_print_json`, byte by byte.
        let r = record(
            None,
            &[(b"a\"b\\c\xc3\xa9\xed\xa0\x80", b"k\"\\\xc1\x81xxxxx")],
        );
        let n = encode(&r, &mut out);
        assert_eq!(
            &out[..n],
            &b"{\"selected\": null, \"networks\": [{\"ssid\": \"a\\\"b\\\\c\xc3\xa9\xed\xa0\x80\", \
                \"key\": \"k\\\"\\\\\xc1\x81xxxxx\"}], \"v\": 1}"[..]
        );
        let mut w = Writer {
            out: &mut out,
            len: 0,
        };
        w.string(b"\x00\x01\x08\t\n\x0b\x0c\r\x1f \x7f\x80");
        let n = w.len;
        assert_eq!(
            &out[..n],
            &b"\"\\u0000\\u0001\\u0008\\t\\n\\u000b\\u000c\\r\\u001f \x7f\x80\""[..]
        );
    }

    #[test]
    fn encode_worst_case_fits() {
        let ssids: Vec<Vec<u8>> = (0..4u8)
            .map(|i| {
                let mut s = vec![b'"'; SSID_MAX];
                s[0] = b'a' + i;
                s
            })
            .collect();
        // 63 characters, each the four-byte overlong form of a quote.
        let key: Vec<u8> = (0..PASSPHRASE_MAX)
            .flat_map(|_| [0xf0, 0x80, 0x80, 0xa2])
            .collect();
        assert!(Key::new(&key).is_ok());
        let networks: Vec<(&[u8], &[u8])> = ssids
            .iter()
            .map(|s| (s.as_slice(), key.as_slice()))
            .collect();
        let r = record(Some(0), &networks);
        let mut out = [0; MAX_BYTES];
        let n = encode(&r, &mut out);
        // Five SSIDs (the selection is one) each have one byte that is not doubled.
        assert_eq!(n, MAX_ENCODED - 5);
        assert_eq!(parts(&decode_new(&out[..n]).unwrap()), parts(&r));
    }

    #[test]
    fn round_trip() {
        let psk = [b'a'; 64];
        let records = [
            Record::empty(),
            record(None, &[(b"open", b"")]),
            record(Some(0), &[(b"x", b"12345678")]),
            record(
                Some(3),
                &[
                    (b"a", &psk),
                    (b"b\"c", b"pass\\word"),
                    (b"\xc3\xa9", b"~~~~~~~~"),
                    (b"d", b""),
                ],
            ),
            record(
                Some(0),
                &[(b"\xed\xa0\x80\xf5\x80\x80\x80", b"\xc1\x81bcdefgh")],
            ),
        ];
        let mut out = [0; MAX_BYTES];
        let mut again = [0; MAX_BYTES];
        let mut scratch = Scratch::new();
        for r in &records {
            let n = encode(r, &mut out);
            let back = decode(&out[..n], &mut scratch).unwrap();
            assert_eq!(parts(&back), parts(r));
            let m = encode(&back, &mut again);
            assert_eq!(out[..n], again[..m]);
        }
    }

    #[test]
    fn scratch_is_erased() {
        let mut scratch = Scratch::new();
        decode(&v1(None, &[NET_A]), &mut scratch).unwrap();
        assert!(scratch.text.iter().all(|&b| b == 0));
        assert!(scratch.kinds.iter().all(|&b| b == 0));
        let _ = decode(b"{\"v\": 1, \"x\": [[[{\"k\": \"secret-ish\"", &mut scratch);
        assert!(scratch.text.iter().all(|&b| b == 0));
        assert_eq!(format!("{scratch:?}"), "Scratch(..)");
    }

    /// Each input byte at a time: every prefix of a valid file is refused
    /// (V1 reads the whole file, so a short read is a malformed file).
    #[test]
    fn every_prefix_is_refused() {
        let data = v1(Some(NET_A.0), &[NET_A, NET_B]);
        for end in 0..data.len() {
            let result = decode_new(&data[..end]);
            assert!(result.is_err(), "prefix of {end} bytes");
        }
        assert!(decode_new(&data).is_ok());
    }

    #[test]
    fn utf8_matches_vstr_add_char() {
        assert_eq!(utf8(0x41).as_slice(), b"A");
        assert_eq!(utf8(0x7f).as_slice(), b"\x7f");
        assert_eq!(utf8(0x80).as_slice(), b"\xc2\x80");
        assert_eq!(utf8(0x7ff).as_slice(), b"\xdf\xbf");
        assert_eq!(utf8(0x800).as_slice(), b"\xe0\xa0\x80");
        assert_eq!(utf8(0xffff).as_slice(), b"\xef\xbf\xbf");
        assert_eq!(utf8(0x10000).as_slice(), b"\xf0\x90\x80\x80");
        assert_eq!(utf8(0xfffff).as_slice(), b"\xf3\xbf\xbf\xbf");
    }
}
