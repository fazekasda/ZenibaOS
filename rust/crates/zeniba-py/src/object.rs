//! The static objects: built-in types and functions. They are immediates that
//! index [`OBJECTS`], so they need no memory and no collection.

use crate::attribute;
use crate::builtins;
use crate::class;
use crate::dict_methods;
use crate::exception::types as exceptions;
use crate::module;
use crate::number_builtins;
use crate::ops::types;
use crate::seq_builtins;
use crate::set_methods;
use crate::system;
use crate::text_builtins;
use crate::vm::{
    Native, Step, access, compare, construct, display, fill, format_stepped, number_stepped, order,
    sequence, special, stepped, text_stepped, waiting,
};
use crate::{BinaryOp, Class, Context, Fault, Item, Later, Reply, UnaryOp, Value};

/// A unary operator, `bool` or `len` on a value of the type.
pub type UnaryFn = fn(&mut Context<'_, '_>, UnaryOp, Value) -> Result<Reply, Fault>;
/// The left operand is of the type. `BinaryOp::In` asks whether it contains the
/// right one.
pub type BinaryFn = fn(&mut Context<'_, '_>, BinaryOp, Value, Value) -> Result<Reply, Fault>;
/// The object, the index and what to do there.
pub type ItemFn = fn(&mut Context<'_, '_>, Value, Value, Item) -> Result<Reply, Fault>;
/// The item at a position and the position of the next one. Positions start at 0
/// and fit a small integer.
pub type IterateFn = fn(&mut Context<'_, '_>, Value, u32) -> Result<Option<(Value, u32)>, Fault>;
/// An attribute by its name.
pub type AttributeFn = fn(&mut Context<'_, '_>, Value, Value) -> Result<Option<Value>, Fault>;
/// Writes the value as `print` does.
pub type PrintFn = fn(&mut Context<'_, '_>, Value) -> Result<(), Fault>;
/// The hash of a key that Rust cannot hash by itself.
pub type HashFn = fn(&mut Context<'_, '_>, Value) -> Result<u32, Fault>;
/// The object, the name of an attribute and what to store, `NULL` to delete it.
pub type SetAttributeFn = fn(&mut Context<'_, '_>, Value, Value, Value) -> Result<Reply, Fault>;

/// What a type does. An operation that a type has no slot for, or whose slot
/// answers [`Reply::Unsupported`], raises the error that MicroPython raises.
pub struct Type {
    pub name: Value,
    /// The object that stands for the type.
    pub object: Value,
    /// Methods: a name and a static function, which gets the object first.
    pub members: &'static [(Value, Value)],
    pub unary: Option<UnaryFn>,
    pub binary: Option<BinaryFn>,
    pub item: Option<ItemFn>,
    pub iterate: Option<IterateFn>,
    /// Attributes that are no member.
    pub attribute: Option<AttributeFn>,
    pub set_attribute: Option<SetAttributeFn>,
    /// Attributes that MicroPython has and that the named task adds. They
    /// answer `NotImplemented`, so that `try` and `hasattr` do not take them
    /// for missing.
    pub later: Option<(Later, &'static [Value])>,
    pub print: Option<PrintFn>,
    pub hash: Option<HashFn>,
    /// Calling the type.
    pub construct: Option<&'static Builtin>,
    /// The object of a [`Stepped`] that calling the type runs, else `NULL`.
    pub construct_stepped: Value,
    /// The class that this one inherits from, `NULL` without one. Only the
    /// exception types have one now.
    pub base: Value,
}

/// A built-in function that is short for any input and needs no Python.
pub struct Builtin {
    pub name: Value,
    /// The type object of a method, whose first argument has to be of that
    /// type, else `NULL`.
    pub owner: Value,
    /// The fewest and the most arguments, which the caller checks.
    pub min: u16,
    pub max: u16,
    /// It allocates before it changes anything that Python can see.
    pub function: fn(&mut Context<'_, '_>, &[Value]) -> Result<Value, Fault>,
}

/// A built-in function on text that is short or goes on as a job (`text`).
pub struct TextFn {
    pub name: Value,
    /// As [`Builtin::owner`].
    pub owner: Value,
    pub min: u16,
    pub max: u16,
    /// It answers [`Reply::Value`] or [`Reply::Text`], and allocates before it
    /// changes anything that Python can see.
    pub(crate) function: fn(&mut Context<'_, '_>, &[Value]) -> Result<Reply, Fault>,
}

/// A built-in operation that runs in a frame of its own, step by step.
pub struct Stepped {
    pub name: Value,
    /// As [`Builtin::owner`].
    pub(crate) owner: Value,
    pub(crate) min: u16,
    pub(crate) max: u16,
    /// The slots of its frame: the arguments first, then what it keeps.
    pub(crate) slots: u16,
    pub(crate) step: fn(&mut Native<'_, '_>) -> Result<Step, Fault>,
    /// For an exception of the given class that passes through: the value that
    /// the operation ends with instead, `None` to let it pass.
    pub(crate) catch: Option<CatchFn>,
    /// Before which steps a call of [`Vm::interrupt`](crate::Vm::interrupt)
    /// may start. [`Calls::NEVER`] is right unless the frame can go on for
    /// practically ever. The frames that walk containers (`vm::compare`,
    /// `vm::display`, `vm::order`, `vm::fill`) take [`Calls::ALWAYS`]: containers that are
    /// nested in each other with shared parts make a walk exponential in their
    /// depth, and these frames read every length and item again after each step.
    pub(crate) calls: Calls,
}

/// The steps of a frame before which a call from outside may start. The call
/// runs Python, which can change what a frame reads or writes over several
/// steps, such as a `bytearray`. So a step is named here only if the frame
/// keeps no length, offset or block of such a value across it. A frame that
/// waits takes a call at any step. A `TEXT_JOB` is the one frame that is not
/// judged by this. A call starts between its steps when its operands cannot
/// change (`text::operands_are_fixed`, where a tuple of prefixes counts as
/// fixed) and the frame below it lets a call in as well.
#[derive(Clone, Copy)]
pub(crate) struct Calls(u32);

impl Calls {
    pub(crate) const NEVER: Self = Self(0);
    pub(crate) const ALWAYS: Self = Self(u32::MAX);

