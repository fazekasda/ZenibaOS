//! The bytes of a value in a request or a reply: V1's encoding
//! (`docs/ipc.md`, "Values"), with `bytes` and handles added.
//!
//! A value is one tag byte and its contents. All numbers are little endian.
//!
//! | Tag | Value | Contents |
//! | ---: | --- | --- |
//! | 0, 1, 2 | `None`, `False`, `True` | none |
//! | 3 | `int` | 8 bytes, two's complement |
//! | 4 | `float` | 8 bytes, IEEE double |
//! | 5 | `str` | 2 bytes of length, UTF-8 |
//! | 6 | `list` | 2 bytes of count, the items |
//! | 7 | `dict` | 2 bytes of count, then per entry 2 bytes of key length, the key in UTF-8 and the value |
//! | 8 | `bytes` | 2 bytes of length, the bytes |
//! | 9 | handle of a shared buffer or stream | [`HANDLE`] bytes |
//!
//! [`Writer`] and [`Reader`] take one [`Item`] at a time and keep the open
//! containers in a fixed array, so neither recurses. A container is its
//! [`Item::List`] or [`Item::Dict`], then its contents, then [`Item::End`].
//! What the reader returns can be written again as it is. Neither detects a
//! list that contains itself, which ends as [`CodecError::TooDeep`].

/// Containers inside one another, counting the outermost.
pub const DEPTH: usize = 8;
/// Bytes of a handle. The shared pool says what they mean.
pub const HANDLE: usize = 12;

const NONE: u8 = 0;
const FALSE: u8 = 1;
const TRUE: u8 = 2;
const INT: u8 = 3;
const FLOAT: u8 = 4;
const STR: u8 = 5;
const LIST: u8 = 6;
const DICT: u8 = 7;
const BYTES: u8 = 8;
const HANDLE_TAG: u8 = 9;

