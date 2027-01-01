//! `str` and `bytes` values, and their hash.
//!
//! A `str` is a static name or a `str` block. Callers get its bytes with
//! [`str_bytes`] and need not know which.

use crate::heap::{Heap, Kind};
use crate::names::static_text;
use crate::{Class, Fault, Value, bytearray, memoryview};

/// The flag of a `str` block that is in the table of names.
pub const INTERNED: u8 = 1;
/// A hash has 30 bits, so that it fits a small integer.
pub const HASH_MASK: u32 = 0x3fff_ffff;

/// The djb2 hash of MicroPython, `py/qstr.c`, over bytes that may come in
/// pieces. It keeps 30 bits where MicroPython keeps 16, so that large
/// dictionaries do not fill up with collisions.
#[derive(Clone, Copy, Debug)]
pub struct Hasher(u32);

impl Default for Hasher {
    fn default() -> Self {
        Self(5381)
    }
}

impl Hasher {
    pub fn update(&mut self, bytes: &[u8]) {
        for &byte in bytes {
            self.0 = self.0.wrapping_mul(33) ^ u32::from(byte);
        }
    }

    /// What a hash that goes on later keeps.
    pub(crate) fn state(self) -> u32 {
        self.0
    }

    pub(crate) fn resume(state: u32) -> Self {
        Self(state)
    }

    /// Never 0.
    pub fn finish(self) -> u32 {
        (self.0 & HASH_MASK).max(1)
    }
}

pub fn hash_bytes(bytes: &[u8]) -> u32 {
    #[cfg(test)]
    crate::host::largest::hashed(bytes.len() / 4);
    let mut hasher = Hasher::default();
    hasher.update(bytes);
    hasher.finish()
}

/// A copy of valid text or of any bytes in a new block of the given kind.
pub(crate) fn alloc_text(heap: &mut Heap<'_>, kind: Kind, text: &[u8]) -> Result<Value, Fault> {
    let value = heap.alloc_bytes_uninit(kind, text.len())?;
    heap.bytes_mut(value)?.copy_from_slice(text);
    Ok(value)
}

/// A `str` that is not interned, or `None` if the bytes are not UTF-8. It
/// copies in one go; a large string is made with `alloc_bytes_uninit`.
pub fn new_str(heap: &mut Heap<'_>, text: &[u8]) -> Result<Option<Value>, Fault> {
    if core::str::from_utf8(text).is_err() {
        return Ok(None);
    }
    alloc_text(heap, Kind::Str, text).map(Some)
}

pub fn new_bytes(heap: &mut Heap<'_>, bytes: &[u8]) -> Result<Value, Fault> {
    alloc_text(heap, Kind::Bytes, bytes)
}

/// Whether a value is a `str` or `bytes`, and its bytes.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Text<'a> {
    Str(&'a [u8]),
    Bytes(&'a [u8]),
}

/// The bytes of a value that has them in the arena: a `str`, `bytes`,
/// `bytearray` or a `memoryview` of one of them. Every
/// operation that works on bytes and not on the kind of a block asks here.
pub(crate) fn buffer<'a>(heap: &'a Heap<'_>, value: Value) -> Result<Option<&'a [u8]>, Fault> {
    if bytearray::is(heap, value)? {
        return bytearray::contents(heap, value).map(Some);
    }
    // `None` for a shared buffer, which `memoryview::copy` reads.
    if memoryview::is(heap, value)? {
        return memoryview::contents(heap, value);
    }
    Ok(text(heap, value)?.map(|text| match text {
        Text::Str(bytes) | Text::Bytes(bytes) => bytes,
    }))
}

/// `None` for a value of another type.
pub(crate) fn text<'a>(heap: &'a Heap<'_>, value: Value) -> Result<Option<Text<'a>>, Fault> {
    Ok(match value.class() {
        Class::Name(id) => Some(Text::Str(static_text(id).ok_or(Fault::Corrupt)?)),
        Class::Ref(_) => match heap.kind(value)? {
            Kind::Str => Some(Text::Str(heap.bytes(value)?)),
            Kind::Bytes => Some(Text::Bytes(heap.bytes(value)?)),
            _ => None,
        },
        _ => None,
    })
}

/// The bytes of a `str`: static name, interned or plain.
pub fn str_bytes<'a>(heap: &'a Heap<'_>, value: Value) -> Result<&'a [u8], Fault> {
    match text(heap, value)? {
        Some(Text::Str(bytes)) => Ok(bytes),
        _ => Err(Fault::Corrupt),
    }
}

/// The bytes of a `bytes` value.
pub fn bytes_of<'a>(heap: &'a Heap<'_>, value: Value) -> Result<&'a [u8], Fault> {
    match text(heap, value)? {
        Some(Text::Bytes(bytes)) => Ok(bytes),
        _ => Err(Fault::Corrupt),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::names::{APPEND, Names};

    #[test]
    fn all_forms_of_a_str_look_and_hash_alike() {
        let mut words = [0; 2048];
        let mut heap = Heap::new(&mut words).unwrap();
        let mut names = Names::new();
        let plain = new_str(&mut heap, b"append").unwrap().unwrap();
        assert_eq!(str_bytes(&heap, plain), str_bytes(&heap, APPEND));
        assert!(text(&heap, plain).unwrap() == text(&heap, APPEND).unwrap());
        let interned = names.intern(&mut heap, b"spam").unwrap().unwrap();
        let other = new_str(&mut heap, b"spam").unwrap().unwrap();
        assert_ne!(interned, other);
        assert_eq!(heap.flags(interned), Ok(INTERNED));
        assert_eq!(heap.flags(other), Ok(0));
        let bytes = new_bytes(&mut heap, b"spam").unwrap();
        assert!(text(&heap, bytes).unwrap() != text(&heap, other).unwrap());
        assert_eq!(bytes_of(&heap, bytes), Ok(&b"spam"[..]));
        assert_eq!(str_bytes(&heap, bytes), Err(Fault::Corrupt));
        assert_eq!(new_str(&mut heap, &[0xc0]), Ok(None));
    }

    #[test]
    fn a_hash_in_pieces_is_the_hash_of_the_whole() {
        let mut hasher = Hasher::default();
        hasher.update(b"hello ");
        hasher.update(b"world");
        assert_eq!(hasher.finish(), hash_bytes(b"hello world"));
        assert_eq!(hash_bytes(b""), 5381);
    }
}
