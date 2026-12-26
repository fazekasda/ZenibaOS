//! A Python value in one `u32`, on every target.
//!
//! | Low bits | Meaning |
//! | --- | --- |
//! | `...1` | Small integer, 31 bits, signed |
//! | `..00` | Reference: word offset of a block, shifted left by 2. 0 is `NULL` |
//! | `..10` | Immediate: 3 bits for the class, then a 27-bit index |

const TAG_MASK: u32 = 0b11;
const TAG_REFERENCE: u32 = 0b00;
const TAG_IMMEDIATE: u32 = 0b10;
const CLASS_SHIFT: u32 = 2;
const CLASS_MASK: u32 = 0b111;
const INDEX_SHIFT: u32 = 5;

const CLASS_CONSTANT: u32 = 0;
const CLASS_NAME: u32 = 1;
const CLASS_OBJECT: u32 = 2;
const CLASS_MODULE: u32 = 3;

/// A value: a small integer, a reference into the arena or an immediate.
///
/// Equality is equality of the word, which is what `is` means.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(transparent)]
pub struct Value(u32);

/// The immediates that are constants of the language.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Constant {
    None = 0,
    False = 1,
    True = 2,
    Ellipsis = 3,
    NotImplemented = 4,
    EmptyTuple = 5,
    /// Stands on the operand stack for a pending jump or return. It is not a
    /// Python value.
    Marker = 6,
}

/// What a [`Value`] holds.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Class {
    /// An unset local or an empty slot. It never reaches Python code.
    Null,
    Int(i32),
    /// The word offset of a block in the arena.
    Ref(u32),
    Constant(Constant),
    /// The number of a static name.
    Name(u32),
    /// The number of a static object, such as a built-in type.
    Object(u32),
    /// A module or a function of one: see `module`.
    Module(u32),
    /// A word that no constructor makes.
    Invalid,
}

impl Value {
    pub const NULL: Self = Self(0);
    pub const NONE: Self = Self::constant(Constant::None);
    pub const FALSE: Self = Self::constant(Constant::False);
    pub const TRUE: Self = Self::constant(Constant::True);
    pub const ELLIPSIS: Self = Self::constant(Constant::Ellipsis);
    pub const NOT_IMPLEMENTED: Self = Self::constant(Constant::NotImplemented);
    pub const EMPTY_TUPLE: Self = Self::constant(Constant::EmptyTuple);
    pub(crate) const MARKER: Self = Self::constant(Constant::Marker);

    pub const INT_MIN: i32 = -(1 << 30);
    pub const INT_MAX: i32 = (1 << 30) - 1;
    /// The largest index of a static name or object.
    pub const INDEX_MAX: u32 = (1 << (32 - INDEX_SHIFT)) - 1;
    /// The largest word offset that a reference can hold.
    pub const OFFSET_MAX: u32 = (1 << 30) - 1;

    pub const fn from_bits(bits: u32) -> Self {
        Self(bits)
    }

    pub const fn bits(self) -> u32 {
        self.0
    }

    pub const fn constant(constant: Constant) -> Self {
        Self::immediate(CLASS_CONSTANT, constant as u32)
    }

    pub const fn bool(value: bool) -> Self {
        if value { Self::TRUE } else { Self::FALSE }
    }

    /// `None` if the number does not fit in 31 bits.
    pub const fn int(value: i32) -> Option<Self> {
        if value < Self::INT_MIN || value > Self::INT_MAX {
            None
        } else {
            Some(Self((value.cast_unsigned() << 1) | 1))
        }
    }

    pub const fn static_name(index: u32) -> Option<Self> {
        if index > Self::INDEX_MAX {
            None
        } else {
            Some(Self::immediate(CLASS_NAME, index))
        }
    }

    pub const fn static_object(index: u32) -> Option<Self> {
        if index > Self::INDEX_MAX {
            None
        } else {
            Some(Self::immediate(CLASS_OBJECT, index))
        }
    }

