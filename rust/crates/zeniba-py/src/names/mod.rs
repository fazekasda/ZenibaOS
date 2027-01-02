//! Static names: names that are immediates and need no memory.
//!
//! The first ones are MicroPython's `static_qstr_list` in its order and with its
//! numbers (`py/makeqstrdata.py`, MIT), because `.mpy` files refer to them by
//! number. Number 0 is MicroPython's null name and is not used. Our own names
//! follow and may be added in any order.

// The list is MicroPython's `static_qstr_list`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/makeqstrdata.py, MIT.
// Copyright (c) 2013-2026 Damien P. George

mod table;
#[cfg(test)]
mod tests;

pub use table::{Names, NotUtf8};

use crate::{Class, Value};

macro_rules! static_names {
    (mpy { $($mpy:ident = $mpy_text:literal,)* } own { $($own:ident = $own_text:literal,)* }) => {
        #[allow(
            non_camel_case_types,
            clippy::upper_case_acronyms,
            dead_code,
            reason = "the variants number the constants below and are named like them"
        )]
        enum Id {
            Unused,
            $($mpy,)*
            $($own,)*
        }

        /// The text of each name at its number.
        const TEXTS: &[&str] = &["", $($mpy_text,)* $($own_text,)*];
        /// How many of them are MicroPython's.
        const MPY_COUNT: usize = [$($mpy_text,)*].len();

        $(pub const $mpy: Value = name(Id::$mpy as u32);)*
        $(pub const $own: Value = name(Id::$own as u32);)*
    };
}

const fn name(id: u32) -> Value {
    match Value::static_name(id) {
        Some(value) => value,
        None => Value::NULL,
    }
}