/// One step through a value.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Item<'a> {
    None,
    Bool(bool),
    Int(i64),
    Float(f64),
    Str(&'a str),
    Bytes(&'a [u8]),
    /// Knowing these bytes gives no right. The holder of the object checks.
    Handle([u8; HANDLE]),
    /// The number of items.
    List(u16),
    /// The number of entries, each a [`Item::Key`] and a value.
    Dict(u16),
    Key(&'a str),
    /// The container is complete.
    End,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CodecError {
    /// The message does not fit the buffer, or a length does not fit 16 bits.
    TooLong,
    /// More than [`DEPTH`] containers inside one another.
    TooDeep,
    /// The bytes are not one value, or the items do not form one.
    Malformed,
}

/// What may come next.
enum Expect {
    Value,
    Key,
    End,
    Nothing,
}

#[derive(Clone, Copy)]
struct Level {
    /// Items or entries still to come.
    remaining: u16,
    dict: bool,
    /// The key of the next entry has passed.
    keyed: bool,
}

/// The containers that are open.
#[derive(Clone, Copy)]
struct Nesting {
    levels: [Level; DEPTH],
    open: usize,
    /// The outermost value has begun.
    begun: bool,
}

impl Nesting {
    const fn new() -> Self {
        let level = Level {
            remaining: 0,
            dict: false,
            keyed: false,
        };
        Self {
            levels: [level; DEPTH],
            open: 0,
            begun: false,
        }
    }

    fn top(&mut self) -> Option<&mut Level> {
        let index = self.open.checked_sub(1)?;
        self.levels.get_mut(index)
    }

    fn expect(&mut self) -> Expect {
        let begun = self.begun;
        match self.top() {
            None if begun => Expect::Nothing,
            None => Expect::Value,
            Some(level) if level.remaining == 0 => Expect::End,
            Some(level) if level.dict && !level.keyed => Expect::Key,
            Some(_) => Expect::Value,
        }
    }

    fn key(&mut self) {
        if let Some(level) = self.top() {
            level.keyed = true;
        }
    }

    fn value(&mut self) {
        self.begun = true;
        if let Some(level) = self.top() {
            level.remaining = level.remaining.saturating_sub(1);
            level.keyed = false;
        }
    }

    /// The value that just came is a container.
    fn enter(&mut self, count: u16, dict: bool) -> Result<(), CodecError> {
        let level = self.levels.get_mut(self.open).ok_or(CodecError::TooDeep)?;
        *level = Level {
            remaining: count,
            dict,
            keyed: false,
        };
        self.open = self.open.saturating_add(1);
        Ok(())
    }

    fn end(&mut self) {
        self.open = self.open.saturating_sub(1);
    }
}

/// Writes one value into a buffer. A refused item changes nothing.
pub struct Writer<'a> {
    buffer: &'a mut [u8],
    length: usize,
    nesting: Nesting,
}

impl<'a> Writer<'a> {
    pub const fn new(buffer: &'a mut [u8]) -> Self {
        Self {
            buffer,
            length: 0,
            nesting: Nesting::new(),
        }
    }

    /// Appends the item. It copies the contents of a `str`, key or `bytes`.
    pub fn put(&mut self, item: Item<'_>) -> Result<(), CodecError> {
        match (self.nesting.expect(), item) {
            (Expect::End, Item::End) => self.nesting.end(),
            (Expect::Key, Item::Key(key)) => {
                self.append(&[&length_of(key.as_bytes())?, key.as_bytes()])?;
                self.nesting.key();
            }
            (Expect::Value, item) => self.put_value(item)?,
            _ => return Err(CodecError::Malformed),
        }
        Ok(())
    }

    /// The length of the finished value.
    pub fn finish(mut self) -> Result<usize, CodecError> {
        match self.nesting.expect() {
            Expect::Nothing => Ok(self.length),
            _ => Err(CodecError::Malformed),
        }
    }

    fn put_value(&mut self, item: Item<'_>) -> Result<(), CodecError> {
        let mut nesting = self.nesting;
        nesting.value();
        match item {
            Item::None => self.append(&[&[NONE]])?,
            Item::Bool(false) => self.append(&[&[FALSE]])?,
            Item::Bool(true) => self.append(&[&[TRUE]])?,
            Item::Int(value) => self.append(&[&[INT], &value.to_le_bytes()])?,
            Item::Float(value) => self.append(&[&[FLOAT], &value.to_le_bytes()])?,
            Item::Str(text) => {
                let text = text.as_bytes();
                self.append(&[&[STR], &length_of(text)?, text])?;
            }
            Item::Bytes(bytes) => self.append(&[&[BYTES], &length_of(bytes)?, bytes])?,
            Item::Handle(handle) => self.append(&[&[HANDLE_TAG], &handle])?,
            Item::List(count) => {
                nesting.enter(count, false)?;
                self.append(&[&[LIST], &count.to_le_bytes()])?;
            }
            Item::Dict(count) => {
                nesting.enter(count, true)?;
                self.append(&[&[DICT], &count.to_le_bytes()])?;
            }
            Item::Key(_) | Item::End => return Err(CodecError::Malformed),
        }
        self.nesting = nesting;
        Ok(())
    }

    /// Appends all of the parts or none.
    fn append(&mut self, parts: &[&[u8]]) -> Result<(), CodecError> {
        let mut end = self.length;
        for part in parts {
            let next = end.checked_add(part.len()).ok_or(CodecError::TooLong)?;
            let to = self.buffer.get_mut(end..next).ok_or(CodecError::TooLong)?;
            to.copy_from_slice(part);
            end = next;
        }
        self.length = end;
        Ok(())
    }
}

fn length_of(bytes: &[u8]) -> Result<[u8; 2], CodecError> {
    let length = u16::try_from(bytes.len()).map_err(|_| CodecError::TooLong)?;
    Ok(length.to_le_bytes())
}

/// Reads one value. Strings and bytes borrow from the input, so nothing is
/// copied.
pub struct Reader<'a> {
    rest: &'a [u8],
    nesting: Nesting,
    failed: Option<CodecError>,
}

impl<'a> Reader<'a> {
    pub const fn new(bytes: &'a [u8]) -> Self {
        Self {
            rest: bytes,
            nesting: Nesting::new(),
            failed: None,
        }
    }

    /// The next item, or `None` after a complete value that used all bytes.
    /// After an error every call returns that error. A count never exceeds the
    /// bytes that are left, so it is safe to reserve room for it.
    pub fn read(&mut self) -> Result<Option<Item<'a>>, CodecError> {
        if let Some(error) = self.failed {
            return Err(error);
        }
        let item = self.step();
        self.failed = item.err();
        item
    }

    fn step(&mut self) -> Result<Option<Item<'a>>, CodecError> {
        let item = match self.nesting.expect() {
            Expect::Nothing if self.rest.is_empty() => return Ok(None),
            Expect::Nothing => return Err(CodecError::Malformed),
            Expect::End => {
                self.nesting.end();
                Item::End
            }
            Expect::Key => {
                let key = self.text()?;
                self.nesting.key();
                Item::Key(key)
            }
            Expect::Value => self.value()?,
        };
        Ok(Some(item))
    }

    fn value(&mut self) -> Result<Item<'a>, CodecError> {
        let [tag] = self.array()?;
        self.nesting.value();
        Ok(match tag {
            NONE => Item::None,
            FALSE => Item::Bool(false),
            TRUE => Item::Bool(true),
            INT => Item::Int(i64::from_le_bytes(self.array()?)),
            FLOAT => Item::Float(f64::from_le_bytes(self.array()?)),
            STR => Item::Str(self.text()?),
            BYTES => Item::Bytes(self.sized()?),
            HANDLE_TAG => Item::Handle(self.array()?),
            LIST | DICT => {
                let count = u16::from_le_bytes(self.array()?);
                self.nesting.enter(count, tag == DICT)?;
                // Every item or entry takes at least one byte.
                if usize::from(count) > self.rest.len() {
                    return Err(CodecError::Malformed);
                }
                if tag == DICT {
                    Item::Dict(count)
                } else {
                    Item::List(count)
                }
            }
            _ => return Err(CodecError::Malformed),
        })
    }

    fn array<const N: usize>(&mut self) -> Result<[u8; N], CodecError> {
        let (head, rest) = self.rest.split_first_chunk().ok_or(CodecError::Malformed)?;
        self.rest = rest;
        Ok(*head)
    }

    /// Bytes behind their 16-bit length.
    fn sized(&mut self) -> Result<&'a [u8], CodecError> {
        let length = usize::from(u16::from_le_bytes(self.array()?));
        let (head, rest) = self
            .rest
            .split_at_checked(length)
            .ok_or(CodecError::Malformed)?;
        self.rest = rest;
        Ok(head)
    }

    fn text(&mut self) -> Result<&'a str, CodecError> {
        core::str::from_utf8(self.sized()?).map_err(|_| CodecError::Malformed)
    }
}

#[cfg(test)]
mod tests;
