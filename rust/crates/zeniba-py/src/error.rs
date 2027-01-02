//! The errors that the VM and its built-ins raise, as data. Each becomes a
//! Python exception with MicroPython's class and text. An exception keeps these
//! numbers, and `exception` makes the text when somebody asks for it.

use crate::loader::LoadError;
use crate::{BinaryOp, UnaryOp, Value, object};
/// A part of the plan that a program needs and that does not exist yet.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Later {
    /// Containers, classes and built-in functions.
    Rs13,
    /// Modules that are not built in: files, folders and packages.
    Rs32,
    /// Streams: the module `io` and files.
    Rs82,
}

/// Why a program failed. Values in it are names, type names or keys. The text
/// is MicroPython's in its normal level of detail.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    MemoryError,
    /// The image is broken. `ValueError: incompatible .mpy file`.
    Load(LoadError),
    /// `RuntimeError: maximum recursion depth exceeded`.
    Recursion,
    /// `NameError: name 'x' isn't defined`.
    NameNotDefined(Value),
    /// `NameError: local variable referenced before assignment`.
    LocalUnbound,
    /// `KeyError: key`.
    Key(Value),
    /// `ZeroDivisionError: divide by zero`.
    ZeroDivision,
    /// `ValueError: negative shift count`.
    NegativeShift,
    /// `TypeError: unsupported type for __neg__: 'str'`.
    UnsupportedUnary {
        op: UnaryOp,
        operand: Value,
    },
    /// `TypeError: unsupported types for __add__: 'int', 'str'`.
    UnsupportedBinary {
        op: BinaryOp,
        left: Value,
        right: Value,
    },
    /// `TypeError: 'int' object isn't iterable`.
    NotIterable(Value),
    /// `TypeError: 'int' object isn't subscriptable`.
    NotSubscriptable(Value),
    /// `TypeError: 'tuple' object doesn't support item assignment`.
    NoItemAssignment(Value),
    /// `TypeError: 'tuple' object doesn't support item deletion`.
    NoItemDeletion(Value),
    /// `TypeError: object of type 'int' has no len()`.
    NoLen(Value),
    /// `TypeError: list indices must be integers, not str`.
    IndexType {
        class: Value,
        given: Value,
    },
    /// `IndexError: list index out of range`.
    IndexRange(Value),
    /// `TypeError: unsupported type for __hash__: 'list'`.
    Unhashable(Value),
    /// `AttributeError: 'int' object has no attribute 'x'`.
    NoAttribute {
        class: Value,
        name: Value,
    },
    /// `AttributeError: type object 'int' has no attribute 'x'`.
    TypeNoAttribute {
        class: Value,
        name: Value,
    },
    /// `ValueError: need more than n values to unpack`.
    TooFewValues(u32),
    /// `ValueError: too many values to unpack (expected n)`.
    TooManyValues(u32),
    /// `TypeError`: the class of `super()` is not a class.
    SuperNotClass,
    /// `TypeError: 'int' object isn't callable`.
    NotCallable(Value),
    /// `TypeError: function takes 1 positional arguments but 2 were given`.
    ArgumentCount {
        expected: u32,
        given: u32,
    },
    /// `TypeError: function missing 1 required positional arguments`, of a
    /// built-in function.
    ArgumentsMissing(u32),
    /// `TypeError: function expected at most 2 arguments, got 3`.
    ArgumentsExcess {
        max: u32,
        given: u32,
    },
    /// `TypeError: function doesn't take keyword arguments`.
    NoKeywords,
    /// `TypeError: function got multiple values for argument 'x'`.
    MultipleValues(Value),
    /// `TypeError: unexpected keyword argument 'x'`.
    UnexpectedKeyword(Value),
    /// `TypeError: function missing required positional argument #0`.
    MissingPositional(u32),
    /// `TypeError: function missing required keyword argument 'x'`.
    MissingKeyword(Value),
    /// `TypeError: function missing keyword-only argument`.
    MissingKeywordOnly,
    /// `TypeError: can't convert 'int' object to str implicitly`, for the key
    /// of a keyword argument or another name that has to be a `str`.
    NotStr(Value),
    /// `TypeError: can't convert 'str' object to bytes implicitly`, for an
    /// argument of a method of `bytes`.
    NotBytes(Value),
    /// `TypeError: extra keyword arguments given`, of `print`.
    ExtraKeywords,
    /// `TypeError: argument has wrong type`, of a method called with the wrong
    /// first argument.
    WrongArgumentType,
    /// `TypeError: exceptions must derive from BaseException`.
    NotException,
    /// `RuntimeError: no active exception to reraise`.
    NoActiveException,
    /// An exception without arguments of this class, which the host raises.
    Raised(Value),
    /// `ValueError: generator already executing`.
    GeneratorRunning,
    /// `RuntimeError: generator raised StopIteration`.
    GeneratorStopIteration,
    /// `RuntimeError: generator ignored GeneratorExit`.
    GeneratorIgnoredExit,
    /// `TypeError: can't send non-None value to a just-started generator`.
    SendNonNone,
    /// `TypeError: 'list' object isn't an iterator`.
    NotIterator(Value),
    /// `StopIteration` with the value that a generator returned.
    StopIteration(Value),
    /// `NotImplementedError`: something that a later task adds. It is none of
    /// the classes that a program catches to find out what a value can do.
    NotImplemented(Later),
    /// `OverflowError: overflow converting long int to machine word`, of an
    /// index, a count or a shift.
    IntOverflow,
    /// `MemoryError: integer too large`: more than `int::MAX_DIGITS`.
    IntTooLarge,
    /// `ValueError: divide by zero`, of `pow` with a modulus of 0.
    ZeroModulus,
    /// `OverflowError: can't convert negative int to unsigned`.
    NegativeUnsigned,
    /// `OverflowError: value would overflow a n byte buffer`.
    BytesOverflow(u32),
    /// `OverflowError: can't convert inf to int`.
    InfinityToInt,
    /// `ValueError: can't convert NaN to int`.
    NanToInt,
    /// `ValueError: invalid syntax for integer with base n`.
    IntSyntax(u32),
    /// `ValueError: int() arg 2 must be >= 2 and <= 36`.
    IntBase,
    /// `ValueError: invalid syntax for number`, of `float`.
    FloatSyntax,
    /// `ValueError: complex values not supported`.
    Complex,
    /// `TypeError: can't convert str to int`.
    CannotConvertInt(Value),
    /// `TypeError: can't convert str to float`.
    CannotConvertFloat(Value),
    /// `TypeError: object with buffer protocol required`.
    BufferRequired,
    /// `ValueError: unknown format code 'b' for object of type 'float'`, of
    /// `bin`.
    NotBinary(Value),
    /// `TypeError: pow() with 3 arguments requires integers`.
    PowIntegers,
    /// `TypeError: unsupported types for __divmod__: 'int', 'str'`.
    UnsupportedDivmod {
        left: Value,
        right: Value,
    },
    /// `TypeError: extra positional arguments given`.
    ExtraPositional,
    /// `TypeError: string indices must be integers, not float`.
    StringIndex(Value),
    /// `IndexError: string index out of range`.
    StringIndexRange,
    /// `NotImplementedError: only slices with step=1 (aka None) are supported`,
    /// of `str` and `bytes`.
    SliceStep,
    /// `ValueError: slice step can't be zero`.
    SliceStepZero,
    /// `LookupError: unknown encoding: x`.
    UnknownEncoding(Value),
    /// `TypeError: string argument without an encoding`, of `bytes`.
    NoEncoding,
    /// `TypeError: wrong number of arguments`, of `bytes`.
    WrongArguments,
    /// `ValueError: bytes value out of range`.
    ByteRange,
    /// `ValueError: char not in range(0x110000)`.
    CharRange,
    /// `TypeError: ord() expected a character, but string of length 2 found`.
    OrdLength(u32),
    /// `str.split` and its like got an empty separator.
    EmptySeparator,
    /// `index` and `rindex` found nothing.
    SubstringNotFound,
    /// `bytes.fromhex` met what is no pair of hex digits.
    NonHexDigit,
    /// `rsplit(None, n)`, which MicroPython does not have.
    RsplitNone,
    /// `join` met a value that is not of the kind of the separator.
    JoinItem,
    /// A format string or a specification is wrong. All are `ValueError`.
    Format(FormatText),
    /// `ValueError: unknown format code 'c' for object of type 'str'`.
    UnknownFormat {
        code: u8,
        class: Value,
    },
    /// `ValueError: unsupported format character 'y' (0x79) at index 3`.
    UnsupportedFormat {
        code: u8,
        index: u32,
    },
    /// `TypeError: format needs a dict`.
    FormatNeedsDict,
    /// `TypeError: format string needs more arguments`.
    NotEnoughArguments,
    /// `TypeError: format string didn't convert all arguments`.
    NotAllConverted,
    /// `TypeError: %c needs int or char`.
    CharNeeded,
    /// `TypeError: integer needed`, of `%c`.
    IntegerNeeded,
    /// `OverflowError: char not in range(0x110000)`, of `%c` and `{:c}`.
    CharOverflow,
    /// `NotImplementedError: attributes not supported`, of a field of `format`.
    AttributesUnsupported,
    /// A slice of a `bytearray` is replaced by what is no `bytes`,
    /// `bytearray` or `memoryview`.
    ArrayRequired,
    /// `ImportError: no module named 'x'`, of a name in a built-in module that
    /// has no such submodule.
    NoModule(Value),
    /// `ImportError: can't import name x`.
    CannotImportName(Value),
    /// `TypeError: 'x' argument required`, of a built-in function with keywords.
    ArgumentRequired(Value),
    /// `TypeError: cannot create 'x' instances`, of a type of handles.
    CannotCreate(Value),
    /// `TypeError: can't create 'x' instances`, of a built-in type without a
    /// constructor.
    CannotMake(Value),
    /// `ValueError: the shared buffer is gone`.
    StaleShared,
    /// `NotImplementedError: copy a shared buffer with bytes() first`.
    SharedView,
    /// `ValueError: lhs and rhs should be compatible`, of a slice of a
    /// `memoryview` that is given another length.
    Incompatible,
    /// `ValueError: the bytes of the view are gone`: the owner of a
    /// `memoryview` has become too short for what is asked of it.
    ViewGone,
    /// `ValueError: zero step` of `range`.
    ZeroStep,
    /// `IndexError: pop from empty list`.
    PopEmpty,
    /// `TypeError: object 'int' isn't a tuple or list`.
    NotTupleOrList(Value),
    /// `ValueError: object not in sequence`, of `index` and `remove`.
    NotInSequence,
    /// `ValueError: arg is an empty sequence`, of `min` and `max`.
    EmptySequence,
    /// `ValueError: list modified during sort`.
    SortChanged,
    /// `RuntimeError: dictionary changed during lookup`.
    DictChanged,
    /// `KeyError: popitem(): dictionary is empty`.
    DictEmpty,
    /// `ValueError: dict update sequence has wrong length`.
    PairLength,
    /// `KeyError: pop from an empty set`.
    SetEmpty,
    /// A type that no class can inherit from.
    BaseType(Value),
    /// What `__init__` returned, by its class.
    InitNotNone(Value),
    TypeArguments,
    /// `object.__new__` of what is no class of the program.
    UserType,
    /// The first argument of `issubclass` is no class.
    NotClass,
    /// The second argument of `isinstance` or `issubclass`.
    NotClassInfo,
    /// A `TypeError` without a message, as for a base that is no type.
    BadType,
    /// A property without a getter.
    Unreadable,
    /// `AttributeError: no such attribute`, of `object.__delattr__`.
    NoSuchAttribute,
    /// `RuntimeError: name too long`, for an attribute name.
    NameTooLong,
    /// `TypeError: multiple bases have instance lay-out conflict`.
    LayoutConflict,
    /// `ValueError: math domain error`.
    MathDomain,
    /// `ValueError: negative factorial`.
    NegativeFactorial,
    /// `ValueError: bits must be 32 or less`, of `getrandbits`.
    TooManyBits,
    /// `ValueError: buffer too small`, of `struct`.
    BufferTooSmall,
    /// `ValueError: bad typecode`.
    BadTypecode,
    /// `ValueError: format too large`: more than a `struct` function takes
    /// in one step.
    StructTooLarge,
    /// `OverflowError: ticks interval overflow`.
    TicksOverflow,
    /// `TypeError: mktime needs a tuple of length 8 or 9`.
    MktimeLength,
    /// `ValueError: syntax error in JSON`.
    JsonSyntax,
    /// `ValueError: requested length 2 but object has length n`, of the
    /// separators of `json.dumps`.
    SeparatorsLength(u32),
    /// `ValueError: number too long`, in `json.loads`.
    NumberTooLong,
    /// `ValueError: separator too long`, of `json.dumps`.
    SeparatorTooLong,
    /// `OSError: [Errno 22] EINVAL`.
    InvalidArgument,
    /// `OSError: [Errno 16] EBUSY`.
    Busy,
    /// `OSError: [Errno 1] EPERM`.
    NotPermitted,
    /// An error of `ipc` with this number: one of its own types of exception
    /// for those that have one, else `OSError`.
    Ipc(u32),
    /// `ValueError: every must be 1 to 8388607`, of `zeniba.events`.
    EveryRange,
    /// `ValueError` for an argument of `ipc`.
    Refused(Refused),
}

