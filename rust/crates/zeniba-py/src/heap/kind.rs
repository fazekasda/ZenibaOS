//! The table of block kinds. It is all that the collector knows about them.

/// What the payload of a block holds.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Layout {
    /// Words without references.
    Raw,
    /// The exact length in bytes, then the bytes.
    Bytes,
    /// `prefix` raw words, then values.
    Values { prefix: u32 },
    /// Values of which only the first ones are written yet. The last payload
    /// word holds their number until the last value takes its place.
    Filling,
}

// Later tasks add their kinds here and nowhere else.
// A `prefix` is the constant of the module that owns the layout, so that the
// two cannot differ.
macro_rules! kinds {
    ($($(#[$doc:meta])* $name:ident = $code:literal => $layout:expr,)*) => {
        /// The kind of a block, 7 bits of its header.
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        pub enum Kind {
            $($(#[$doc])* $name = $code,)*
        }

        impl Kind {
            pub(super) const fn from_code(code: u32) -> Option<Self> {
                match code {
                    $($code => Some(Self::$name),)*
                    _ => None,
                }
            }

            pub(super) const fn layout(self) -> Layout {
                match self {
                    $(Self::$name => $layout,)*
                }
            }
        }

        const _: () = {
            $(assert!($code < 1 << 7);)*
        };
    };
}

kinds! {
    Free = 0 => Layout::Raw,
    Raw = 1 => Layout::Raw,
    /// Payload of another object, such as the items of a list.
    Values = 2 => Layout::Values { prefix: 0 },
    Cell = 3 => Layout::Values { prefix: 0 },
    Float = 4 => Layout::Raw,
    Str = 5 => Layout::Bytes,
    Bytes = 6 => Layout::Bytes,
    /// An integer beyond the small ones: see `int`.
    BigInt = 7 => Layout::Raw,
    /// Raw word: the length. Value: the block of items.
    List = 8 => Layout::Values { prefix: crate::list::RAW_WORDS as u32 },
    Tuple = 9 => Layout::Values { prefix: 0 },
    /// Raw words: see `dict`. Values: the blocks of the table.
    Dict = 10 => Layout::Values { prefix: crate::dict::RAW_WORDS as u32 },
    /// A system object. The host hears of its death. Raw words: the number, the
    /// type and the kind. Value: what its module attaches.
    Handle = 11 => Layout::Values { prefix: 4 },
    /// A `Values` or `Tuple` block that is still being written.
    Filling = 12 => Layout::Filling,
    /// A function of a module: see `code`.
    Code = 13 => Layout::Values { prefix: crate::code::RAW_WORDS as u32 },
    /// What all functions of a module share: see `code`.
    ModuleContext = 14 => Layout::Values { prefix: 0 },
    /// Value: the dictionary of its keys.
    Set = 15 => Layout::Values { prefix: 0 },
    /// Values: start, stop and step.
    Slice = 16 => Layout::Values { prefix: 0 },
    /// Values: what it goes through, and its position there.
    Iterator = 17 => Layout::Values { prefix: 0 },
    /// Values: a function and the object it was taken from.
    BoundMethod = 18 => Layout::Values { prefix: 0 },
    /// Values: the code block, the tuple of positional defaults and the
    /// dictionary of keyword defaults, both of which can be `NULL`.
    Function = 19 => Layout::Values { prefix: 0 },
    /// Values: a function and the values that it closes over.
    Closure = 20 => Layout::Values { prefix: 0 },
    /// Raw words and values: see `exception`.
    Exception = 21 => Layout::Values {
        prefix: crate::exception::RAW_WORDS as u32,
    },
    /// A paused generator: see `vm::generator`.
    Generator = 22 => Layout::Values {
        prefix: crate::vm::GENERATOR_RAW_WORDS as u32,
    },
    /// Raw word: the length. Value: a `bytes` block with room for the data,
    /// `NULL` without one. See `bytearray`.
    ByteArray = 23 => Layout::Values { prefix: crate::bytearray::RAW_WORDS as u32 },
    /// Raw words: the start, the length and the number of a shared buffer.
    /// Value: the owner of the bytes. See `memoryview`.
    MemoryView = 24 => Layout::Values { prefix: crate::memoryview::RAW_WORDS as u32 },
    /// Raw words: the start, the stop and the step.
    Range = 25 => Layout::Raw,
    /// Raw word: which built-in made it. Values: what it goes through and what
    /// it keeps. See `vm::sequence`.
    Adapter = 26 => Layout::Values { prefix: 1 },
    /// A view of a dictionary. Raw word: keys, values or items. Value: the
    /// dictionary. See `dict_methods::view`.
    View = 27 => Layout::Values { prefix: 1 },
    /// As `Set`, for a set that does not change.
    FrozenSet = 28 => Layout::Values { prefix: 0 },
    /// Values: the name, the bases, the namespace and the order. See `class`.
    Class = 29 => Layout::Values { prefix: 0 },
    /// Values: the class and the dictionary of its attributes. See `class`.
    Instance = 30 => Layout::Values { prefix: 0 },
    /// Values: the getter, the setter and the deleter. See `attribute`.
    Property = 31 => Layout::Values { prefix: 0 },
    /// Value: the function.
    StaticMethod = 32 => Layout::Values { prefix: 0 },
    /// Value: the function.
    ClassMethod = 33 => Layout::Values { prefix: 0 },
    /// Values: the class and the object of `super`.
    Super = 34 => Layout::Values { prefix: 0 },
    /// What `compile` gives. Value: the code block of the module.
    CodeObject = 35 => Layout::Values { prefix: 0 },
    /// A module of a file, and `__main__`. Value: its dictionary of globals.
    Module = 36 => Layout::Values { prefix: 0 },
}