static_names! {
    mpy {
        EMPTY = "",
        __DIR__ = "__dir__",
        NEWLINE = "\n",
        SPACE = " ",
        STAR = "*",
        SLASH = "/",
        MODULE_SCOPE = "<module>",
        UNDERSCORE = "_",
        __CALL__ = "__call__",
        __CLASS__ = "__class__",
        __DELITEM__ = "__delitem__",
        __ENTER__ = "__enter__",
        __EXIT__ = "__exit__",
        __GETATTR__ = "__getattr__",
        __GETITEM__ = "__getitem__",
        __HASH__ = "__hash__",
        __INIT__ = "__init__",
        __INT__ = "__int__",
        __ITER__ = "__iter__",
        __LEN__ = "__len__",
        __MAIN__ = "__main__",
        __MODULE__ = "__module__",
        __NAME__ = "__name__",
        __NEW__ = "__new__",
        __NEXT__ = "__next__",
        __QUALNAME__ = "__qualname__",
        __REPR__ = "__repr__",
        __SETITEM__ = "__setitem__",
        __STR__ = "__str__",
        ARITHMETIC_ERROR = "ArithmeticError",
        ASSERTION_ERROR = "AssertionError",
        ATTRIBUTE_ERROR = "AttributeError",
        BASE_EXCEPTION = "BaseException",
        EOF_ERROR = "EOFError",
        ELLIPSIS = "Ellipsis",
        EXCEPTION = "Exception",
        GENERATOR_EXIT = "GeneratorExit",
        IMPORT_ERROR = "ImportError",
        INDENTATION_ERROR = "IndentationError",
        INDEX_ERROR = "IndexError",
        KEY_ERROR = "KeyError",
        KEYBOARD_INTERRUPT = "KeyboardInterrupt",
        LOOKUP_ERROR = "LookupError",
        MEMORY_ERROR = "MemoryError",
        NAME_ERROR = "NameError",
        NONE_TYPE = "NoneType",
        NOT_IMPLEMENTED_ERROR = "NotImplementedError",
        OS_ERROR = "OSError",
        OVERFLOW_ERROR = "OverflowError",
        RUNTIME_ERROR = "RuntimeError",
        STOP_ITERATION = "StopIteration",
        SYNTAX_ERROR = "SyntaxError",
        SYSTEM_EXIT = "SystemExit",
        TYPE_ERROR = "TypeError",
        VALUE_ERROR = "ValueError",
        ZERO_DIVISION_ERROR = "ZeroDivisionError",
        ABS = "abs",
        ALL = "all",
        ANY = "any",
        APPEND = "append",
        ARGS = "args",
        BOOL = "bool",
        BUILTINS = "builtins",
        BYTEARRAY = "bytearray",
        BYTECODE = "bytecode",
        BYTES = "bytes",
        CALLABLE = "callable",
        CHR = "chr",
        CLASSMETHOD = "classmethod",
        CLEAR = "clear",
        CLOSE = "close",
        CONST = "const",
        COPY = "copy",
        COUNT = "count",
        DICT = "dict",
        DIR = "dir",
        DIVMOD = "divmod",
        END = "end",
        ENDSWITH = "endswith",
        EVAL = "eval",
        EXEC = "exec",
        EXTEND = "extend",
        FIND = "find",
        FORMAT = "format",
        FROM_BYTES = "from_bytes",
        GET = "get",
        GETATTR = "getattr",
        GLOBALS = "globals",
        HASATTR = "hasattr",
        HASH = "hash",
        ID = "id",
        INDEX = "index",
        INSERT = "insert",
        INT = "int",
        ISALPHA = "isalpha",
        ISDIGIT = "isdigit",
        ISINSTANCE = "isinstance",
        ISLOWER = "islower",
        ISSPACE = "isspace",
        ISSUBCLASS = "issubclass",
        ISUPPER = "isupper",
        ITEMS = "items",
        ITER = "iter",
        JOIN = "join",
        KEY = "key",
        KEYS = "keys",
        LEN = "len",
        LIST = "list",
        LITTLE = "little",
        LOCALS = "locals",
        LOWER = "lower",
        LSTRIP = "lstrip",
        MAIN = "main",
        MAP = "map",
        MICROPYTHON = "micropython",
        NEXT = "next",
        OBJECT = "object",
        OPEN = "open",
        ORD = "ord",
        POP = "pop",
        POPITEM = "popitem",
        POW = "pow",
        PRINT = "print",
        RANGE = "range",
        READ = "read",
        READINTO = "readinto",
        READLINE = "readline",
        REMOVE = "remove",
        REPLACE = "replace",
        REPR = "repr",
        REVERSE = "reverse",
        RFIND = "rfind",
        RINDEX = "rindex",
        ROUND = "round",
        RSPLIT = "rsplit",
        RSTRIP = "rstrip",
        SELF = "self",
        SEND = "send",
        SEP = "sep",
        SET = "set",
        SETATTR = "setattr",
        SETDEFAULT = "setdefault",
        SORT = "sort",
        SORTED = "sorted",
        SPLIT = "split",
        START = "start",
        STARTSWITH = "startswith",
        STATICMETHOD = "staticmethod",
        STEP = "step",
        STOP = "stop",
        STR = "str",
        STRIP = "strip",
        SUM = "sum",
        SUPER = "super",
        THROW = "throw",
        TO_BYTES = "to_bytes",
        TUPLE = "tuple",
        TYPE = "type",
        UPDATE = "update",
        UPPER = "upper",
        UTF_8 = "utf-8",
        VALUE = "value",
        VALUES = "values",
        WRITE = "write",
        ZIP = "zip",
    }
    own {
        A = "A",
        B = "B",
        C = "C",
        UP = "UP",
        DOWN = "DOWN",
        PRESS = "PRESS",
        RELEASE = "RELEASE",
        TICK = "TICK",
        EVENTS_TYPE = "Events",
        ZENIBA = "zeniba",
        EVENTS_FN = "events",
        NOTIFY = "notify",
        ON_EXIT = "on_exit",
        IPC_TIMEOUT = "Timeout",
        IPC_PEER_GONE = "PeerGone",
        IPC_BUSY = "Busy",
        IPC_MISSING = "Missing",
        IPC = "ipc",
        READY = "READY",
        SERVICE_TYPE = "Service",
        CALL_TYPE = "Call",
        SUBSCRIPTION_TYPE = "Subscription",
        SERVE = "serve",
        SUBSCRIBE = "subscribe",
        PUBLISH = "publish",
        UNPUBLISH = "unpublish",
        REQUEST = "request",
        RECV = "recv",
        REPLY = "reply",
        DRAW = "draw",
        FRAME_FN = "frame",
        FRAME_TYPE = "Frame",
        RGB = "rgb",
        BLACK = "BLACK",
        WHITE = "WHITE",
        RED = "RED",
        GREEN = "GREEN",
        BLUE = "BLUE",
        YELLOW = "YELLOW",
        FILL_RECT = "fill_rect",
        TEXT = "text",
        PRESENT = "present",
        WIDTH = "width",
        HEIGHT = "height",
        __ABS__ = "__abs__",
        __ADD__ = "__add__",
        DELATTR = "delattr",
        PROPERTY = "property",
        GETTER = "getter",
        SETTER = "setter",
        DELETER = "deleter",
        DOC = "doc",
        __SETATTR__ = "__setattr__",
        __DELATTR__ = "__delattr__",
        __SET_NAME__ = "__set_name__",
        __GET__ = "__get__",
        __SET__ = "__set__",
        __DELETE__ = "__delete__",
        __BASES__ = "__bases__",
        __BUILD_CLASS__ = "__build_class__",
        __BOOL__ = "__bool__",
        __REVERSED__ = "__reversed__",
        __CONTAINS__ = "__contains__",
        __DICT__ = "__dict__",
        __EQ__ = "__eq__",
        __GE__ = "__ge__",
        __GT__ = "__gt__",
        __INVERT__ = "__invert__",
        __LE__ = "__le__",
        __LT__ = "__lt__",
        __NE__ = "__ne__",
        __NEG__ = "__neg__",
        __POS__ = "__pos__",
        __SUB__ = "__sub__",
        __FLOAT__ = "__float__",
        __OR__ = "__or__",
        __XOR__ = "__xor__",
        __AND__ = "__and__",
        __LSHIFT__ = "__lshift__",
        __RSHIFT__ = "__rshift__",
        __MUL__ = "__mul__",
        __MATMUL__ = "__matmul__",
        __FLOORDIV__ = "__floordiv__",
        __TRUEDIV__ = "__truediv__",
        __MOD__ = "__mod__",
        __DIVMOD__ = "__divmod__",
        __POW__ = "__pow__",
        __ROR__ = "__ror__",
        __RXOR__ = "__rxor__",
        __RAND__ = "__rand__",
        __RLSHIFT__ = "__rlshift__",
        __RRSHIFT__ = "__rrshift__",
        __RADD__ = "__radd__",
        __RSUB__ = "__rsub__",
        __RMUL__ = "__rmul__",
        __RMATMUL__ = "__rmatmul__",
        __RFLOORDIV__ = "__rfloordiv__",
        __RTRUEDIV__ = "__rtruediv__",
        __RMOD__ = "__rmod__",
        __RPOW__ = "__rpow__",
        __IADD__ = "__iadd__",
        __ISUB__ = "__isub__",
        NOT_IMPLEMENTED = "NotImplemented",
        ENUMERATE = "enumerate",
        FILTER = "filter",
        REVERSED = "reversed",
        ITERABLE = "iterable",
        DEFAULT = "default",
        MAX = "max",
        MIN = "min",
        DICT_VIEW = "dict_view",
        BIN = "bin",
        OCT = "oct",
        BYTEORDER = "byteorder",
        LENGTH = "length",
        SIGNED = "signed",
        FLOAT = "float",
        BOUND_METHOD = "bound_method",
        FUNCTION = "function",
        ITERATOR = "iterator",
        SLICE = "slice",
        CLOSURE = "closure",
        ADD = "add",
        CENTER = "center",
        FILE = "file",
        DECODE = "decode",
        DIFFERENCE = "difference",
        DIFFERENCE_UPDATE = "difference_update",
        DISCARD = "discard",
        __GLOBALS__ = "__globals__",
        ENCODE = "encode",
        FROMHEX = "fromhex",
        MEMORYVIEW = "memoryview",
        ITEMSIZE = "itemsize",
        FROMKEYS = "fromkeys",
        HEX = "hex",
        INDICES = "indices",
        INTERSECTION = "intersection",
        INTERSECTION_UPDATE = "intersection_update",
        ISDISJOINT = "isdisjoint",
        ISSUBSET = "issubset",
        ISSUPERSET = "issuperset",
        PARTITION = "partition",
        RPARTITION = "rpartition",
        SPLITLINES = "splitlines",
        SYMMETRIC_DIFFERENCE = "symmetric_difference",
        SYMMETRIC_DIFFERENCE_UPDATE = "symmetric_difference_update",
        GENERATOR = "generator",
        LAMBDA_SCOPE = "<lambda>",
        LISTCOMP_SCOPE = "<listcomp>",
        DICTCOMP_SCOPE = "<dictcomp>",
        SETCOMP_SCOPE = "<setcomp>",
        GENEXPR_SCOPE = "<genexpr>",
        UNION = "union",
        STOP_ASYNC_ITERATION = "StopAsyncIteration",
        UNICODE_ERROR = "UnicodeError",
        ERRNO = "errno",
        __TRACEBACK__ = "__traceback__",
        KEEPENDS = "keepends",
        MODULE = "module",
        NET = "net",
        WIFI = "wifi",
        NET_WIFI = "net.wifi",
        FROZENSET = "frozenset",
        CODE = "code",
        COMPILE = "compile",
        EXECFILE = "execfile",
        __ALL__ = "__all__",
        __FILE__ = "__file__",
        __PATH__ = "__path__",
        __IMPORT__ = "__import__",
        STRING_SOURCE = "<string>",
        __REPL_PRINT__ = "__repl_print__",
        SYS = "sys",
        GC = "gc",
        ARGV = "argv",
        PATH = "path",
        MODULES = "modules",
        EXIT = "exit",
        IMPLEMENTATION = "implementation",
        MAXSIZE = "maxsize",
        PLATFORM = "platform",
        PRINT_EXCEPTION = "print_exception",
        VERSION = "version",
        VERSION_INFO = "version_info",
        NAME = "name",
        _MACHINE = "_machine",
        _MPY = "_mpy",
        PREVIEW = "preview",
        SYS_IMPLEMENTATION = "sys.implementation",
        COLLECT = "collect",
        ENABLE = "enable",
        DISABLE = "disable",
        ISENABLED = "isenabled",
        THRESHOLD = "threshold",
        MEM_FREE = "mem_free",
        MEM_ALLOC = "mem_alloc",
        SAMPLE = "sample",
        ACOS = "acos",
        ACOSH = "acosh",
        ASIN = "asin",
        ASINH = "asinh",
        ATAN = "atan",
        ATAN2 = "atan2",
        ATANH = "atanh",
        CALCSIZE = "calcsize",
        CEIL = "ceil",
        CHOICE = "choice",
        COPYSIGN = "copysign",
        COS = "cos",
        COSH = "cosh",
        DEGREES = "degrees",
        MATH_E = "e",
        ERF = "erf",
        ERFC = "erfc",
        EXP = "exp",
        EXPM1 = "expm1",
        FABS = "fabs",
        FACTORIAL = "factorial",
        FLOOR = "floor",
        FMOD = "fmod",
        FREXP = "frexp",
        GAMMA = "gamma",
        GETRANDBITS = "getrandbits",
        GMTIME = "gmtime",
        INF = "inf",
        ISCLOSE = "isclose",
        ISFINITE = "isfinite",
        ISINF = "isinf",
        ISNAN = "isnan",
        LDEXP = "ldexp",
        LGAMMA = "lgamma",
        LOCALTIME = "localtime",
        LOG = "log",
        LOG10 = "log10",
        LOG2 = "log2",
        MATH = "math",
        MKTIME = "mktime",
        MODF = "modf",
        NAN = "nan",
        PACK = "pack",
        PACK_INTO = "pack_into",
        MATH_PI = "pi",
        RADIANS = "radians",
        RANDINT = "randint",
        RANDOM = "random",
        RANDRANGE = "randrange",
        SEED = "seed",
        SIN = "sin",
        SINH = "sinh",
        SLEEP = "sleep",
        SLEEP_MS = "sleep_ms",
        SLEEP_US = "sleep_us",
        SQRT = "sqrt",
        STRUCT = "struct",
        TAN = "tan",
        TANH = "tanh",
        TAU = "tau",
        TICKS_ADD = "ticks_add",
        TICKS_CPU = "ticks_cpu",
        TICKS_DIFF = "ticks_diff",
        TICKS_MS = "ticks_ms",
        TICKS_US = "ticks_us",
        TIME = "time",
        TIME_NS = "time_ns",
        TRUNC = "trunc",
        UNIFORM = "uniform",
        UNPACK = "unpack",
        UNPACK_FROM = "unpack_from",
        JSON = "json",
        DUMP = "dump",
        DUMPS = "dumps",
        LOAD = "load",
        LOADS = "loads",
        SEPARATORS = "separators",
    }
}