/// What is wrong with an argument of a call of `ipc`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Refused {
    /// The name of a service or topic.
    Name,
    SecondService,
    /// A value that cannot go in one message.
    Value,
    Timeout,
    /// An offer that cannot go with this message.
    Offer,
    /// A stream from a program to itself.
    Itself,
    /// A read of a writing end or a write of a reading one.
    End,
    /// The `mode` of a stream.
    Mode,
    /// The `size` of a stream.
    Size,
    /// A read of no bytes.
    Count,
    /// A write to a shared buffer that takes no more.
    Full,
    /// A view or a grant of a shared buffer that is not sealed.
    Unsealed,
    /// The `size` of a shared buffer.
    BufferSize,
}

/// What is wrong with a format string of `format` or `%`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FormatText {
    Invalid,
    SignInString,
    SignWithChar,
    EqualsInString,
    SingleBrace,
    BadConversion,
    Unmatched,
    ExpectedColon,
    ToManual,
    ToAutomatic,
    Incomplete,
    IncompleteKey,
}

const FORMAT: [FormatText; 12] = [
    FormatText::Invalid,
    FormatText::SignInString,
    FormatText::SignWithChar,
    FormatText::EqualsInString,
    FormatText::SingleBrace,
    FormatText::BadConversion,
    FormatText::Unmatched,
    FormatText::ExpectedColon,
    FormatText::ToManual,
    FormatText::ToAutomatic,
    FormatText::Incomplete,
    FormatText::IncompleteKey,
];

