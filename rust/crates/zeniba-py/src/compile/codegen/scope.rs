//! Scopes and their names (`py/scope.c`, and the name rules of
//! `py/compile.c` and `py/emitcommon.c`).
//!
//! A scope is a block of values. Its names are a dictionary from the name to a
//! small integer with the kind, the flags and the number of the local. The
//! dictionary keeps the order of insertion, which is the order of the locals.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/scope.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

#[cfg(test)]
extern crate std;

use super::block::{get, number, set, set_number};
use super::comp::NAMES_PIECE;
use crate::heap::{Heap, Kind};
use crate::host::WORDS_PER_FUEL;
use crate::string::str_bytes;
use crate::{Fault, Value, dict};

// The values of the block of a scope.
pub(super) const KIND: usize = 0;
/// The index of the outer scope, or the module's own number 0 for it, which
/// [`parent`] tells apart.
const PARENT: usize = 1;
/// The tree of the scope.
pub(super) const NODE: usize = 2;
pub(super) const NAME: usize = 3;
/// `MP_SCOPE_FLAG_*`.
pub(super) const FLAGS: usize = 4;
pub(super) const POS_ONLY: usize = 5;
pub(super) const POS: usize = 6;
pub(super) const KWONLY: usize = 7;
pub(super) const DEF_POS: usize = 8;
pub(super) const LOCALS: usize = 9;
pub(super) const STACK: usize = 10;
pub(super) const EXC_STACK: usize = 11;
const IDS: usize = 12;
/// Two entries of the names whose places are exchanged, equal without any.
const SWAP_A: usize = 13;
const SWAP_B: usize = 14;
/// The `bytes` of the function.
pub(super) const CODE: usize = 15;
/// The indices of the scopes of the functions that it makes.
pub(super) const CHILDREN: usize = 16;
pub(super) const CHILD_COUNT: usize = 17;
const FIELDS: usize = 18;

/// The largest number of a local, which the packed form of a name holds.
const MAX_LOCAL: usize = 0xffff;

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub(super) enum ScopeKind {
    Module,
    Class,
    Lambda,
    ListComp,
    DictComp,
    SetComp,
    GenExpr,
    Function,
}

const SCOPE_KINDS: [ScopeKind; 8] = [
    ScopeKind::Module,
    ScopeKind::Class,
    ScopeKind::Lambda,
    ScopeKind::ListComp,
    ScopeKind::DictComp,
    ScopeKind::SetComp,
    ScopeKind::GenExpr,
    ScopeKind::Function,
];

impl ScopeKind {
    /// `SCOPE_IS_FUNC_LIKE`.
    pub fn is_function_like(self) -> bool {
        self >= Self::Lambda
    }

