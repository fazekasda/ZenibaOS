//! Hashing and comparing the keys that need no Python code.

use crate::heap::{Heap, Kind};
use crate::string::{self, HASH_MASK, Text, hash_bytes};
use crate::{Class, Constant, Fault, Value};

/// The dictionary hash of a Python hash value. A `__hash__` result and a small
/// integer go through the same function, so equal keys meet.
pub fn fold_hash(hash: i32) -> u32 {
    hash.cast_unsigned() & HASH_MASK
}

/// The hash of a key, or `None` for a block that is no `str` or `bytes`: the
/// caller knows whether it is unhashable, calls `__hash__` or uses its
/// identity. A `str` takes time in proportion to its length here; a long one
/// can be hashed in steps with [`Hasher`](crate::string::Hasher).
pub fn direct_hash(heap: &Heap<'_>, key: Value) -> Result<Option<u32>, Fault> {
    Ok(match key.class() {
        Class::Int(n) => Some(fold_hash(n)),
        // `True` and 1 are one key.
        Class::Constant(Constant::False) => Some(0),
        Class::Constant(Constant::True) => Some(1),
        Class::Constant(_) | Class::Object(_) => Some(fold_hash(key.bits().cast_signed())),
        Class::Ref(_) if is_identity(heap, key)? => Some(fold_hash(key.bits().cast_signed())),
        Class::Name(_) | Class::Ref(_) => string::text(heap, key)?.map(|text| match text {
            Text::Str(bytes) | Text::Bytes(bytes) => hash_bytes(bytes),
        }),
        Class::Null | Class::Invalid => return Err(Fault::Corrupt),
    })
}

/// Whether a block is one that only equals itself.
fn is_identity(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(matches!(
        heap.kind(value)?,
        Kind::Function | Kind::Closure | Kind::Iterator | Kind::Exception
    ))
}

/// What a key is for the purpose of equality without Python.
enum Operand<'a> {
    /// Numbers are equal across types. Floats and big integers belong here
    /// when they exist, and are `Other` until then.
    Number(i32),
    Text(Text<'a>),
    /// Equal to itself only: the other constants and static objects.
    Identity,
    /// May have `__eq__`. Tuples belong here until they are compared here.
    Other,
}

fn operand<'a>(heap: &'a Heap<'_>, value: Value) -> Result<Operand<'a>, Fault> {
    Ok(match value.class() {
        Class::Int(n) => Operand::Number(n),
        Class::Constant(Constant::False) => Operand::Number(0),
        Class::Constant(Constant::True) => Operand::Number(1),
        Class::Constant(_) | Class::Object(_) => Operand::Identity,
        Class::Ref(_) if is_identity(heap, value)? => Operand::Identity,
        Class::Name(_) | Class::Ref(_) => match string::text(heap, value)? {
            Some(text) => Operand::Text(text),
            None => Operand::Other,
        },
        Class::Null | Class::Invalid => return Err(Fault::Corrupt),
    })
}

/// Whether two keys are equal, or `None` if only Python can say. A value is
/// always equal to itself in a dictionary.
pub fn direct_equal(heap: &Heap<'_>, a: Value, b: Value) -> Result<Option<bool>, Fault> {
    if a == b {
        return Ok(Some(true));
    }
    Ok(match (operand(heap, a)?, operand(heap, b)?) {
        (Operand::Other, _) | (_, Operand::Other) => None,
        (Operand::Number(x), Operand::Number(y)) => Some(x == y),
        (Operand::Text(x), Operand::Text(y)) => Some(x == y),
        _ => Some(false),
    })
}