/// The words that an exception block keeps of an error.
#[derive(Clone, Copy)]
pub(crate) struct Encoded {
    /// Never 0, which stands for an exception that was given its arguments.
    pub(crate) code: u32,
    pub(crate) a: u32,
    pub(crate) b: u32,
    /// Names, type names and keys, which the collector keeps.
    pub(crate) values: [Value; 2],
}

const LATER: [Later; 3] = [Later::Rs13, Later::Rs32, Later::Rs82];
const UNARY: [UnaryOp; 7] = [
    UnaryOp::Positive,
    UnaryOp::Negative,
    UnaryOp::Invert,
    UnaryOp::Not,
    UnaryOp::Bool,
    UnaryOp::Len,
    UnaryOp::Abs,
];
const LOAD: [LoadError; 20] = [
    LoadError::NotMpy,
    LoadError::Version,
    LoadError::NativeCode,
    LoadError::SmallIntegerSize,
    LoadError::Truncated,
    LoadError::BadNumber,
    LoadError::BadName,
    LoadError::NameTooLong,
    LoadError::NotUtf8,
    LoadError::BadConstant,
    LoadError::Complex,
    LoadError::TooDeep,
    LoadError::BadPrelude,
    LoadError::BadLineNumbers,
    LoadError::BadOpcode,
    LoadError::BadIndex,
    LoadError::BadLocal,
    LoadError::BadArgument,
    LoadError::BadJump,
    LoadError::RunsOffEnd,
];