/// The largest static number that a `.mpy` file may use. Numbers above it are
/// our own names, which have no fixed order.
pub const MPY_NAME_MAX: u32 = MPY_COUNT as u32;

/// The static name with a number from a `.mpy` file, 1 to [`MPY_NAME_MAX`].
pub fn mpy_name(id: u32) -> Option<Value> {
    if id == 0 || id > MPY_NAME_MAX {
        return None;
    }
    Value::static_name(id)
}

/// The number of names, and one more than the largest number.
const NAME_COUNT: usize = TEXTS.len();

/// The numbers of the names, ordered by their text, for binary search.
static BY_TEXT: [u16; NAME_COUNT - 1] = sorted_ids();

#[allow(
    clippy::indexing_slicing,
    reason = "the loop condition keeps the index in range"
)]
const fn less(a: &[u8], b: &[u8]) -> bool {
    let mut i = 0;
    while i < a.len() && i < b.len() {
        if a[i] != b[i] {
            return a[i] < b[i];
        }
        i += 1;
    }
    a.len() < b.len()
}

#[allow(
    clippy::indexing_slicing,
    reason = "evaluated by the compiler, which rejects an index out of range"
)]
const fn sorted_ids() -> [u16; NAME_COUNT - 1] {
    let mut ids = [0; NAME_COUNT - 1];
    let mut n = 0;
    while n < ids.len() {
        // Number 0 is not a name.
        let id = n + 1;
        let mut at = n;
        while at > 0 && less(TEXTS[id].as_bytes(), TEXTS[ids[at - 1] as usize].as_bytes()) {
            ids[at] = ids[at - 1];
            at -= 1;
        }
        ids[at] = id as u16;
        n += 1;
    }
    ids
}

