//! Hashing and comparing the keys that need no Python code.

use crate::heap::{Heap, Kind};
use crate::string::{self, HASH_MASK, Text, hash_bytes};
use crate::{Class, Constant, Fault, Value, float, int};

/// The dictionary hash of a Python hash value. A `__hash__` result and a small
/// integer go through the same function, so equal keys meet.
pub fn fold_hash(hash: i32) -> u32 {
    hash.cast_unsigned() & HASH_MASK
}

/// The hash of a key, or `None` for a block that is no number, `str` or
/// `bytes`: the caller knows whether it is unhashable, calls `__hash__` or uses
/// its identity. A `str` takes time in proportion to its length here; a long
/// one can be hashed in steps with [`Hasher`](crate::string::Hasher). The hash
/// of a number takes constant time, whatever its size.
pub fn direct_hash(heap: &Heap<'_>, key: Value) -> Result<Option<u32>, Fault> {
    Ok(match key.class() {
        Class::Int(n) => Some(fold_hash(n)),
        // `True` and 1 are one key.
        Class::Constant(Constant::False) => Some(0),
        Class::Constant(Constant::True) => Some(1),
        Class::Constant(_) | Class::Object(_) | Class::Module(_) => {
            Some(fold_hash(key.bits().cast_signed()))
        }
        Class::Ref(_) => match heap.kind(key)? {
            // And so are `1.0` and 1.
            Kind::Float => Some(fold_hash(float::hash(float::get(heap, key)?))),
            Kind::BigInt => Some(fold_hash(int::hash(heap, key)?)),
            kind if is_identity(kind) => Some(fold_hash(key.bits().cast_signed())),
            // A method bound to an object is equal to one of the same two.
            Kind::BoundMethod => {
                let parts = heap.values(key)?;
                let part = |n| parts.get(n).map(|v| v.bits().cast_signed());
                let (a, b) = (
                    part(0).ok_or(Fault::Corrupt)?,
                    part(1).ok_or(Fault::Corrupt)?,
                );
                Some(fold_hash(a.wrapping_mul(31).wrapping_add(b)))
            }
            _ => text_hash(heap, key)?,
        },
        Class::Name(_) => text_hash(heap, key)?,
        Class::Null | Class::Invalid => return Err(Fault::Corrupt),
    })
}

/// The words that a comparison of two keys of an equal hash reads at most. It
/// goes by the shorter one, so a long key costs nothing where the stored ones
/// are small.
pub(super) fn compared_words(heap: &Heap<'_>, a: Value, b: Value) -> Result<usize, Fault> {
    let size = |key: Value| -> Result<usize, Fault> {
        if let Some(Text::Str(bytes) | Text::Bytes(bytes)) = string::text(heap, key)? {
            return Ok(bytes.len() / 4);
        }
        Ok(
            match key.is_reference() && heap.kind(key)? == Kind::BigInt {
                true => heap.payload(key)?.len(),
                false => 0,
            },
        )
    };
    Ok(size(a)?.min(size(b)?))
}

fn text_hash(heap: &Heap<'_>, key: Value) -> Result<Option<u32>, Fault> {
    Ok(string::text(heap, key)?.map(|text| match text {
        Text::Str(bytes) | Text::Bytes(bytes) => hash_bytes(bytes),
    }))
}

/// The hash of a value that is equal to itself only, or to a method bound to
/// the same two, `None` for every other value.
pub(crate) fn identity_hash(heap: &Heap<'_>, value: Value) -> Result<Option<u32>, Fault> {
    let identity = match value.class() {
        Class::Object(_) | Class::Module(_) => true,
        Class::Ref(_) => {
            let kind = heap.kind(value)?;
            is_identity(kind) || kind == Kind::BoundMethod
        }
        _ => false,
    };
    match identity {
        true => direct_hash(heap, value),
        false => Ok(None),
    }
}