fn position<T: PartialEq>(list: &[T], item: &T) -> u32 {
    list.iter().position(|other| other == item).unwrap_or(0) as u32
}

impl Error {
    /// The class of the exception.
    pub(crate) fn class(self) -> Value {
        match self {
            Self::MemoryError => object::MEMORY_ERROR,
            Self::StringIndexRange => object::INDEX_ERROR,
            Self::Format(_) | Self::UnknownFormat { .. } | Self::UnsupportedFormat { .. } => {
                object::VALUE_ERROR
            }
            Self::FormatNeedsDict
            | Self::NotEnoughArguments
            | Self::NotAllConverted
            | Self::CharNeeded
            | Self::IntegerNeeded => object::TYPE_ERROR,
            Self::CharOverflow => object::OVERFLOW_ERROR,
            Self::AttributesUnsupported | Self::ArrayRequired | Self::SharedView => {
                object::NOT_IMPLEMENTED_ERROR
            }
            Self::StaleShared | Self::Incompatible | Self::ViewGone | Self::ZeroStep => {
                object::VALUE_ERROR
            }
            Self::NotInSequence | Self::EmptySequence | Self::SortChanged | Self::PairLength => {
                object::VALUE_ERROR
            }
            Self::DictEmpty | Self::SetEmpty => object::KEY_ERROR,
            Self::BaseType(_)
            | Self::InitNotNone(_)
            | Self::TypeArguments
            | Self::UserType
            | Self::NotClass
            | Self::NotClassInfo
            | Self::BadType
            | Self::LayoutConflict => object::TYPE_ERROR,
            Self::MathDomain
            | Self::NegativeFactorial
            | Self::TooManyBits
            | Self::BufferTooSmall
            | Self::BadTypecode
            | Self::StructTooLarge
            | Self::JsonSyntax
            | Self::NumberTooLong
            | Self::SeparatorTooLong
            | Self::EveryRange
            | Self::Refused(_)
            | Self::SeparatorsLength(_) => object::VALUE_ERROR,
            Self::TicksOverflow => object::OVERFLOW_ERROR,
            Self::MktimeLength => object::TYPE_ERROR,
            Self::InvalidArgument | Self::Busy | Self::NotPermitted => object::OS_ERROR,
            Self::Ipc(number) => match number {
                2 => object::IPC_MISSING,
                16 => object::IPC_BUSY,
                104 => object::IPC_PEER_GONE,
                110 => object::IPC_TIMEOUT,
                _ => object::OS_ERROR,
            },
            Self::DictChanged | Self::NameTooLong => object::RUNTIME_ERROR,
            Self::PopEmpty => object::INDEX_ERROR,
            Self::NotTupleOrList(_) => object::TYPE_ERROR,
            Self::SliceStep | Self::RsplitNone => object::NOT_IMPLEMENTED_ERROR,
            Self::UnknownEncoding(_) => object::LOOKUP_ERROR,
            Self::SliceStepZero
            | Self::ByteRange
            | Self::CharRange
            | Self::EmptySeparator
            | Self::SubstringNotFound
            | Self::NonHexDigit => object::VALUE_ERROR,
            Self::StringIndex(_)
            | Self::NoEncoding
            | Self::WrongArguments
            | Self::OrdLength(_)
            | Self::JoinItem => object::TYPE_ERROR,
            Self::Recursion
            | Self::NoActiveException
            | Self::GeneratorStopIteration
            | Self::GeneratorIgnoredExit => object::RUNTIME_ERROR,
            Self::StopIteration(_) => object::STOP_ITERATION,
            Self::NameNotDefined(_) | Self::LocalUnbound => object::NAME_ERROR,
            Self::Key(_) => object::KEY_ERROR,
            Self::ZeroDivision => object::ZERO_DIVISION_ERROR,
            Self::IntOverflow
            | Self::NegativeUnsigned
            | Self::BytesOverflow(_)
            | Self::InfinityToInt => object::OVERFLOW_ERROR,
            Self::IntTooLarge => object::MEMORY_ERROR,
            Self::ZeroModulus
            | Self::NanToInt
            | Self::IntSyntax(_)
            | Self::IntBase
            | Self::FloatSyntax
            | Self::Complex
            | Self::NotBinary(_) => object::VALUE_ERROR,
            Self::CannotConvertInt(_)
            | Self::CannotConvertFloat(_)
            | Self::BufferRequired
            | Self::PowIntegers
            | Self::UnsupportedDivmod { .. }
            | Self::ExtraPositional => object::TYPE_ERROR,
            Self::Load(_)
            | Self::NegativeShift
            | Self::GeneratorRunning
            | Self::TooFewValues(_)
            | Self::TooManyValues(_) => object::VALUE_ERROR,
            Self::IndexRange(_) => object::INDEX_ERROR,
            Self::NoAttribute { .. }
            | Self::TypeNoAttribute { .. }
            | Self::Unreadable
            | Self::NoSuchAttribute => object::ATTRIBUTE_ERROR,
            Self::NotImplemented(_) => object::NOT_IMPLEMENTED_ERROR,
            Self::Raised(class) => class,
            Self::NoModule(_) | Self::CannotImportName(_) => object::IMPORT_ERROR,
            Self::UnsupportedUnary { .. }
            | Self::UnsupportedBinary { .. }
            | Self::NotIterable(_)
            | Self::NotSubscriptable(_)
            | Self::NoItemAssignment(_)
            | Self::NoItemDeletion(_)
            | Self::NoLen(_)
            | Self::IndexType { .. }
            | Self::Unhashable(_)
            | Self::SuperNotClass
            | Self::NotCallable(_)
            | Self::CannotMake(_)
            | Self::ArgumentCount { .. }
            | Self::ArgumentsMissing(_)
            | Self::ArgumentsExcess { .. }
            | Self::NoKeywords
            | Self::MultipleValues(_)
            | Self::UnexpectedKeyword(_)
            | Self::MissingPositional(_)
            | Self::MissingKeyword(_)
            | Self::MissingKeywordOnly
            | Self::NotStr(_)
            | Self::NotBytes(_)
            | Self::ExtraKeywords
            | Self::ArgumentRequired(_)
            | Self::CannotCreate(_)
            | Self::WrongArgumentType
            | Self::SendNonNone
            | Self::NotIterator(_)
            | Self::NotException => object::TYPE_ERROR,
        }
    }