/// The text of a static name. `None` for 0 and for a number with no name.
pub fn static_text(id: u32) -> Option<&'static [u8]> {
    if id == 0 {
        return None;
    }
    TEXTS.get(id as usize).map(|text| text.as_bytes())
}

/// The static name with this text. For constants only: there a text that is
/// not in the list above does not compile. At run time it would panic.
#[allow(
    clippy::indexing_slicing,
    clippy::panic,
    reason = "for constants, where the compiler rejects both"
)]
pub const fn required(text: &str) -> Value {
    let mut id = 1;
    while id < NAME_COUNT {
        // The lengths first, which keeps a large table within what the
        // compiler allows one constant to do.
        if TEXTS[id].len() == text.len()
            && !less(TEXTS[id].as_bytes(), text.as_bytes())
            && !less(text.as_bytes(), TEXTS[id].as_bytes())
        {
            return name(id as u32);
        }
        id += 1;
    }
    panic!("a name of a module is missing in the list of static names")
}

/// The static name with this text, by binary search.
pub fn find_static(text: &[u8]) -> Option<Value> {
    let at = BY_TEXT
        .binary_search_by(|&id| static_text(u32::from(id)).unwrap_or_default().cmp(text))
        .ok()?;
    Value::static_name(u32::from(*BY_TEXT.get(at)?))
}