/// Whether a block of this kind only equals itself.
fn is_identity(kind: Kind) -> bool {
    matches!(
        kind,
        Kind::CodeObject
            | Kind::Module
            | Kind::Function
            | Kind::Closure
            | Kind::Iterator
            | Kind::Adapter
            | Kind::View
            | Kind::Exception
            | Kind::Handle
            | Kind::Class
            | Kind::Instance
            | Kind::Property
            | Kind::StaticMethod
            | Kind::ClassMethod
            | Kind::Super
            | Kind::Generator
    )
}

fn is_instance(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference() && matches!(heap.kind(value)?, Kind::Instance | Kind::Exception))
}

/// What a key is for the purpose of equality without Python.
enum Operand<'a> {
    /// Numbers are equal across types.
    Int(i32),
    BigInt(Value),
    Float(f32),
    Text(Text<'a>),
    /// Equal to itself only: the other constants and static objects.
    Identity,
    /// Items are compared by a frame.
    Tuple,
    BoundMethod(Value, Value),
    /// May have `__eq__`.
    Other,
}

fn operand<'a>(heap: &'a Heap<'_>, value: Value) -> Result<Operand<'a>, Fault> {
    Ok(match value.class() {
        Class::Int(n) => Operand::Int(n),
        Class::Constant(Constant::False) => Operand::Int(0),
        Class::Constant(Constant::True) => Operand::Int(1),
        Class::Constant(_) | Class::Object(_) | Class::Module(_) => Operand::Identity,
        Class::Ref(_) => match heap.kind(value)? {
            Kind::Float => Operand::Float(float::get(heap, value)?),
            Kind::BigInt => Operand::BigInt(value),
            kind if is_identity(kind) => Operand::Identity,
            Kind::Tuple => Operand::Tuple,
            Kind::BoundMethod => {
                let parts = heap.values(value)?;
                let part = |n| parts.get(n).ok_or(Fault::Corrupt);
                Operand::BoundMethod(part(0)?, part(1)?)
            }
            _ => text_operand(heap, value)?,
        },
        Class::Name(_) => text_operand(heap, value)?,
        Class::Null | Class::Invalid => return Err(Fault::Corrupt),
    })
}

fn text_operand<'a>(heap: &'a Heap<'_>, value: Value) -> Result<Operand<'a>, Fault> {
    Ok(match string::text(heap, value)? {
        Some(text) => Operand::Text(text),
        None => Operand::Other,
    })
}

/// Whether two keys are equal, or `None` if only Python can say. A value is
/// always equal to itself in a dictionary, a NaN too.
///
/// An `int` is compared with a `float` as a float, as MicroPython does. So a
/// large integer that rounds to a float is equal to it here, and still is not
/// found by it: their hashes differ. Two large integers take time in proportion
/// to their digits.
pub fn direct_equal(heap: &Heap<'_>, a: Value, b: Value) -> Result<Option<bool>, Fault> {
    if a == b {
        return Ok(Some(true));
    }
    // The class of an instance may have `__eq__`.
    if is_instance(heap, a)? || is_instance(heap, b)? {
        return Ok(None);
    }
    Ok(match (operand(heap, a)?, operand(heap, b)?) {
        (Operand::Other, _) | (_, Operand::Other) => None,
        (Operand::Tuple, Operand::Tuple) => None,
        (Operand::BoundMethod(a, b), Operand::BoundMethod(c, d)) => Some(a == c && b == d),
        (Operand::Int(x), Operand::Int(y)) => Some(x == y),
        (Operand::Float(x), Operand::Float(y)) => Some(x == y),
        (Operand::Int(x), Operand::Float(y)) | (Operand::Float(y), Operand::Int(x)) => {
            Some(x as f32 == y)
        }
        (Operand::BigInt(x), Operand::BigInt(y)) => Some(int::eq(heap, x, y)?),
        (Operand::BigInt(x), Operand::Float(y)) | (Operand::Float(y), Operand::BigInt(x)) => {
            Some(int::to_f32(heap, x)? == y)
        }
        (Operand::Text(x), Operand::Text(y)) => Some(x == y),
        // A large integer is never a small one.
        _ => Some(false),
    })
}