    pub(crate) fn encode(self) -> Encoded {
        let new = |code, a, b, first, second| Encoded {
            code,
            a,
            b,
            values: [first, second],
        };
        let none = |code| new(code, 0, 0, Value::NULL, Value::NULL);
        let one = |code, value| new(code, 0, 0, value, Value::NULL);
        let two = |code, first, second| new(code, 0, 0, first, second);
        let count = |code, a, b| new(code, a, b, Value::NULL, Value::NULL);
        match self {
            Self::MemoryError => none(1),
            Self::Load(why) => count(2, position(&LOAD, &why), 0),
            Self::Recursion => none(3),
            Self::NameNotDefined(name) => one(4, name),
            Self::LocalUnbound => none(5),
            Self::Key(key) => one(6, key),
            Self::ZeroDivision => none(7),
            Self::NegativeShift => none(8),
            Self::UnsupportedUnary { op, operand } => {
                new(9, position(&UNARY, &op), 0, operand, Value::NULL)
            }
            Self::UnsupportedBinary { op, left, right } => new(10, op as u32, 0, left, right),
            Self::NotIterable(class) => one(11, class),
            Self::NotSubscriptable(class) => one(12, class),
            Self::NoItemAssignment(class) => one(13, class),
            Self::NoItemDeletion(class) => one(14, class),
            Self::NoLen(class) => one(15, class),
            Self::IndexType { class, given } => two(16, class, given),
            Self::IndexRange(class) => one(17, class),
            Self::Unhashable(class) => one(18, class),
            Self::NoAttribute { class, name } => two(19, class, name),
            Self::TypeNoAttribute { class, name } => two(20, class, name),
            Self::TooFewValues(n) => count(21, n, 0),
            Self::TooManyValues(n) => count(22, n, 0),
            Self::SuperNotClass => none(23),
            Self::NotCallable(class) => one(24, class),
            Self::ArgumentCount { expected, given } => count(25, expected, given),
            Self::ArgumentsMissing(n) => count(26, n, 0),
            Self::ArgumentsExcess { max, given } => count(27, max, given),
            Self::NoKeywords => none(28),
            Self::MultipleValues(name) => one(29, name),
            Self::UnexpectedKeyword(name) => one(30, name),
            Self::MissingPositional(n) => count(31, n, 0),
            Self::MissingKeyword(name) => one(32, name),
            Self::MissingKeywordOnly => none(33),
            Self::NotStr(class) => one(34, class),
            Self::ExtraKeywords => none(35),
            Self::WrongArgumentType => none(36),
            Self::NotException => none(37),
            Self::NoActiveException => none(38),
            Self::Raised(class) => one(39, class),
            Self::NotImplemented(part) => count(40, position(&LATER, &part), 0),
            Self::GeneratorRunning => none(41),
            Self::GeneratorStopIteration => none(42),
            Self::GeneratorIgnoredExit => none(43),
            Self::SendNonNone => none(44),
            Self::NotIterator(class) => one(45, class),
            Self::StopIteration(value) => one(46, value),
            Self::IntOverflow => none(47),
            Self::IntTooLarge => none(48),
            Self::ZeroModulus => none(49),
            Self::NegativeUnsigned => none(50),
            Self::BytesOverflow(n) => count(51, n, 0),
            Self::InfinityToInt => none(52),
            Self::NanToInt => none(53),
            Self::IntSyntax(base) => count(54, base, 0),
            Self::IntBase => none(55),
            Self::FloatSyntax => none(56),
            Self::Complex => none(57),
            Self::CannotConvertInt(class) => one(58, class),
            Self::CannotConvertFloat(class) => one(59, class),
            Self::BufferRequired => none(60),
            Self::NotBinary(class) => one(61, class),
            Self::PowIntegers => none(62),
            Self::UnsupportedDivmod { left, right } => two(63, left, right),
            Self::ExtraPositional => none(64),
            Self::StringIndex(class) => one(65, class),
            Self::StringIndexRange => none(66),
            Self::SliceStep => none(67),
            Self::SliceStepZero => none(68),
            Self::UnknownEncoding(name) => one(69, name),
            Self::NoEncoding => none(70),
            Self::WrongArguments => none(71),
            Self::ByteRange => none(72),
            Self::CharRange => none(73),
            Self::OrdLength(n) => count(74, n, 0),
            Self::EmptySeparator => none(75),
            Self::SubstringNotFound => none(76),
            Self::NonHexDigit => none(77),
            Self::RsplitNone => none(78),
            Self::JoinItem => none(79),
            Self::NotBytes(class) => one(80, class),
            Self::Format(text) => count(81, position(&FORMAT, &text), 0),
            Self::UnknownFormat { code, class } => new(82, u32::from(code), 0, class, Value::NULL),
            Self::UnsupportedFormat { code, index } => count(83, u32::from(code), index),
            Self::FormatNeedsDict => none(84),
            Self::NotEnoughArguments => none(85),
            Self::NotAllConverted => none(86),
            Self::CharNeeded => none(87),
            Self::IntegerNeeded => none(88),
            Self::CharOverflow => none(89),
            Self::AttributesUnsupported => none(90),
            Self::ArrayRequired => none(91),
            Self::NoModule(name) => one(92, name),
            Self::CannotImportName(name) => one(93, name),
            Self::ArgumentRequired(name) => one(94, name),
            Self::CannotCreate(name) => one(95, name),
            Self::StaleShared => none(96),
            Self::SharedView => none(97),
            Self::Incompatible => none(98),
            Self::ViewGone => none(99),
            Self::ZeroStep => none(100),
            Self::PopEmpty => none(101),
            Self::NotTupleOrList(class) => one(102, class),
            Self::NotInSequence => none(103),
            Self::EmptySequence => none(104),
            Self::SortChanged => none(105),
            Self::DictChanged => none(106),
            Self::DictEmpty => none(107),
            Self::PairLength => none(108),
            Self::SetEmpty => none(109),
            Self::BaseType(name) => one(110, name),
            Self::InitNotNone(class) => one(111, class),
            Self::TypeArguments => none(112),
            Self::UserType => none(113),
            Self::CannotMake(name) => one(134, name),
            Self::NotClass => none(114),
            Self::NotClassInfo => none(115),
            Self::BadType => none(116),
            Self::Unreadable => none(117),
            Self::NoSuchAttribute => none(118),
            Self::NameTooLong => none(119),
            Self::LayoutConflict => none(120),
            Self::MathDomain => none(121),
            Self::NegativeFactorial => none(122),
            Self::TooManyBits => none(123),
            Self::BufferTooSmall => none(124),
            Self::BadTypecode => none(125),
            Self::StructTooLarge => none(126),
            Self::TicksOverflow => none(127),
            Self::MktimeLength => none(128),
            Self::JsonSyntax => none(129),
            Self::SeparatorsLength(n) => count(130, n, 0),
            Self::InvalidArgument => none(131),
            Self::NumberTooLong => none(132),
            Self::SeparatorTooLong => none(133),
            Self::Busy => none(135),
            Self::NotPermitted => none(136),
            Self::Ipc(n) => count(137, n, 0),
            Self::EveryRange => none(138),
            Self::Refused(why) => count(139, why as u32, 0),
        }
    }