/// Whether the static name `inner` is `outer`, a dot and `key`.
#[allow(
    clippy::indexing_slicing,
    reason = "evaluated by the compiler, which rejects an index out of range"
)]
pub(crate) const fn is_inner(inner: Value, outer: Value, key: Value) -> bool {
    let (Class::Name(inner), Class::Name(outer), Class::Name(key)) =
        (inner.class(), outer.class(), key.class())
    else {
        return false;
    };
    let inner = TEXTS[inner as usize].as_bytes();
    let outer = TEXTS[outer as usize].as_bytes();
    let key = TEXTS[key as usize].as_bytes();
    if inner.len() != outer.len() + 1 + key.len() || inner[outer.len()] != b'.' {
        return false;
    }
    let mut at = 0;
    while at < outer.len() {
        if inner[at] != outer[at] {
            return false;
        }
        at += 1;
    }
    let mut at = 0;
    while at < key.len() {
        if inner[outer.len() + 1 + at] != key[at] {
            return false;
        }
        at += 1;
    }
    true
}

/// FNV-1a over MicroPython's names, each followed by a 0 byte.
#[allow(
    clippy::indexing_slicing,
    reason = "evaluated by the compiler, which rejects an index out of range"
)]
const fn mpy_checksum() -> u32 {
    let mut sum: u32 = 0x811c_9dc5;
    let mut id = 1;
    while id <= MPY_COUNT {
        let text = TEXTS[id].as_bytes();
        let mut i = 0;
        while i <= text.len() {
            let byte = if i < text.len() { text[i] } else { 0 };
            sum = (sum ^ byte as u32).wrapping_mul(0x0100_0193);
            i += 1;
        }
        id += 1;
    }
    sum
}

// A `.mpy` file refers to these names by number, so neither their order nor
// their count may change. The figures were computed from `static_qstr_list`.
const _: () = {
    assert!(MPY_COUNT == 165);
    assert!(Id::ZIP as usize == MPY_COUNT);
    assert!(mpy_checksum() == 0x6713_2370);
    assert!(NAME_COUNT <= u16::MAX as usize);
};

// No text has two numbers.
#[allow(
    clippy::indexing_slicing,
    reason = "evaluated by the compiler, which rejects an index out of range"
)]
const _: () = {
    let mut i = 1;
    while i < BY_TEXT.len() {
        assert!(less(
            TEXTS[BY_TEXT[i - 1] as usize].as_bytes(),
            TEXTS[BY_TEXT[i] as usize].as_bytes()
        ));
        i += 1;
    }
};