    pub const fn module(index: u32) -> Option<Self> {
        if index > Self::INDEX_MAX {
            None
        } else {
            Some(Self::immediate(CLASS_MODULE, index))
        }
    }

    /// A reference to the block at a word offset. `None` for offset 0, which is
    /// `NULL`, and for an offset that does not fit.
    pub const fn reference(offset: u32) -> Option<Self> {
        if offset == 0 || offset > Self::OFFSET_MAX {
            None
        } else {
            Some(Self(offset << CLASS_SHIFT))
        }
    }

    pub const fn is_null(self) -> bool {
        self.0 == 0
    }

    pub const fn is_reference(self) -> bool {
        self.0 != 0 && self.0 & TAG_MASK == TAG_REFERENCE
    }

    pub const fn as_int(self) -> Option<i32> {
        if self.0 & 1 == 1 {
            Some(self.0.cast_signed() >> 1)
        } else {
            None
        }
    }

    pub const fn class(self) -> Class {
        if let Some(value) = self.as_int() {
            return Class::Int(value);
        }
        if self.0 & TAG_MASK == TAG_REFERENCE {
            return if self.0 == 0 {
                Class::Null
            } else {
                Class::Ref(self.0 >> CLASS_SHIFT)
            };
        }
        let index = self.0 >> INDEX_SHIFT;
        match (self.0 >> CLASS_SHIFT) & CLASS_MASK {
            CLASS_CONSTANT => match index {
                0 => Class::Constant(Constant::None),
                1 => Class::Constant(Constant::False),
                2 => Class::Constant(Constant::True),
                3 => Class::Constant(Constant::Ellipsis),
                4 => Class::Constant(Constant::NotImplemented),
                5 => Class::Constant(Constant::EmptyTuple),
                6 => Class::Constant(Constant::Marker),
                _ => Class::Invalid,
            },
            CLASS_NAME => Class::Name(index),
            CLASS_OBJECT => Class::Object(index),
            CLASS_MODULE => Class::Module(index),
            _ => Class::Invalid,
        }
    }

    const fn immediate(class: u32, index: u32) -> Self {
        Self((index << INDEX_SHIFT) | (class << CLASS_SHIFT) | TAG_IMMEDIATE)
    }
}

const _: () = {
    assert!(size_of::<Value>() == 4);
    assert!(Value::NULL.bits() == 0);
    assert!(Value::NONE.bits() & TAG_MASK == TAG_IMMEDIATE);
    assert!(Value::EMPTY_TUPLE.bits() & TAG_MASK == TAG_IMMEDIATE);
    assert!(matches!(Value::int(-1), Some(v) if v.bits() == u32::MAX));
    assert!(
        matches!(Value::int(Value::INT_MIN), Some(v) if matches!(v.as_int(), Some(Value::INT_MIN)))
    );
    assert!(
        matches!(Value::int(Value::INT_MAX), Some(v) if matches!(v.as_int(), Some(Value::INT_MAX)))
    );
    assert!(matches!(Value::reference(1), Some(v) if v.bits() == 4));
    assert!(CLASS_MODULE <= CLASS_MASK);
};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_constructor_is_classified_back() {
        for n in [Value::INT_MIN, -1, 0, 1, Value::INT_MAX] {
            assert_eq!(Value::int(n).unwrap().class(), Class::Int(n));
        }
        assert_eq!(Value::int(Value::INT_MAX + 1), None);
        assert_eq!(Value::int(Value::INT_MIN - 1), None);
        assert_eq!(Value::NULL.class(), Class::Null);
        assert_eq!(Value::TRUE.class(), Class::Constant(Constant::True));
        let last = Value::INDEX_MAX;
        assert_eq!(Value::static_name(last).unwrap().class(), Class::Name(last));
        assert_eq!(Value::static_object(0).unwrap().class(), Class::Object(0));
        assert_eq!(Value::static_name(last + 1), None);
        assert_eq!(Value::reference(7).unwrap().class(), Class::Ref(7));
        assert_eq!(Value::reference(0), None);
        assert_eq!(Value::from_bits(0b11110).class(), Class::Invalid);
    }
}