    /// The error of the words that [`Self::encode`] gave.
    pub(crate) fn decode(encoded: Encoded) -> Option<Self> {
        let Encoded {
            code,
            a,
            b,
            values: [first, second],
        } = encoded;
        Some(match code {
            1 => Self::MemoryError,
            2 => Self::Load(*LOAD.get(a as usize)?),
            3 => Self::Recursion,
            4 => Self::NameNotDefined(first),
            5 => Self::LocalUnbound,
            6 => Self::Key(first),
            7 => Self::ZeroDivision,
            8 => Self::NegativeShift,
            9 => Self::UnsupportedUnary {
                op: *UNARY.get(a as usize)?,
                operand: first,
            },
            10 => Self::UnsupportedBinary {
                op: BinaryOp::from_code(a)?,
                left: first,
                right: second,
            },
            11 => Self::NotIterable(first),
            12 => Self::NotSubscriptable(first),
            13 => Self::NoItemAssignment(first),
            14 => Self::NoItemDeletion(first),
            15 => Self::NoLen(first),
            16 => Self::IndexType {
                class: first,
                given: second,
            },
            17 => Self::IndexRange(first),
            18 => Self::Unhashable(first),
            19 => Self::NoAttribute {
                class: first,
                name: second,
            },
            20 => Self::TypeNoAttribute {
                class: first,
                name: second,
            },
            21 => Self::TooFewValues(a),
            22 => Self::TooManyValues(a),
            23 => Self::SuperNotClass,
            24 => Self::NotCallable(first),
            25 => Self::ArgumentCount {
                expected: a,
                given: b,
            },
            26 => Self::ArgumentsMissing(a),
            27 => Self::ArgumentsExcess { max: a, given: b },
            28 => Self::NoKeywords,
            29 => Self::MultipleValues(first),
            30 => Self::UnexpectedKeyword(first),
            31 => Self::MissingPositional(a),
            32 => Self::MissingKeyword(first),
            33 => Self::MissingKeywordOnly,
            34 => Self::NotStr(first),
            35 => Self::ExtraKeywords,
            36 => Self::WrongArgumentType,
            37 => Self::NotException,
            38 => Self::NoActiveException,
            39 => Self::Raised(first),
            40 => Self::NotImplemented(*LATER.get(a as usize)?),
            41 => Self::GeneratorRunning,
            42 => Self::GeneratorStopIteration,
            43 => Self::GeneratorIgnoredExit,
            44 => Self::SendNonNone,
            45 => Self::NotIterator(first),
            46 => Self::StopIteration(first),
            47 => Self::IntOverflow,
            48 => Self::IntTooLarge,
            49 => Self::ZeroModulus,
            50 => Self::NegativeUnsigned,
            51 => Self::BytesOverflow(a),
            52 => Self::InfinityToInt,
            53 => Self::NanToInt,
            54 => Self::IntSyntax(a),
            55 => Self::IntBase,
            56 => Self::FloatSyntax,
            57 => Self::Complex,
            58 => Self::CannotConvertInt(first),
            59 => Self::CannotConvertFloat(first),
            60 => Self::BufferRequired,
            61 => Self::NotBinary(first),
            62 => Self::PowIntegers,
            63 => Self::UnsupportedDivmod {
                left: first,
                right: second,
            },
            64 => Self::ExtraPositional,
            65 => Self::StringIndex(first),
            66 => Self::StringIndexRange,
            67 => Self::SliceStep,
            68 => Self::SliceStepZero,
            69 => Self::UnknownEncoding(first),
            70 => Self::NoEncoding,
            71 => Self::WrongArguments,
            72 => Self::ByteRange,
            73 => Self::CharRange,
            74 => Self::OrdLength(a),
            75 => Self::EmptySeparator,
            76 => Self::SubstringNotFound,
            77 => Self::NonHexDigit,
            78 => Self::RsplitNone,
            79 => Self::JoinItem,
            80 => Self::NotBytes(first),
            81 => Self::Format(*FORMAT.get(a as usize)?),
            82 => Self::UnknownFormat {
                code: u8::try_from(a).ok()?,
                class: first,
            },
            83 => Self::UnsupportedFormat {
                code: u8::try_from(a).ok()?,
                index: b,
            },
            84 => Self::FormatNeedsDict,
            85 => Self::NotEnoughArguments,
            86 => Self::NotAllConverted,
            87 => Self::CharNeeded,
            88 => Self::IntegerNeeded,
            89 => Self::CharOverflow,
            90 => Self::AttributesUnsupported,
            91 => Self::ArrayRequired,
            92 => Self::NoModule(first),
            93 => Self::CannotImportName(first),
            94 => Self::ArgumentRequired(first),
            95 => Self::CannotCreate(first),
            96 => Self::StaleShared,
            97 => Self::SharedView,
            98 => Self::Incompatible,
            99 => Self::ViewGone,
            100 => Self::ZeroStep,
            101 => Self::PopEmpty,
            102 => Self::NotTupleOrList(first),
            103 => Self::NotInSequence,
            104 => Self::EmptySequence,
            105 => Self::SortChanged,
            106 => Self::DictChanged,
            107 => Self::DictEmpty,
            108 => Self::PairLength,
            109 => Self::SetEmpty,
            110 => Self::BaseType(first),
            111 => Self::InitNotNone(first),
            112 => Self::TypeArguments,
            113 => Self::UserType,
            114 => Self::NotClass,
            115 => Self::NotClassInfo,
            116 => Self::BadType,
            117 => Self::Unreadable,
            118 => Self::NoSuchAttribute,
            119 => Self::NameTooLong,
            120 => Self::LayoutConflict,
            121 => Self::MathDomain,
            122 => Self::NegativeFactorial,
            123 => Self::TooManyBits,
            124 => Self::BufferTooSmall,
            125 => Self::BadTypecode,
            126 => Self::StructTooLarge,
            127 => Self::TicksOverflow,
            128 => Self::MktimeLength,
            129 => Self::JsonSyntax,
            130 => Self::SeparatorsLength(a),
            131 => Self::InvalidArgument,
            132 => Self::NumberTooLong,
            133 => Self::SeparatorTooLong,
            134 => Self::CannotMake(first),
            135 => Self::Busy,
            136 => Self::NotPermitted,
            137 => Self::Ipc(a),
            138 => Self::EveryRange,
            139 => Self::Refused(match a {
                0 => Refused::Name,
                1 => Refused::SecondService,
                2 => Refused::Value,
                3 => Refused::Timeout,
                4 => Refused::Offer,
                5 => Refused::Itself,
                6 => Refused::End,
                7 => Refused::Mode,
                8 => Refused::Size,
                9 => Refused::Count,
                10 => Refused::Full,
                11 => Refused::Unsealed,
                _ => Refused::BufferSize,
            }),
            _ => return None,
        })
    }