    /// Before these steps.
    pub(crate) const fn at(steps: &[u8]) -> Self {
        let mut bits = 0;
        let mut rest = steps;
        while let [step, more @ ..] = rest {
            bits |= 1_u32 << (*step % 32);
            rest = more;
        }
        Self(bits)
    }

    pub(crate) fn lets_in(self, step: u8) -> bool {
        step < 32 && self.0 >> step & 1 != 0 || self.0 == u32::MAX
    }
}

pub(crate) type CatchFn = fn(&mut Native<'_, '_>, Value) -> Result<Option<Value>, Fault>;

/// A static object.
pub enum Object {
    Type(&'static Type),
    Function(&'static Builtin),
    Stepped(&'static Stepped),
    Text(&'static TextFn),
}

macro_rules! objects {
    ($($(#[$only:meta])* $name:ident = $object:expr,)*) => {
        #[allow(non_camel_case_types, clippy::upper_case_acronyms, reason = "named like the constants")]
        enum Id {
            $($(#[$only])* $name,)*
        }

        /// Every static object at its number.
        pub static OBJECTS: &[Object] = &[$($(#[$only])* $object,)*];

        $($(#[$only])* pub const $name: Value = object_value(Id::$name as u32);)*
    };
}

const fn object_value(id: u32) -> Value {
    match Value::static_object(id) {
        Some(value) => value,
        None => Value::NULL,
    }
}

objects! {
    NONE_TYPE = Object::Type(&types::NONE),
    ELLIPSIS_TYPE = Object::Type(&types::ELLIPSIS),
    TYPE_TYPE = Object::Type(&types::TYPE),
    BOOL_TYPE = Object::Type(&types::BOOL),
    INT_TYPE = Object::Type(&types::INT),
    STR_TYPE = Object::Type(&types::STR),
    BYTES_TYPE = Object::Type(&types::BYTES),
    TUPLE_TYPE = Object::Type(&types::TUPLE),
    LIST_TYPE = Object::Type(&types::LIST),
    DICT_TYPE = Object::Type(&types::DICT),
    DICT_VIEW_TYPE = Object::Type(&types::DICT_VIEW),
    DICT_CLEAR = Object::Text(&dict_methods::CLEAR),
    DICT_COPY = Object::Text(&dict_methods::COPY),
    DICT_GET = Object::Text(&dict_methods::GET),
    DICT_POP = Object::Text(&dict_methods::POP),
    DICT_POPITEM = Object::Text(&dict_methods::POPITEM),
    DICT_SETDEFAULT = Object::Text(&dict_methods::SETDEFAULT),
    DICT_UPDATE = Object::Text(&dict_methods::UPDATE),
    DICT_KEYS = Object::Text(&dict_methods::KEYS),
    DICT_VALUES = Object::Text(&dict_methods::VALUES),
    DICT_ITEMS = Object::Text(&dict_methods::ITEMS),
    DICT_GETITEM = Object::Text(&dict_methods::GETITEM),
    DICT_SETITEM = Object::Text(&dict_methods::SETITEM),
    DICT_DELITEM = Object::Text(&dict_methods::DELITEM),
    DICT_FROMKEYS = Object::Text(&dict_methods::FROMKEYS),
    DICT_NEW = Object::Text(&dict_methods::NEW),
    SET_TYPE = Object::Type(&types::SET),
    FROZENSET_TYPE = Object::Type(&types::FROZENSET),
    SET_NEW = Object::Text(&set_methods::SET_NEW),
    FROZENSET_NEW = Object::Text(&set_methods::FROZENSET_NEW),
    SET_ADD = Object::Text(&set_methods::ADD),
    SET_CLEAR = Object::Text(&set_methods::CLEAR),
    SET_COPY = Object::Text(&set_methods::COPY),
    SET_DISCARD = Object::Text(&set_methods::DISCARD),
    SET_DIFFERENCE = Object::Text(&set_methods::DIFFERENCE),
    SET_DIFFERENCE_UPDATE = Object::Text(&set_methods::DIFFERENCE_UPDATE),
    SET_INTERSECTION = Object::Text(&set_methods::INTERSECTION),
    SET_INTERSECTION_UPDATE = Object::Text(&set_methods::INTERSECTION_UPDATE),
    SET_ISDISJOINT = Object::Text(&set_methods::ISDISJOINT),
    SET_ISSUBSET = Object::Text(&set_methods::ISSUBSET),
    SET_ISSUPERSET = Object::Text(&set_methods::ISSUPERSET),
    SET_POP = Object::Text(&set_methods::POP),
    SET_REMOVE = Object::Text(&set_methods::REMOVE),
    SET_SYMMETRIC_DIFFERENCE = Object::Text(&set_methods::SYMMETRIC_DIFFERENCE),
    SET_SYMMETRIC_DIFFERENCE_UPDATE = Object::Text(&set_methods::SYMMETRIC_DIFFERENCE_UPDATE),
    SET_UNION = Object::Text(&set_methods::UNION),
    SET_UPDATE = Object::Text(&set_methods::UPDATE),
    SET_CONTAINS = Object::Text(&set_methods::CONTAINS),
    FROZENSET_COPY = Object::Text(&set_methods::FROZEN_COPY),
    FROZENSET_DIFFERENCE = Object::Text(&set_methods::FROZEN_DIFFERENCE),
    FROZENSET_INTERSECTION = Object::Text(&set_methods::FROZEN_INTERSECTION),
    FROZENSET_ISDISJOINT = Object::Text(&set_methods::FROZEN_ISDISJOINT),
    FROZENSET_ISSUBSET = Object::Text(&set_methods::FROZEN_ISSUBSET),
    FROZENSET_ISSUPERSET = Object::Text(&set_methods::FROZEN_ISSUPERSET),
    FROZENSET_SYMMETRIC_DIFFERENCE = Object::Text(&set_methods::FROZEN_SYMMETRIC_DIFFERENCE),
    FROZENSET_UNION = Object::Text(&set_methods::FROZEN_UNION),
    FROZENSET_CONTAINS = Object::Text(&set_methods::FROZEN_CONTAINS),
    SLICE_TYPE = Object::Type(&types::SLICE),
    FUNCTION_TYPE = Object::Type(&types::FUNCTION),
    CLOSURE_TYPE = Object::Type(&types::CLOSURE),
    BOUND_METHOD_TYPE = Object::Type(&types::BOUND_METHOD),
    ITERATOR_TYPE = Object::Type(&types::ITERATOR),
    GENERATOR_TYPE = Object::Type(&types::GENERATOR),
    CODE_TYPE = Object::Type(&types::CODE),
    COMPILE = Object::Stepped(&crate::vm::COMPILE_FUNCTION),
    EVAL = Object::Stepped(&crate::vm::EVAL_FUNCTION),
    EXEC = Object::Stepped(&crate::vm::EXEC_FUNCTION),
    EXECFILE = Object::Stepped(&crate::vm::files::EXECFILE),
    REPL_PRINT = Object::Stepped(&crate::vm::REPL_PRINT),
    LIST_APPEND = Object::Function(&types::LIST_APPEND),
    SLICE_INDICES = Object::Function(&types::SLICE_INDICES),
    LIST_CLEAR = Object::Text(&seq_builtins::CLEAR),
    LIST_COPY = Object::Text(&seq_builtins::COPY),
    LIST_EXTEND = Object::Text(&seq_builtins::EXTEND),
    LIST_INSERT = Object::Text(&seq_builtins::INSERT),
    LIST_POP = Object::Text(&seq_builtins::POP),
    LIST_REVERSE = Object::Text(&seq_builtins::REVERSE),
    LIST_IADD = Object::Stepped(&sequence::IADD),
    LIST_EXTENDING = Object::Stepped(&sequence::EXTEND),
    CONTAINS = Object::Stepped(&sequence::CONTAINS),
    EQUAL = Object::Stepped(&compare::EQUAL),
    NOT_EQUAL = Object::Stepped(&compare::NOT_EQUAL),
    LESS = Object::Stepped(&compare::LESS),
    MORE = Object::Stepped(&compare::MORE),
    LESS_EQUAL = Object::Stepped(&compare::LESS_EQUAL),
    MORE_EQUAL = Object::Stepped(&compare::MORE_EQUAL),
    LIST_COUNT = Object::Stepped(&compare::LIST_COUNT),
    LIST_INDEX = Object::Stepped(&compare::LIST_INDEX),
    LIST_REMOVE = Object::Stepped(&compare::LIST_REMOVE),
    TUPLE_COUNT = Object::Stepped(&compare::TUPLE_COUNT),
    TUPLE_INDEX = Object::Stepped(&compare::TUPLE_INDEX),
    TUPLE_HASH = Object::Stepped(&compare::HASH),
    KEY_HASH = Object::Stepped(&compare::KEY_HASH),
    KEYED = Object::Stepped(&compare::KEYED),
    FILL = Object::Stepped(&fill::FILL),
    WRITE = Object::Stepped(&display::WRITE),
    WRITE_STR = Object::Stepped(&display::WRITE_STR),
    TEXT_CALL = Object::Stepped(&display::TEXT_CALL),
    SPECIAL = Object::Stepped(&special::SPECIAL),
    TRUTH_OF = Object::Stepped(&special::TRUTH_OF),
    START_ITERS = Object::Stepped(&special::START_ITERS),
    EQUAL_METHOD = Object::Stepped(&special::EQUAL_METHOD),
    NOT_EQUAL_METHOD = Object::Stepped(&special::NOT_EQUAL_METHOD),
    LESS_METHOD = Object::Stepped(&special::LESS_METHOD),
    MORE_METHOD = Object::Stepped(&special::MORE_METHOD),
    LESS_EQUAL_METHOD = Object::Stepped(&special::LESS_EQUAL_METHOD),
    MORE_EQUAL_METHOD = Object::Stepped(&special::MORE_EQUAL_METHOD),
    CONTAINS_METHOD = Object::Stepped(&special::CONTAINS_METHOD),
    ARITHMETIC = Object::Stepped(&special::ARITHMETIC),
    SORT = Object::Stepped(&order::SORT),
    SORTED = Object::Stepped(&order::SORTED),
    MIN = Object::Stepped(&order::MIN),
    MAX = Object::Stepped(&order::MAX),
    COLLECT = Object::Stepped(&sequence::COLLECT),
    MAPPING = Object::Stepped(&sequence::MAPPING),
    SEQ_JOB = Object::Stepped(&sequence::SEQ_JOB),
    ADAPTER_NEXT = Object::Stepped(&sequence::ADAPTER_NEXT),
    TUPLE_FROM = Object::Stepped(&sequence::TUPLE_FROM),
    TUPLE_NEW = Object::Text(&seq_builtins::TUPLE),
    ITER = Object::Function(&seq_builtins::ITER),
    RANGE_TYPE = Object::Type(&types::RANGE),
    ENUMERATE_TYPE = Object::Type(&types::ENUMERATE),
    ZIP_TYPE = Object::Type(&types::ZIP),
    MAP_TYPE = Object::Type(&types::MAP),
    FILTER_TYPE = Object::Type(&types::FILTER),
    REVERSED_TYPE = Object::Type(&types::REVERSED),
    PRINT = Object::Function(&builtins::PRINT_FUNCTION),
    OBJECT_TYPE = Object::Type(&types::OBJECT),
    PROPERTY_TYPE = Object::Type(&types::PROPERTY),
    PROPERTY_GETTER = Object::Function(&attribute::GETTER),
    PROPERTY_SETTER = Object::Function(&attribute::SETTER),
    PROPERTY_DELETER = Object::Function(&attribute::DELETER),
    STATICMETHOD_TYPE = Object::Type(&types::STATICMETHOD),
    CLASSMETHOD_TYPE = Object::Type(&types::CLASSMETHOD),
    SUPER_TYPE = Object::Type(&types::SUPER),
    CALLABLE = Object::Text(&crate::builtins::CALLABLE),
    ID = Object::Text(&crate::builtins::ID),
    GLOBALS = Object::Stepped(&crate::vm::introspect::GLOBALS),
    LOCALS = Object::Stepped(&crate::vm::introspect::LOCALS),
    DIR = Object::Stepped(&crate::vm::introspect::DIR),
    OBJECT_SETATTR = Object::Stepped(&access::OBJECT_SETATTR),
    OBJECT_DELATTR = Object::Stepped(&access::OBJECT_DELATTR),
    ACCESS = Object::Stepped(&access::ACCESS),
    GETATTR = Object::Stepped(&access::GETATTR),
    HASATTR = Object::Stepped(&access::HASATTR),
    SETATTR = Object::Stepped(&access::SETATTR),
    DELATTR = Object::Stepped(&access::DELATTR),
    OBJECT_INIT = Object::Function(&class::OBJECT_INIT),
    OBJECT_NEW = Object::Function(&class::OBJECT_NEW),
    EXCEPTION_INIT = Object::Function(&class::EXCEPTION_INIT),
    ISINSTANCE = Object::Text(&class::ISINSTANCE),
    ISSUBCLASS = Object::Text(&class::ISSUBCLASS),
    ANY_CLASS = Object::Stepped(&class::ANY_CLASS),
    ANY_MATCH = Object::Stepped(&crate::exception::ANY_MATCH),
    TYPE_CALL = Object::Text(&class::TYPE_CALL),
    SET_NAMES = Object::Stepped(&construct::SET_NAMES),
    NATIVE_INIT = Object::Stepped(&construct::NATIVE_INIT),
    BUILD_CLASS = Object::Stepped(&construct::BUILD_CLASS),
    CONSTRUCT = Object::Stepped(&construct::CONSTRUCT),
    LEN = Object::Text(&text_builtins::LEN),
    LIST_NEW = Object::Stepped(&stepped::LIST_NEW),
    SUM = Object::Stepped(&stepped::SUM),
    ANY = Object::Stepped(&stepped::ANY),
    ALL = Object::Stepped(&stepped::ALL),
    NEXT = Object::Stepped(&stepped::NEXT),
    GENERATOR_SEND = Object::Stepped(&stepped::SEND),
    GENERATOR_THROW = Object::Stepped(&stepped::THROW),
    GENERATOR_CLOSE = Object::Stepped(&stepped::CLOSE),
    INTERRUPT = Object::Stepped(&stepped::INTERRUPT),
    LAST_CALL = Object::Stepped(&stepped::LAST_CALL),
    WAIT_JOB = Object::Stepped(&waiting::FINISH),
    CALLED_NEXT_JOB = Object::Stepped(&waiting::CALLED_NEXT),
    NEXT_WAIT_JOB = Object::Stepped(&waiting::NEXT),
    SYS_EXIT = Object::Stepped(&crate::vm::system::EXIT),
    SYS_PRINT_EXCEPTION = Object::Stepped(&crate::vm::system::PRINT_EXCEPTION),
    GC_COLLECT = Object::Stepped(&crate::vm::system::COLLECT),
    GC_ENABLE = Object::Function(&system::ENABLE),
    GC_DISABLE = Object::Function(&system::DISABLE),
    GC_ISENABLED = Object::Function(&system::ISENABLED),
    GC_MEM_ALLOC = Object::Function(&system::MEM_ALLOC),
    GC_MEM_FREE = Object::Function(&system::MEM_FREE),
    GC_THRESHOLD_FN = Object::Function(&system::THRESHOLD),
    MICROPYTHON_CONST = Object::Function(&system::CONST),
    MATH_FACTORIAL = Object::Stepped(&crate::vm::library::FACTORIAL),
    RANDOM_CHOICE = Object::Stepped(&crate::vm::library::CHOICE),
    JSON_DUMP = Object::Stepped(&crate::vm::json::DUMP),
    JSON_DUMPS = Object::Stepped(&crate::vm::json::DUMPS),
    JSON_LOAD = Object::Stepped(&crate::vm::json::LOAD),
    JSON_LOADS = Object::Stepped(&crate::vm::json::LOADS),
    EXIT_MESSAGE = Object::Stepped(&crate::vm::system::EXIT_MESSAGE),
    IMPORT_STAR = Object::Stepped(&crate::vm::import::IMPORT_STAR),
    IMPORT = Object::Stepped(&crate::vm::files::IMPORT),
    BASE_EXCEPTION = Object::Type(&exceptions::BASE_EXCEPTION),
    SYSTEM_EXIT = Object::Type(&exceptions::SYSTEM_EXIT),
    KEYBOARD_INTERRUPT = Object::Type(&exceptions::KEYBOARD_INTERRUPT),
    GENERATOR_EXIT = Object::Type(&exceptions::GENERATOR_EXIT),
    EXCEPTION = Object::Type(&exceptions::EXCEPTION),
    STOP_ASYNC_ITERATION = Object::Type(&exceptions::STOP_ASYNC_ITERATION),
    STOP_ITERATION = Object::Type(&exceptions::STOP_ITERATION),
    ARITHMETIC_ERROR = Object::Type(&exceptions::ARITHMETIC_ERROR),
    OVERFLOW_ERROR = Object::Type(&exceptions::OVERFLOW_ERROR),
    ZERO_DIVISION_ERROR = Object::Type(&exceptions::ZERO_DIVISION_ERROR),
    ASSERTION_ERROR = Object::Type(&exceptions::ASSERTION_ERROR),
    ATTRIBUTE_ERROR = Object::Type(&exceptions::ATTRIBUTE_ERROR),
    EOF_ERROR = Object::Type(&exceptions::EOF_ERROR),
    IMPORT_ERROR = Object::Type(&exceptions::IMPORT_ERROR),
    LOOKUP_ERROR = Object::Type(&exceptions::LOOKUP_ERROR),
    INDEX_ERROR = Object::Type(&exceptions::INDEX_ERROR),
    KEY_ERROR = Object::Type(&exceptions::KEY_ERROR),
    MEMORY_ERROR = Object::Type(&exceptions::MEMORY_ERROR),
    NAME_ERROR = Object::Type(&exceptions::NAME_ERROR),
    OS_ERROR = Object::Type(&exceptions::OS_ERROR),
    IPC_TIMEOUT = Object::Type(&exceptions::IPC_TIMEOUT),
    IPC_PEER_GONE = Object::Type(&exceptions::IPC_PEER_GONE),
    IPC_BUSY = Object::Type(&exceptions::IPC_BUSY),
    IPC_MISSING = Object::Type(&exceptions::IPC_MISSING),
    RUNTIME_ERROR = Object::Type(&exceptions::RUNTIME_ERROR),
    NOT_IMPLEMENTED_ERROR = Object::Type(&exceptions::NOT_IMPLEMENTED_ERROR),
    SYNTAX_ERROR = Object::Type(&exceptions::SYNTAX_ERROR),
    INDENTATION_ERROR = Object::Type(&exceptions::INDENTATION_ERROR),
    TYPE_ERROR = Object::Type(&exceptions::TYPE_ERROR),
    VALUE_ERROR = Object::Type(&exceptions::VALUE_ERROR),
    UNICODE_ERROR = Object::Type(&exceptions::UNICODE_ERROR),
    FLOAT_TYPE = Object::Type(&types::FLOAT),
    LONG_JOB = Object::Stepped(&stepped::LONG_JOB),
    ABS = Object::Function(&number_builtins::ABS),
    HASH = Object::Text(&text_builtins::HASH),
    INT_FROM_BYTES = Object::Function(&number_builtins::FROM_BYTES),
    INT_TO_BYTES = Object::Function(&number_builtins::TO_BYTES),
    INT_NEW = Object::Stepped(&number_stepped::INT),
    STR_NEW = Object::Stepped(&number_stepped::STR),
    REPR = Object::Stepped(&number_stepped::REPR),
    HEX = Object::Stepped(&number_stepped::HEX),
    OCT = Object::Stepped(&number_stepped::OCT),
    BIN = Object::Stepped(&number_stepped::BIN),
    DIVMOD = Object::Stepped(&number_stepped::DIVMOD),
    POW = Object::Stepped(&number_stepped::POW),
    ROUND = Object::Stepped(&number_stepped::ROUND),
    LONG_PRINT = Object::Stepped(&number_stepped::PRINT),
    TEXT_JOB = Object::Stepped(&text_stepped::TEXT_JOB),
    BYTES_NEW = Object::Stepped(&text_stepped::BYTES),
    STR_ENCODE = Object::Text(&text_builtins::ENCODE),
    BYTES_DECODE = Object::Text(&text_builtins::DECODE),
    ORD = Object::Text(&text_builtins::ORD),
    CHR = Object::Function(&text_builtins::CHR),
    STR_FIND = Object::Text(&text_builtins::FIND[0]),
    BYTES_FIND = Object::Text(&text_builtins::FIND[1]),
    STR_RFIND = Object::Text(&text_builtins::RFIND[0]),
    BYTES_RFIND = Object::Text(&text_builtins::RFIND[1]),
    STR_INDEX = Object::Text(&text_builtins::INDEX[0]),
    BYTES_INDEX = Object::Text(&text_builtins::INDEX[1]),
    STR_RINDEX = Object::Text(&text_builtins::RINDEX[0]),
    BYTES_RINDEX = Object::Text(&text_builtins::RINDEX[1]),
    STR_COUNT = Object::Text(&text_builtins::COUNT[0]),
    BYTES_COUNT = Object::Text(&text_builtins::COUNT[1]),
    STR_STARTSWITH = Object::Text(&text_builtins::STARTSWITH[0]),
    BYTES_STARTSWITH = Object::Text(&text_builtins::STARTSWITH[1]),
    STR_ENDSWITH = Object::Text(&text_builtins::ENDSWITH[0]),
    BYTES_ENDSWITH = Object::Text(&text_builtins::ENDSWITH[1]),
    STR_STRIP = Object::Text(&text_builtins::STRIP[0]),
    BYTES_STRIP = Object::Text(&text_builtins::STRIP[1]),
    STR_LSTRIP = Object::Text(&text_builtins::LSTRIP[0]),
    BYTES_LSTRIP = Object::Text(&text_builtins::LSTRIP[1]),
    STR_RSTRIP = Object::Text(&text_builtins::RSTRIP[0]),
    BYTES_RSTRIP = Object::Text(&text_builtins::RSTRIP[1]),
    STR_SPLIT = Object::Text(&text_builtins::SPLIT[0]),
    BYTES_SPLIT = Object::Text(&text_builtins::SPLIT[1]),
    STR_RSPLIT = Object::Text(&text_builtins::RSPLIT[0]),
    BYTES_RSPLIT = Object::Text(&text_builtins::RSPLIT[1]),
    STR_SPLITLINES = Object::Text(&text_builtins::SPLITLINES[0]),
    BYTES_SPLITLINES = Object::Text(&text_builtins::SPLITLINES[1]),
    STR_REPLACE = Object::Text(&text_builtins::REPLACE[0]),
    BYTES_REPLACE = Object::Text(&text_builtins::REPLACE[1]),
    STR_PARTITION = Object::Text(&text_builtins::PARTITION[0]),
    BYTES_PARTITION = Object::Text(&text_builtins::PARTITION[1]),
    STR_RPARTITION = Object::Text(&text_builtins::RPARTITION[0]),
    BYTES_RPARTITION = Object::Text(&text_builtins::RPARTITION[1]),
    STR_CENTER = Object::Text(&text_builtins::CENTER[0]),
    BYTES_CENTER = Object::Text(&text_builtins::CENTER[1]),
    STR_LOWER = Object::Text(&text_builtins::LOWER[0]),
    BYTES_LOWER = Object::Text(&text_builtins::LOWER[1]),
    STR_UPPER = Object::Text(&text_builtins::UPPER[0]),
    BYTES_UPPER = Object::Text(&text_builtins::UPPER[1]),
    STR_ISSPACE = Object::Text(&text_builtins::ISSPACE[0]),
    BYTES_ISSPACE = Object::Text(&text_builtins::ISSPACE[1]),
    STR_ISALPHA = Object::Text(&text_builtins::ISALPHA[0]),
    BYTES_ISALPHA = Object::Text(&text_builtins::ISALPHA[1]),
    STR_ISDIGIT = Object::Text(&text_builtins::ISDIGIT[0]),
    BYTES_ISDIGIT = Object::Text(&text_builtins::ISDIGIT[1]),
    STR_ISUPPER = Object::Text(&text_builtins::ISUPPER[0]),
    BYTES_ISUPPER = Object::Text(&text_builtins::ISUPPER[1]),
    STR_ISLOWER = Object::Text(&text_builtins::ISLOWER[0]),
    BYTES_ISLOWER = Object::Text(&text_builtins::ISLOWER[1]),
    BYTES_HEX = Object::Text(&text_builtins::HEX),
    BYTES_FROMHEX = Object::Text(&text_builtins::FROMHEX),
    STR_JOIN = Object::Stepped(&text_stepped::STR_JOIN),
    BYTES_JOIN = Object::Stepped(&text_stepped::BYTES_JOIN),
    MODULO = Object::Stepped(&format_stepped::MODULO),
    STR_FORMAT = Object::Stepped(&format_stepped::STR_FORMAT),
    BYTES_FORMAT = Object::Stepped(&format_stepped::BYTES_FORMAT),
    BYTEARRAY_FORMAT = Object::Stepped(&format_stepped::BYTEARRAY_FORMAT),
    MEMORYVIEW_TYPE = Object::Type(&types::MEMORYVIEW),
    MEMORYVIEW_HEX = Object::Text(&text_builtins::HEX_VIEW),
    BYTEARRAY_TYPE = Object::Type(&types::BYTEARRAY),
    BYTEARRAY_NEW = Object::Stepped(&text_stepped::BYTEARRAY),
    BYTEARRAY_APPEND = Object::Function(&types::BYTEARRAY_APPEND),
    BYTEARRAY_EXTEND = Object::Stepped(&text_stepped::EXTEND),
    BYTEARRAY_IEXTEND = Object::Stepped(&text_stepped::INPLACE_EXTEND),
    BYTEARRAY_JOIN = Object::Stepped(&text_stepped::BYTEARRAY_JOIN),
    BYTEARRAY_DECODE = Object::Text(&text_builtins::DECODE_ARRAY),
    BYTEARRAY_HEX = Object::Text(&text_builtins::HEX_ARRAY),
    BYTEARRAY_FIND = Object::Text(&text_builtins::FIND[2]),
    BYTEARRAY_RFIND = Object::Text(&text_builtins::RFIND[2]),
    BYTEARRAY_INDEX = Object::Text(&text_builtins::INDEX[2]),
    BYTEARRAY_RINDEX = Object::Text(&text_builtins::RINDEX[2]),
    BYTEARRAY_COUNT = Object::Text(&text_builtins::COUNT[2]),
    BYTEARRAY_STARTSWITH = Object::Text(&text_builtins::STARTSWITH[2]),
    BYTEARRAY_ENDSWITH = Object::Text(&text_builtins::ENDSWITH[2]),
    BYTEARRAY_STRIP = Object::Text(&text_builtins::STRIP[2]),
    BYTEARRAY_LSTRIP = Object::Text(&text_builtins::LSTRIP[2]),
    BYTEARRAY_RSTRIP = Object::Text(&text_builtins::RSTRIP[2]),
    BYTEARRAY_SPLIT = Object::Text(&text_builtins::SPLIT[2]),
    BYTEARRAY_RSPLIT = Object::Text(&text_builtins::RSPLIT[2]),
    BYTEARRAY_SPLITLINES = Object::Text(&text_builtins::SPLITLINES[2]),
    BYTEARRAY_REPLACE = Object::Text(&text_builtins::REPLACE[2]),
    BYTEARRAY_PARTITION = Object::Text(&text_builtins::PARTITION[2]),
    BYTEARRAY_RPARTITION = Object::Text(&text_builtins::RPARTITION[2]),
    BYTEARRAY_CENTER = Object::Text(&text_builtins::CENTER[2]),
    BYTEARRAY_LOWER = Object::Text(&text_builtins::LOWER[2]),
    BYTEARRAY_UPPER = Object::Text(&text_builtins::UPPER[2]),
    BYTEARRAY_ISSPACE = Object::Text(&text_builtins::ISSPACE[2]),
    BYTEARRAY_ISALPHA = Object::Text(&text_builtins::ISALPHA[2]),
    BYTEARRAY_ISDIGIT = Object::Text(&text_builtins::ISDIGIT[2]),
    BYTEARRAY_ISUPPER = Object::Text(&text_builtins::ISUPPER[2]),
    BYTEARRAY_ISLOWER = Object::Text(&text_builtins::ISLOWER[2]),
    MODULE_TYPE = Object::Type(&module::MODULE),
    // Last, so that it moves no other number.
    #[cfg(test)]
    WAIT = Object::Stepped(&stepped::WAIT),
}

/// The static object that a value is.
pub fn static_object(value: Value) -> Option<&'static Object> {
    match value.class() {
        Class::Object(id) => OBJECTS.get(id as usize),
        _ => None,
    }
}