    /// The name of a scope that its tree does not name.
    pub fn simple_name(self) -> Value {
        use crate::names;
        match self {
            Self::Module => names::MODULE_SCOPE,
            Self::Lambda => names::LAMBDA_SCOPE,
            Self::ListComp => names::LISTCOMP_SCOPE,
            Self::DictComp => names::DICTCOMP_SCOPE,
            Self::SetComp => names::SETCOMP_SCOPE,
            Self::GenExpr => names::GENEXPR_SCOPE,
            Self::Class | Self::Function => Value::NULL,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum IdKind {
    Undecided,
    GlobalImplicit,
    GlobalImplicitAssigned,
    GlobalExplicit,
    /// Written and read by the function only.
    Local,
    /// A local that the functions inside use.
    Cell,
    /// A local of an outer function.
    Free,
}

const ID_KINDS: [IdKind; 7] = [
    IdKind::Undecided,
    IdKind::GlobalImplicit,
    IdKind::GlobalImplicitAssigned,
    IdKind::GlobalExplicit,
    IdKind::Local,
    IdKind::Cell,
    IdKind::Free,
];

/// `ID_FLAG_*`.
pub(super) const IS_PARAM: u8 = 1;
pub(super) const IS_STAR_PARAM: u8 = 2;
pub(super) const IS_DBL_STAR_PARAM: u8 = 4;

/// What a scope knows of a name.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct Id {
    pub kind: IdKind,
    pub flags: u8,
    pub local: usize,
}

impl Id {
    pub fn new(kind: IdKind) -> Self {
        Self {
            kind,
            flags: 0,
            local: 0,
        }
    }

    fn pack(self) -> Result<Value, Fault> {
        if self.local > MAX_LOCAL {
            return Err(Fault::Corrupt);
        }
        let bits = self.kind as usize | usize::from(self.flags) << 3 | self.local << 6;
        super::block::int(bits)
    }

    fn unpack(value: Value) -> Result<Self, Fault> {
        let bits = value.as_int().ok_or(Fault::Corrupt)?.cast_unsigned() as usize;
        Ok(Self {
            kind: *ID_KINDS.get(bits & 7).ok_or(Fault::Corrupt)?,
            flags: (bits >> 3 & 7) as u8,
            local: bits >> 6,
        })
    }
}

/// A new scope. `parent` is the index of the outer one, none for the module.
pub(super) fn new_scope(
    heap: &mut Heap<'_>,
    kind: ScopeKind,
    parent: Option<usize>,
    node: Value,
    name: Value,
) -> Result<Value, Fault> {
    let scope = heap.alloc(Kind::Values, FIELDS)?;
    let ids = dict::new_dict(heap)?;
    let zero = [
        FLAGS,
        POS_ONLY,
        POS,
        KWONLY,
        DEF_POS,
        LOCALS,
        STACK,
        EXC_STACK,
        SWAP_A,
        SWAP_B,
        CHILD_COUNT,
    ];
    for field in zero {
        set_number(heap, scope, field, 0)?;
    }
    set_number(heap, scope, KIND, kind as usize)?;
    // The module's index is 0, so 0 stands for no parent.
    set_number(heap, scope, PARENT, parent.map_or(0, |p| p + 1))?;
    set(heap, scope, NODE, node)?;
    set(heap, scope, NAME, name)?;
    set(heap, scope, IDS, ids)?;
    Ok(scope)
}

pub(super) fn kind(heap: &Heap<'_>, scope: Value) -> Result<ScopeKind, Fault> {
    SCOPE_KINDS
        .get(number(heap, scope, KIND)?)
        .copied()
        .ok_or(Fault::Corrupt)
}

/// The index of the outer scope.
pub(super) fn parent(heap: &Heap<'_>, scope: Value) -> Result<Option<usize>, Fault> {
    Ok(number(heap, scope, PARENT)?.checked_sub(1))
}

/// The number of names.
pub(super) fn id_count(heap: &Heap<'_>, scope: Value) -> Result<usize, Fault> {
    dict::len(heap, get(heap, scope, IDS)?)
}

/// The fuel at which a walk over names ends its task. A name has up to 255
/// bytes, so their number alone does not bound the work.
pub(super) const NAMES_FUEL: u32 = 128;

/// The fuel of what the dictionaries have read since `from` words were counted.
pub(super) fn names_read(heap: &Heap<'_>, from: usize) -> u32 {
    let words = heap.read_pending().saturating_sub(from);
    u32::try_from(words / WORDS_PER_FUEL).unwrap_or(u32::MAX / 2)
}

/// The fuel for looking a name up among those of a scope, for the hash of its
/// bytes. What the dictionary then reads it counts itself.
pub(super) fn lookup_fuel(heap: &Heap<'_>, name: Value) -> Result<u32, Fault> {
    let len = str_bytes(heap, name)?.len();
    #[cfg(test)]
    BYTES_LOOKED_UP.with(|bytes| bytes.set(bytes.get() + len));
    let fuel = len / 32;
    Ok(1 + u32::try_from(fuel).map_err(|_| Fault::Corrupt)?)
}

// For the tests of the work of one step.
#[cfg(test)]
std::thread_local! {
    pub(super) static NAMES_READ: core::cell::Cell<usize> = const { core::cell::Cell::new(0) };
    pub(super) static BYTES_LOOKED_UP: core::cell::Cell<usize> =
        const { core::cell::Cell::new(0) };
}

/// The name and what is known of it at a place in the order of the names,
/// which [`compute_things`] may have changed.
pub(super) fn id_at(heap: &Heap<'_>, scope: Value, at: usize) -> Result<(Value, Id), Fault> {
    #[cfg(test)]
    NAMES_READ.with(|read| read.set(read.get() + 1));
    let a = number(heap, scope, SWAP_A)?;
    let b = number(heap, scope, SWAP_B)?;
    let entry = if at == a {
        b
    } else if at == b {
        a
    } else {
        at
    };
    let (name, packed) = dict::entry_at(heap, get(heap, scope, IDS)?, entry)?;
    Ok((name, Id::unpack(packed)?))
}

pub(super) fn find(heap: &Heap<'_>, scope: Value, name: Value) -> Result<Option<Id>, Fault> {
    match dict::get(heap, get(heap, scope, IDS)?, name)? {
        Some(packed) => Id::unpack(packed).map(Some),
        None => Ok(None),
    }
}

/// Stores a name. `false` while the dictionary of the names grows: the same
/// call has to be repeated.
pub(super) fn put(heap: &mut Heap<'_>, scope: Value, name: Value, id: Id) -> Result<bool, Fault> {
    let ids = get(heap, scope, IDS)?;
    dict::set_step(heap, ids, name, id.pack()?)
}

/// `scope_find_or_add_id`. `None` means that the call has to be repeated.
pub(super) fn find_or_add(
    heap: &mut Heap<'_>,
    scope: Value,
    name: Value,
    kind: IdKind,
) -> Result<Option<Id>, Fault> {
    if let Some(id) = find(heap, scope, name)? {
        return Ok(Some(id));
    }
    let id = Id::new(kind);
    Ok(put(heap, scope, name, id)?.then_some(id))
}

/// `mp_emit_common_get_id_for_modification`: a store or a delete makes a local
/// in a function.
pub(super) fn modify(heap: &mut Heap<'_>, scope: Value, name: Value) -> Result<bool, Fault> {
    let Some(mut id) = find_or_add(heap, scope, name, IdKind::GlobalImplicit)? else {
        return Ok(false);
    };
    if id.kind != IdKind::GlobalImplicit {
        return Ok(true);
    }
    id.kind = if kind(heap, scope)?.is_function_like() {
        IdKind::Local
    } else {
        IdKind::GlobalImplicitAssigned
    };
    put(heap, scope, name, id)
}

/// The walks of [`compute_things`]: the free variables, which come first and in
/// the order of the outer scope, the fast locals, then the cells, the last one.
const FREE: usize = 0;
const FAST: usize = 1;
pub(super) const NUMBERED: usize = 3;

/// How far [`compute_things`] is.
#[derive(Clone, Copy)]
pub(super) struct Numbering {
    /// The walk, and the name in it.
    pub walk: usize,
    pub at: usize,
    /// The free variables found, and the next number of a local.
    pub free: usize,
    pub locals: usize,
}

/// The numbers of the locals: `scope_compute_things`, part of one walk in a
/// call, at most [`NAMES_PIECE`] names and about [`NAMES_FUEL`] for their
/// lookups, which is added to `cost`. It allocates nothing, and doing a piece
/// again gives the same. `None` means that the numbers do not fit the prelude.
pub(super) fn compute_things(
    heap: &mut Heap<'_>,
    scope: Value,
    outer: Option<Value>,
    mut done: Numbering,
    cost: &mut u32,
) -> Result<Option<Numbering>, Fault> {
    let kind = kind(heap, scope)?;
    let flags = number(heap, scope, FLAGS)?;
    if done.walk == FREE && done.at == 0 && flags & usize::from(crate::code::VARARGS) != 0 {
        swap_star(heap, scope)?;
    }

    let walked = if done.walk == FREE {
        outer
    } else {
        Some(scope)
    };
    let count = match walked {
        Some(walked) => id_count(heap, walked)?,
        None => 0,
    };
    let end = count.min(done.at + NAMES_PIECE);
    let (mut at, mut spent) = (done.at, 0);
    let read = heap.read_pending();
    while at < end && spent + names_read(heap, read) < NAMES_FUEL {
        let walked = walked.ok_or(Fault::Corrupt)?;
        let (name, mut id) = id_at(heap, walked, at)?;
        at += 1;
        match done.walk {
            FREE => {
                if !matches!(id.kind, IdKind::Cell | IdKind::Free) {
                    continue;
                }
                // It is looked up here and again where it is replaced.
                let fuel = lookup_fuel(heap, name)?;
                spent += fuel;
                *cost += fuel;
                match find(heap, scope, name)? {
                    Some(own) if own.kind == IdKind::Free => id = own,
                    _ => continue,
                }
                id.local = done.free;
                done.free += 1;
            }
            FAST => {
                if kind == ScopeKind::Class && name == crate::names::__CLASS__ {
                    // It takes no local of its own; if it is used it becomes a
                    // cell. What stores to it all the same uses the first one
                    // after the free variables.
                    id.local = done.free;
                } else {
                    if kind.is_function_like() && id.kind == IdKind::GlobalImplicit {
                        id.kind = IdKind::GlobalExplicit;
                    }
                    // Parameters always count for a local, also as cells.
                    if id.kind == IdKind::Local || id.flags & IS_PARAM != 0 {
                        id.local = done.locals;
                        done.locals += 1;
                    }
                }
            }
            // The cells come after the fast locals. Parameters stay at the
            // start, also if they are cells.
            _ => {
                if id.kind != IdKind::Cell || id.flags & IS_PARAM != 0 {
                    continue;
                }
                id.local = done.locals;
                done.locals += 1;
            }
        }
        let fuel = lookup_fuel(heap, name)?;
        spent += fuel;
        *cost += fuel;
        if !replace(heap, scope, name, id)? {
            return Ok(None);
        }
    }
    done.at = at;
    if at >= count {
        if done.walk == FREE {
            done.locals = done.free;
        }
        (done.walk, done.at) = (done.walk + 1, 0);
    }
    Ok(Some(done))
}

/// Stores the counts after the last walk. `false` means that they do not fit
/// the prelude.
pub(super) fn set_numbers(
    heap: &mut Heap<'_>,
    scope: Value,
    done: Numbering,
) -> Result<bool, Fault> {
    // The free variables are passed in as positional arguments that have no
    // name.
    for field in [POS_ONLY, POS] {
        let n = number(heap, scope, field)?;
        set_number(heap, scope, field, n + done.free)?;
    }
    set_number(heap, scope, LOCALS, done.locals)?;
    Ok(done.locals <= MAX_LOCAL)
}

/// Replaces what is known of a name that is there, which allocates nothing.
/// `false` if the number of the local does not fit.
fn replace(heap: &mut Heap<'_>, scope: Value, name: Value, id: Id) -> Result<bool, Fault> {
    if id.local > MAX_LOCAL {
        return Ok(false);
    }
    if put(heap, scope, name, id)? {
        Ok(true)
    } else {
        Err(Fault::Corrupt)
    }
}

/// MicroPython puts the `*x` parameter after all others except `**y`.
fn swap_star(heap: &mut Heap<'_>, scope: Value) -> Result<(), Fault> {
    // The parameters are the first names, in the order in which they are
    // written: `*x` comes after the positional ones, and before the keyword
    // ones.
    let keyword = number(heap, scope, KWONLY)?;
    if keyword > 0 {
        let star = number(heap, scope, POS)?;
        set_number(heap, scope, SWAP_A, star)?;
        set_number(heap, scope, SWAP_B, star + keyword)?;
    }
    Ok(())
}