    /// The values that the error holds, which a collection keeps.
    pub(crate) fn values(self) -> [Value; 2] {
        self.encode().values
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_error_comes_back_from_its_words() {
        for error in [
            Error::MemoryError,
            Error::Load(LoadError::RunsOffEnd),
            Error::UnsupportedUnary {
                op: UnaryOp::Invert,
                operand: Value::NONE,
            },
            Error::UnsupportedBinary {
                op: BinaryOp::Power,
                left: Value::NONE,
                right: Value::TRUE,
            },
            Error::ArgumentsExcess { max: 2, given: 3 },
            Error::NotImplemented(Later::Rs32),
            Error::NoModule(Value::NONE),
            Error::CannotImportName(Value::TRUE),
            Error::ArgumentRequired(Value::NONE),
            Error::CannotCreate(Value::NONE),
            Error::ZeroStep,
            Error::NotTupleOrList(Value::TRUE),
            Error::BaseType(Value::NONE),
            Error::InitNotNone(Value::TRUE),
            Error::TypeArguments,
            Error::UserType,
            Error::CannotMake(Value::NONE),
            Error::NotClass,
            Error::NotClassInfo,
            Error::BadType,
            Error::Unreadable,
            Error::NoSuchAttribute,
            Error::NameTooLong,
            Error::LayoutConflict,
            Error::Format(FormatText::IncompleteKey),
            Error::UnsupportedFormat {
                code: 0xff,
                index: 7,
            },
            Error::UnknownFormat {
                code: b'd',
                class: Value::NONE,
            },
        ] {
            assert_eq!(Error::decode(error.encode()), Some(error));
        }
    }
}
