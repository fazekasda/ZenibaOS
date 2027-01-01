//! Making functions and calling.
//!
//! The arguments of a call are first laid out above the region of the new
//! frame: the positional ones, then the keyword pairs. From there they go into
//! the locals. The operands of the caller stay until the call can no longer
//! fail, so the instruction can run again after a collection.

// The argument rules are those of `mp_setup_code_state`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/bc.c, MIT.
// Copyright (c) 2014 Damien P. George
// Copyright (c) 2014 Paul Sokolovsky

use super::construct;
use super::display;
use super::fill::Fill;
use super::format_stepped;
use super::json;
use super::number_stepped::{PRINT_END, PRINT_SEP, PRINT_SLOTS};
use super::order;
use super::special::{self, Gives};
use super::step::Flow;
use super::{Frame, HANDLER_SLOTS, Vm};
use crate::attribute;
use crate::bind::Function;
use crate::builtins::PRINT_FUNCTION;
use crate::code::{self, Code, DEFKWARGS, GENERATOR, VARARGS, VARKEYWORDS};
use crate::dict_methods;
use crate::exception::text::Spent;
use crate::heap::Kind;
use crate::int;
use crate::loader::MAX_NAME_LEN;
use crate::number_builtins;
use crate::object;
use crate::object::{Builtin, Stepped, TextFn};
use crate::opcode::{self, Instruction};
use crate::ops::{self, Callee, Target, UnaryOp};
use crate::seq;
use crate::seq_builtins;
use crate::string::{self, INTERNED, Text, buffer, str_bytes};
use crate::text::TEXT_STEP;
use crate::text_builtins;
use crate::{
    Class, Context, Error, Fault, Later, Reply, Value, class, dict, exception, float, list, names,
};

/// The star bits of a `*_VAR_KW` call are those of a small integer.
const STAR_BITS: usize = 30;

/// The entries, with the deleted ones, and the bytes of `str` keys that a
/// call reads from its `**` dictionaries in one step. More than that goes to a
/// frame that takes one key in each step.
const STAR_ENTRIES: usize = 256;
const STAR_TEXT: usize = 4096;

/// The values of a function block.
const CODE: usize = 0;
const DEFAULTS: usize = 1;
const KW_DEFAULTS: usize = 2;
pub(super) const FUNCTION_VALUES: usize = 3;

/// What the caller does when the call is over.
#[derive(Clone, Copy)]
pub(super) enum After {
    /// Its instruction of this length is done.
    Next(u8),
    /// Its instruction runs again, in this phase.
    Resume(u8),
}

/// The operands of a call instruction.
#[derive(Clone, Copy)]
pub(super) struct Site {
    /// There is a slot for `self` after the function.
    method: bool,
    /// There is a bitmap of the starred arguments on top.
    var: bool,
    n_pos: usize,
    n_kw: usize,
}

impl Site {
    /// A call of the function below a tuple of arguments and the bitmap that
    /// stars it.
    pub(super) fn starred() -> Self {
        Self {
            method: false,
            var: true,
            n_pos: 1,
            n_kw: 0,
        }
    }

    /// A call with `*tuple`, with one argument before it if `first`, and
    /// `**dict` if `keywords`.
    pub(super) fn unpacked(first: bool, keywords: bool) -> Self {
        Self {
            method: false,
            var: true,
            n_pos: 1 + usize::from(first),
            n_kw: usize::from(keywords),
        }
    }

    /// A call with `n` positional arguments and nothing else.
    pub(super) fn positional(n: usize) -> Self {
        Self {
            method: false,
            var: false,
            n_pos: n,
            n_kw: 0,
        }
    }

    /// A method pair and `n_pos` arguments, as `CALL_METHOD` has them.
    pub(super) fn method(n_pos: usize) -> Self {
        Self {
            method: true,
            var: false,
            n_pos,
            n_kw: 0,
        }
    }

    pub(super) fn operands(self) -> usize {
        1 + usize::from(self.method) + self.n_pos + 2 * self.n_kw + usize::from(self.var)
    }

    /// The first argument, counted from the function.
    fn first(self) -> usize {
        1 + usize::from(self.method)
    }
}

/// The arguments of one call where they are laid out.
#[derive(Clone, Copy)]
pub(super) struct Args {
    /// The slot of the first.
    start: usize,
    positional: usize,
    /// Keyword pairs, which follow the positional ones.
    keywords: usize,
}

impl Args {
    pub(super) fn end(self) -> usize {
        self.start + self.positional + 2 * self.keywords
    }

    pub(super) fn start(self) -> usize {
        self.start
    }

    pub(super) fn positional(self) -> usize {
        self.positional
    }

    pub(super) fn keywords(self) -> usize {
        self.keywords
    }
}

/// The slot of local `n` in a region that starts at `base`.
fn local_at(code: &Code, base: usize, n: usize) -> Result<usize, Fault> {
    let back = usize::from(code.prelude.n_state)
        .checked_sub(n + 1)
        .ok_or(Fault::Corrupt)?;
    Ok(base + back)
}

impl Vm<'_> {
    /// The `MAKE_FUNCTION` and `MAKE_CLOSURE` instructions.
    pub(super) fn make_function(
        &mut self,
        code: &Code,
        instruction: &Instruction,
        child: u32,
    ) -> Result<Flow, Fault> {
        let op = instruction.op;
        let closure = matches!(op, opcode::MAKE_CLOSURE | opcode::MAKE_CLOSURE_DEFARGS);
        let defargs = matches!(
            op,
            opcode::MAKE_FUNCTION_DEFARGS | opcode::MAKE_CLOSURE_DEFARGS
        );
        let child = code.child(&self.heap, child as usize)?;
        let prelude = code::read(&self.heap, child)?.prelude;
        let closed = match closure {
            true => usize::from(instruction.extra),
            false => 0,
        };
        let total = closed + if defargs { 2 } else { 0 };
        let (defaults, kw_defaults) = match defargs {
            true => (self.peek(total - 1)?, self.peek(total - 2)?),
            false => (Value::NULL, Value::NULL),
        };

        let n_def = usize::from(prelude.n_def_pos_args);
        let defaults_fit = match defaults {
            Value::NULL => n_def == 0,
            _ => {
                n_def != 0
                    && self.heap.kind(defaults)? == Kind::Tuple
                    && self.heap.values(defaults)?.len() == n_def
            }
        };
        let kw_defaults_fit = match kw_defaults {
            Value::NULL => prelude.scope_flags & DEFKWARGS == 0,
            _ => prelude.scope_flags & DEFKWARGS != 0 && self.heap.kind(kw_defaults)? == Kind::Dict,
        };
        if !defaults_fit || !kw_defaults_fit || closed > usize::from(prelude.n_pos_args) {
            return Err(Fault::Corrupt);
        }
        let cells = self.operands(closed)?;

        let function = self.heap.alloc(Kind::Function, FUNCTION_VALUES)?;
        let mut values = self.heap.values_mut(function)?;
        if !(values.set(CODE, child)
            && values.set(DEFAULTS, defaults)
            && values.set(KW_DEFAULTS, kw_defaults))
        {
            return Err(Fault::Corrupt);
        }
        let made = match closure {
            true => {
                let made = self.heap.alloc(Kind::Closure, 1 + closed)?;
                let cells = self.stack.get(cells).ok_or(Fault::Corrupt)?;
                let mut values = self.heap.values_mut(made)?;
                for (at, &value) in [function].iter().chain(cells).enumerate() {
                    if !values.set(at, value) {
                        return Err(Fault::Corrupt);
                    }
                }
                made
            }
            false => function,
        };
        self.drop_operands(total)?;
        self.load(made)
    }

    /// The `CALL_FUNCTION` and `CALL_METHOD` instructions. `argument` has the
    /// number of positional arguments in its low byte and the number of keyword
    /// pairs above it.
    pub(super) fn call(&mut self, instruction: &Instruction, argument: u32) -> Result<Flow, Fault> {
        let op = instruction.op;
        let site = Site {
            method: matches!(op, opcode::CALL_METHOD | opcode::CALL_METHOD_VAR_KW),
            var: matches!(
                op,
                opcode::CALL_FUNCTION_VAR_KW | opcode::CALL_METHOD_VAR_KW
            ),
            n_pos: (argument & 0xff) as usize,
            n_kw: ((argument >> 8) & 0xff) as usize,
        };
        if site.var
            && let Some(flow) = self.collect_stars(site)?
        {
            return Ok(flow);
        }
        self.call_from(site, After::Next(instruction.len))
    }

    /// Calls what `site` describes at the top of the operand stack. Where that
    /// starts no frame, the value is on the stack and `after` is applied here.
    /// So no way through [`Self::start_call`] can forget it.
    pub(super) fn call_from(&mut self, site: Site, after: After) -> Result<Flow, Fault> {
        let depth = self.depth;
        let flow = self.start_call(site, after)?;
        match after {
            After::Resume(phase) if self.depth == depth => {
                self.frame_mut()?.phase = phase;
                Ok(Flow::Stay)
            }
            _ => Ok(flow),
        }
    }

    /// Starts the call: it gives a frame, which takes `after` with it, or
    /// leaves the value on the operand stack.
    fn start_call(&mut self, site: Site, after: After) -> Result<Flow, Fault> {
        let called = self.operand(site.operands() - 1)?;
        let callee = ops::callee(&mut self.context(), called)?;
        Ok(match callee.target {
            Target::Builtin(builtin) => {
                if core::ptr::eq(builtin, &PRINT_FUNCTION)
                    && let Some(flow) = self.call_long_print(&callee, site, after)?
                {
                    return Ok(flow);
                }
                self.call_builtin(builtin, &callee, site, after)?
            }
            Target::Module(function) if function.waits() => {
                return self.call_waiting(function, &callee, site, after);
            }
            Target::Module(function) => self.call_module(function, &callee, site)?,
            Target::Text(function) => {
                if core::ptr::eq(function, &dict_methods::NEW)
                    || core::ptr::eq(function, &dict_methods::UPDATE)
                {
                    return self.call_dict(function, &callee, site, after);
                }
                let start = self.frame()?.end();
                let args = self.gather(&callee, site, start)?;
                // `len` and `hash` of an instance call its method.
                let asked = if core::ptr::eq(function, &text_builtins::LEN) {
                    Some(names::__LEN__)
                } else if core::ptr::eq(function, &text_builtins::HASH) {
                    Some(names::__HASH__)
                } else {
                    None
                };
                if args.positional == 1
                    && args.keywords == 0
                    && let Some(name) = asked
                {
                    let value = self.at(args.start)?;
                    let gives = match name == names::__HASH__ {
                        true => Gives::Hash,
                        false => Gives::Length,
                    };
                    let found = special::method(&mut self.context(), value, name, &[], gives)?;
                    if let Some(slots) = found {
                        self.clear(args)?;
                        return self.start_special(&slots, site.operands(), after);
                    }
                }
                let named;
                let slice = if args.keywords == 1 && text_builtins::takes_keepends(function) {
                    named = self.keepends_arguments(args, function.owner)?;
                    &named[..]
                } else {
                    let checks = (function.owner, function.min, function.max);
                    self.check_builtin_args(args, checks)?;
                    self.stack.get(start..args.end()).ok_or(Fault::Corrupt)?
                };
                let mut context = Context {
                    heap: &mut self.heap,
                    names: &mut self.names,
                    host: &mut *self.host,
                    fuel: &mut self.fuel,
                    modules: self.modules,
                    callbacks: &mut self.callbacks,
                    error: &mut self.error,
                };
                let reply = (function.function)(&mut context, slice)?;
                self.clear(args)?;
                match reply {
                    Reply::Value(value) => {
                        self.drop_operands(site.operands())?;
                        self.load(value)?
                    }
                    Reply::Text(job) => return self.start_text(&job, site.operands(), after),
                    Reply::Seq(job) => return self.start_seq(&job, site.operands(), after),
                    Reply::Frame(object, a, b) => {
                        return self.push_operation(object, &[a, b], site.operands(), after);
                    }
                    Reply::Keyed(keyed) => {
                        return self.start_keyed(keyed, site.operands(), after);
                    }
                    Reply::Fill(fill) => return self.start_fill(fill, site.operands(), after),
                    _ => return Err(Fault::Corrupt),
                }
            }
            Target::Function(function) => self.call_python(function, &callee, site, after)?,
            Target::Exception(class) => self.call_exception(class, &callee, site)?,
            Target::Class(class) => return self.call_class(class, &callee, site, after),
            Target::Stepped(object, operation) => {
                if format_stepped::is_format(operation) {
                    return self.call_format(object, operation, &callee, site, after);
                }
                if core::ptr::eq(operation, &construct::NATIVE_INIT) {
                    return self.call_native_init(object, &callee, site, after);
                }
                if core::ptr::eq(operation, &construct::BUILD_CLASS) {
                    return self.call_build_class(object, &callee, site, after);
                }
                if core::ptr::eq(operation, &order::SORT)
                    || core::ptr::eq(operation, &order::SORTED)
                {
                    return self.call_sort(object, operation, &callee, site, after);
                }
                if core::ptr::eq(operation, &order::MIN) || core::ptr::eq(operation, &order::MAX) {
                    return self.call_extreme(object, &callee, site, after);
                }
                if core::ptr::eq(operation, &json::DUMPS) {
                    return self.call_dumps(object, operation, &callee, site, after);
                }
                return self.call_stepped(object, operation, &callee, site, after);
            }
        })
    }

    /// `dict(...)` and `dict.update(self, ...)`, which take one source and any
    /// keywords. The frame that fills the dictionary takes the source first and
    /// the keywords after it.
    fn call_dict(
        &mut self,
        function: &'static TextFn,
        callee: &Callee,
        site: Site,
        after: After,
    ) -> Result<Flow, Fault> {
        let start = self.frame()?.end();
        let args = self.gather(callee, site, start)?;
        let update = core::ptr::eq(function, &dict_methods::UPDATE);
        let taken = usize::from(update);
        if update {
            if args.positional == 0 {
                return Err(self.context().raise(Error::ArgumentsMissing(1)));
            }
            self.receiver(function.owner, args.start)?;
        }
        if args.positional > taken + 1 {
            let number = |n: usize| u32::try_from(n).map_err(|_| Fault::Corrupt);
            let error = Error::ArgumentsExcess {
                // The dictionary counts, also the one that `dict` makes.
                max: 2,
                given: number(args.positional + 1 - taken)?,
            };
            return Err(self.context().raise(error));
        }
        let source = match args.positional > taken {
            true => self.at(args.start + taken)?,
            false => Value::NULL,
        };
        let table = match update {
            true => self.at(args.start)?,
            false => dict::new_dict(&mut self.heap)?,
        };
        let result = match update {
            true => Value::NONE,
            false => table,
        };
        let mut rest = Value::NULL;
        if args.keywords != 0 {
            // So few keywords that their number says it have little text.
            let long =
                args.keywords > STAR_TEXT / MAX_NAME_LEN && self.names_text(args)? > STAR_TEXT;
            let named = if long {
                // A dictionary would hash all of the names in this step. The
                // frame takes one pair in each.
                self.keyword_pairs(args)?
            } else {
                let named = dict::new_dict(&mut self.heap)?;
                for n in 0..args.keywords {
                    let at = args.start + args.positional + 2 * n;
                    let (name, value) = (self.at(at)?, self.at(at + 1)?);
                    self.context().charge(8);
                    dict::set(&mut self.heap, named, name, value)?;
                }
                named
            };
            rest = self.heap.alloc_filling(Kind::Tuple, 1)?;
            self.heap.fill(rest, &[named])?;
        }
        self.clear(args)?;
        let fill = Fill {
            rest,
            ..Fill::pairs(source, table, result)
        };
        self.start_fill(fill, site.operands(), after)
    }

    /// The bytes of the names of the keyword arguments.
    fn names_text(&self, args: Args) -> Result<usize, Fault> {
        let mut text: usize = 0;
        for n in 0..args.keywords {
            let key = self.at(args.start + args.positional + 2 * n)?;
            let name = string::text(&self.heap, key)?;
            text = text.saturating_add(name.map_or(0, |name| match name {
                Text::Str(bytes) | Text::Bytes(bytes) => bytes.len(),
            }));
        }
        Ok(text)
    }

    /// A tuple of the keyword arguments as pairs of a name and a value. It
    /// takes the places of the arguments.
    fn keyword_pairs(&mut self, args: Args) -> Result<Value, Fault> {
        let first = args.start + args.positional;
        for n in 0..args.keywords {
            let pair = self.heap.alloc_filling(Kind::Tuple, 2)?;
            let at = first + 2 * n;
            let items = self.stack.get(at..at + 2).ok_or(Fault::Corrupt)?;
            self.heap.fill(pair, items)?;
            self.set_at(first + n, pair)?;
            self.context().charge(8);
        }
        let pairs = self.heap.alloc_filling(Kind::Tuple, args.keywords)?;
        let items = self.stack.get(first..first + args.keywords);
        self.heap.fill(pairs, items.ok_or(Fault::Corrupt)?)?;
        Ok(pairs)
    }

    fn call_builtin(
        &mut self,
        builtin: &'static Builtin,
        callee: &Callee,
        site: Site,
        after: After,
    ) -> Result<Flow, Fault> {
        let start = self.frame()?.end();
        let args = self.gather(callee, site, start)?;
        // As do `iter` and `next`.
        if args.positional == 1 && args.keywords == 0 && core::ptr::eq(builtin, &seq_builtins::ITER)
        {
            let value = self.at(args.start)?;
            let (name, gives) = (names::__ITER__, Gives::Itself);
            if let Some(slots) = special::method(&mut self.context(), value, name, &[], gives)? {
                self.clear(args)?;
                return self.start_special(&slots, site.operands(), after);
            }
        }
        if args.positional == 1
            && args.keywords == 0
            && core::ptr::eq(builtin, &seq_builtins::REVERSED)
        {
            let value = self.at(args.start)?;
            if let Some(slots) = special::reversed(&mut self.context(), value)? {
                self.clear(args)?;
                return self.start_special(&slots, site.operands(), after);
            }
        }
        // So do `float` and `abs`.
        if args.positional == 1 && args.keywords == 0 {
            let value = self.at(args.start)?;
            let found = if core::ptr::eq(builtin, &number_builtins::ABS) {
                special::unary(&mut self.context(), UnaryOp::Abs, value)?
            } else if core::ptr::eq(builtin, &number_builtins::FLOAT)
                && string::buffer(&self.heap, class::native_part(&self.heap, value)?)?.is_none()
            {
                let (name, gives) = (names::__FLOAT__, Gives::Float);
                special::method(&mut self.context(), value, name, &[], gives)?
            } else {
                None
            };
            if let Some(slots) = found {
                self.clear(args)?;
                return self.start_special(&slots, site.operands(), after);
            }
        }
        // `bool` of an instance calls its method.
        if args.positional == 1
            && args.keywords == 0
            && core::ptr::eq(builtin, &number_builtins::BOOL)
        {
            let value = self.at(args.start)?;
            if let Some(slots) = special::truth(&mut self.context(), value)? {
                self.clear(args)?;
                return self.start_special(&slots, site.operands(), after);
            }
        }
        let named;
        let named_pair;
        let slice = if core::ptr::eq(builtin, &number_builtins::TO_BYTES) {
            named = self.bytes_arguments(args)?;
            &named[..]
        } else if core::ptr::eq(builtin, &seq_builtins::ENUMERATE) {
            named_pair = self.enumerate_arguments(args)?;
            &named_pair[..]
        } else if core::ptr::eq(builtin, &attribute::PROPERTY) {
            self.property_arguments(args)?;
            let given = start..start + args.positional;
            self.stack.get(given).ok_or(Fault::Corrupt)?
        } else {
            self.check_builtin_args(args, (builtin.owner, builtin.min, builtin.max))?;
            self.stack.get(start..args.end()).ok_or(Fault::Corrupt)?
        };
        let mut context = Context {
            heap: &mut self.heap,
            names: &mut self.names,
            host: &mut *self.host,
            fuel: &mut self.fuel,
            modules: self.modules,
            callbacks: &mut self.callbacks,
            error: &mut self.error,
        };
        let result = (builtin.function)(&mut context, slice)?;
        self.clear(args)?;
        if special::unstarted(&self.heap, result)? {
            return self.push_operation(object::START_ITERS, &[result], site.operands(), after);
        }
        self.drop_operands(site.operands())?;
        self.load(result)
    }

    fn call_module(
        &mut self,
        function: &'static Function,
        callee: &Callee,
        site: Site,
    ) -> Result<Flow, Fault> {
        let start = self.frame()?.end();
        let args = self.gather(callee, site, start)?;
        let given = self.stack.get(start..args.end()).ok_or(Fault::Corrupt)?;
        let (positional, keywords) = given
            .split_at_checked(args.positional)
            .ok_or(Fault::Corrupt)?;
        let mut context = Context {
            heap: &mut self.heap,
            names: &mut self.names,
            host: &mut *self.host,
            fuel: &mut self.fuel,
            modules: self.modules,
            callbacks: &mut self.callbacks,
            error: &mut self.error,
        };
        let result = function.invoke(&mut context, positional, keywords)?;
        self.clear(args)?;
        self.drop_operands(site.operands())?;
        self.load(result)
    }

    /// The checks of the arguments of a built-in: the type that a method was
    /// taken from, no keywords, and how many there may be.
    pub(super) fn check_builtin_args(
        &mut self,
        args: Args,
        (owner, min, max): (Value, u16, u16),
    ) -> Result<(), Fault> {
        if args.positional > 0 {
            self.receiver(owner, args.start)?;
        }
        if args.keywords != 0 {
            return Err(self.context().raise(Error::NoKeywords));
        }
        let (min, max) = (usize::from(min), usize::from(max));
        let given = args.positional;
        if given < min || given > max {
            let number = |n: usize| u32::try_from(n).map_err(|_| Fault::Corrupt);
            let error = if min == max {
                Error::ArgumentCount {
                    expected: number(min)?,
                    given: number(given)?,
                }
            } else if given < min {
                Error::ArgumentsMissing(number(min - given)?)
            } else {
                Error::ArgumentsExcess {
                    max: number(max)?,
                    given: number(given)?,
                }
            };
            return Err(self.context().raise(error));
        }
        Ok(())
    }

    /// `splitlines(keepends=...)`, the one method that takes a keyword.
    fn keepends_arguments(&mut self, args: Args, owner: Value) -> Result<[Value; 2], Fault> {
        if args.positional == 0 {
            return Err(self.context().raise(Error::ArgumentsMissing(1)));
        }
        let first = self.receiver(owner, args.start)?;
        let key = self.at(args.start + args.positional)?;
        if args.positional != 1 || key != names::KEEPENDS {
            return Err(self.context().raise(Error::ExtraKeywords));
        }
        Ok([first, self.at(args.start + args.positional + 1)?])
    }

    /// `int.to_bytes(self, length, byteorder, *, signed)`, with `NULL` for
    /// what is not given.
    fn bytes_arguments(&mut self, args: Args) -> Result<[Value; 4], Fault> {
        let mut named = [Value::NULL; 4];
        let given = args.positional;
        if given == 0 {
            return Err(self.context().raise(Error::ArgumentsMissing(1)));
        }
        self.receiver(object::INT_TYPE, args.start)?;
        if given > 3 {
            return Err(self.context().raise(Error::ExtraPositional));
        }
        for (n, slot) in named.iter_mut().take(given).enumerate() {
            *slot = self.at(args.start + n)?;
        }
        let known = [names::LENGTH, names::BYTEORDER, names::SIGNED];
        for n in 0..args.keywords {
            let key = self.at(args.start + given + 2 * n)?;
            let value = self.at(args.start + given + 2 * n + 1)?;
            let slot = known.iter().position(|&name| name == key);
            match slot.and_then(|at| named.get_mut(at + 1)) {
                Some(slot) if slot.is_null() => *slot = value,
                _ => return Err(self.context().raise(Error::ExtraKeywords)),
            }
        }
        Ok(named)
    }

    /// `list.sort(*, key, reverse)` and `sorted(iterable, *, key, reverse)`.
    fn call_sort(
        &mut self,
        object: Value,
        operation: &'static Stepped,
        callee: &Callee,
        site: Site,
        after: After,
    ) -> Result<Flow, Fault> {
        let start = self.frame()?.end();
        let args = self.gather(callee, site, start)?;
        if args.positional == 0 {
            return Err(self.context().raise(Error::ArgumentsMissing(1)));
        }
        let source = self.receiver(operation.owner, args.start)?;
        if args.positional > 1 {
            return Err(self.context().raise(Error::ExtraPositional));
        }
        let [key, reverse] = self.keywords(args, [names::KEY, names::REVERSE])?;
        // An instance is kept for the frame, which can call its method.
        let reverse = match reverse.is_null() {
            true => Value::FALSE,
            false if class::is_instance(&self.heap, reverse)? => reverse,
            false => Value::bool(ops::truth(&mut self.context(), reverse)?),
        };
        let key = if key == Value::NONE { Value::NULL } else { key };
        let slots = [source, Value::NULL, key, reverse];
        self.clear(args)?;
        self.push_operation(object, &slots, site.operands(), after)
    }

    /// `json.dumps(obj, *, separators)`, whose frame gets the two separators.
    fn call_dumps(
        &mut self,
        object: Value,
        operation: &'static Stepped,
        callee: &Callee,
        site: Site,
        after: After,
    ) -> Result<Flow, Fault> {
        let start = self.frame()?.end();
        let args = self.gather(callee, site, start)?;
        match args.positional {
            1 => {}
            0 => return Err(self.context().raise(Error::ArgumentsMissing(1))),
            _ => return Err(self.context().raise(Error::ExtraPositional)),
        }
        let value = self.receiver(operation.owner, args.start)?;
        let [given, _] = self.keywords(args, [names::SEPARATORS, Value::NULL])?;
        let mut separators = [Value::NULL; 2];
        if !given.is_null() && given != Value::NONE {
            let mut cx = self.context();
            let Some((block, len)) = seq::items(cx.heap, given)? else {
                let name = ops::type_name(&cx, given)?;
                return Err(cx.raise(Error::NotTupleOrList(name)));
            };
            if len != 2 {
                let len = u32::try_from(len).map_err(|_| Fault::Corrupt)?;
                return Err(cx.raise(Error::SeparatorsLength(len)));
            }
            for (at, separator) in separators.iter_mut().enumerate() {
                *separator = cx.heap.values(block)?.get(at).ok_or(Fault::Corrupt)?;
                // Refused before the pass over a long text.
                if string::buffer(cx.heap, *separator)?
                    .is_some_and(|text| text.len() > json::MAX_SEPARATOR)
                {
                    return Err(cx.raise(Error::SeparatorTooLong));
                }
                <crate::bind::Str as crate::bind::Arg>::take(&mut cx, *separator)?;
            }
        }
        let [item, key] = separators;
        self.clear(args)?;
        self.push_operation(object, &[value, item, key], site.operands(), after)
    }

    /// A call of a class of the program. Without `__new__` and `__init__` the
    /// instance is made at once, and the arguments are ignored, as in
    /// MicroPython. Else a frame runs them.
    fn call_class(
        &mut self,
        class: Value,
        callee: &Callee,
        site: Site,
        after: After,
    ) -> Result<Flow, Fault> {
        let start = self.frame()?.end();
        let args = self.gather(callee, site, start)?;
        let new = class::lookup(&mut self.context(), class, names::__NEW__)?;
        let init = class::lookup(&mut self.context(), class, names::__INIT__)?;
        let base = class::native(&self.heap, class)?;
        let plain = base.is_null() || exception::is_exception_type(base);
        if new.is_none() && init.is_none() && plain {
            // A built-in exception takes the arguments, and no keywords.
            let native = !base.is_null();
            if native && args.keywords != 0 {
                return Err(self.context().raise(Error::NoKeywords));
            }
            let made = class::new_instance(&mut self.heap, class)?;
            if native {
                let tuple = match args.positional {
                    0 => Value::EMPTY_TUPLE,
                    count => {
                        self.context().charge(count);
                        let tuple = self.heap.alloc_filling(Kind::Tuple, count)?;
                        let items = self.stack.get(start..start + count);
                        self.heap.fill(tuple, items.ok_or(Fault::Corrupt)?)?;
                        tuple
                    }
                };
                exception::give_args(&mut self.heap, made, tuple)?;
            }
            self.clear(args)?;
            self.drop_operands(site.operands())?;
            return self.load(made);
        }
        let positional = match args.positional {
            0 => Value::EMPTY_TUPLE,
            count => {
                let tuple = self.heap.alloc_filling(Kind::Tuple, count)?;
                let items = self.stack.get(start..start + count);
                self.heap.fill(tuple, items.ok_or(Fault::Corrupt)?)?;
                tuple
            }
        };
        let keywords = self.keyword_dict(args)?;
        let slots = [Value::NULL, positional, keywords, class, Value::NULL];
        self.clear(args)?;
        self.push_operation(object::CONSTRUCT, &slots, site.operands(), after)
    }

    /// `super().__init__` of a class with a built-in base. The receiver is the
    /// instance.
    fn call_native_init(
        &mut self,
        object: Value,
        callee: &Callee,
        site: Site,
        after: After,
    ) -> Result<Flow, Fault> {
        let start = self.frame()?.end();
        let args = self.gather(callee, site, start)?;
        let instance = match args.positional {
            0 => Value::NULL,
            _ => self.at(args.start)?,
        };
        // `super(C, C)` binds it to a class, which has no built-in base to make.
        let native = match !instance.is_null() && class::is_instance(&self.heap, instance)? {
            true => class::native(&self.heap, class::of(&self.heap, instance)?)?,
            false => Value::NULL,
        };
        // An exception has its base from the start, in a block of its own shape.
        if native.is_null() || exception::is_exception_type(native) {
            return Err(self.context().raise(Error::BadType));
        }
        let positional = match args.positional {
            0 | 1 => Value::EMPTY_TUPLE,
            count => {
                self.context().charge(count);
                let tuple = self.heap.alloc_filling(Kind::Tuple, count - 1)?;
                let items = self.stack.get(start + 1..start + count);
                self.heap.fill(tuple, items.ok_or(Fault::Corrupt)?)?;
                tuple
            }
        };
        let keywords = self.keyword_dict(args)?;
        let slots = [native, positional, keywords, instance];
        self.clear(args)?;
        self.push_operation(object, &slots, site.operands(), after)
    }

    /// Whether the class of an instance has its own method for what `called`
    /// does with it.
    fn overrides(&mut self, called: Value, value: Value) -> Result<bool, Fault> {
        let part = class::native_part(&self.heap, value)?;
        // A text is read as one, whatever the class says, except by `int`.
        let text = part != value && string::buffer(&self.heap, part)?.is_some();
        let buffers = [
            object::FLOAT_TYPE,
            object::BYTES_TYPE,
            object::BYTEARRAY_TYPE,
        ];
        if text && buffers.contains(&called) {
            return Ok(false);
        }
        // Only `__int__` and `__float__` make a number of the other kind out
        // of an instance, so its built-in base does not.
        let number = ops::as_number(part);
        if part != value
            && (called == object::INT_TYPE && float::is_float(&self.heap, number)?
                || called == object::FLOAT_TYPE && int::is_int(&self.heap, number)?)
        {
            return Ok(true);
        }
        // `reversed` loads `__reversed__` as any attribute, also one of the
        // instance.
        if called == object::REVERSED_TYPE
            && class::is_instance(&self.heap, value)?
            && attribute::method(&mut self.context(), value, names::__REVERSED__)?.is_some()
        {
            return Ok(true);
        }
        // The walkers take `__getitem__` where the base has no iterator.
        let walkers = [
            object::ITER,
            object::LIST_TYPE,
            object::TUPLE_TYPE,
            object::SET_TYPE,
            object::FROZENSET_TYPE,
            object::ENUMERATE_TYPE,
            object::FILTER_TYPE,
        ];
        // Also an instance that no walk takes is left, so that the error names
        // its class.
        if walkers.contains(&called) {
            return Ok(part != value
                && (ops::type_of(&self.context(), part)?.iterate.is_none()
                    || ops::walks_by_method(&mut self.context(), value)?));
        }
        // A `bytes` base or an iterator base leaves `bool` to the instance.
        if called == object::BOOL_TYPE && ops::base_without_truth(&self.heap, value)? {
            return Ok(true);
        }
        // `next` loads `__next__` as any attribute. The one that the instance
        // has from its built-in base is not another. An instance with a base
        // that is no iterator is left, so that the error names its class.
        if called == object::NEXT {
            return Ok(part != value
                && (!ops::is_iterator(&self.heap, part)?
                    || class::has(&mut self.context(), value, names::__NEXT__)?
                    || attribute::holds(&mut self.context(), value, names::__NEXT__)?));
        }
        let names: &[Value] = match called {
            object::LEN => &[names::__LEN__],
            object::BOOL_TYPE => &[names::__BOOL__, names::__LEN__],
            object::INT_TYPE => &[names::__INT__],
            object::FLOAT_TYPE => &[names::__FLOAT__],
            object::ABS => &[names::__ABS__],
            object::HASH => &[names::__HASH__, names::__EQ__],
            object::REVERSED_TYPE => &[names::__GETITEM__, names::__LEN__],
            object::BYTES_TYPE | object::BYTEARRAY_TYPE | object::DICT_TYPE => &[names::__ITER__],
            _ => return Ok(false),
        };
        for &name in names {
            if class::has(&mut self.context(), value, name)? {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// Checks the object that a method of a built-in type was taken for, in the
    /// place `at` of the arguments. An instance of a class with that base gives
    /// its built-in part, as `checked_fun_call` of MicroPython.
    pub(super) fn receiver(&mut self, owner: Value, at: usize) -> Result<Value, Fault> {
        let mut value = self.at(at)?;
        if !owner.is_null() {
            let part = class::native_part(&self.heap, value)?;
            if part != value && ops::type_of(&self.context(), part)?.object == owner {
                *self.stack.get_mut(at).ok_or(Fault::Corrupt)? = part;
                value = part;
            }
        }
        ops::check_receiver(&mut self.context(), owner, Some(value))?;
        Ok(value)
    }

    /// `__build_class__(body, name, *bases)`.
    fn call_build_class(
        &mut self,
        object: Value,
        callee: &Callee,
        site: Site,
        after: After,
    ) -> Result<Flow, Fault> {
        let start = self.frame()?.end();
        let args = self.gather(callee, site, start)?;
        if args.keywords != 0 {
            return Err(self.context().raise(Error::NoKeywords));
        }
        if args.positional < 2 {
            return Err(self.context().raise(Error::ArgumentsMissing(2)));
        }
        let (body, name) = (self.at(args.start)?, self.at(args.start + 1)?);
        let count = args.positional - 2;
        let bases = match count {
            0 => Value::EMPTY_TUPLE,
            _ => {
                let tuple = self.heap.alloc_filling(Kind::Tuple, count)?;
                let items = self.stack.get(start + 2..args.end());
                self.heap.fill(tuple, items.ok_or(Fault::Corrupt)?)?;
                tuple
            }
        };
        self.clear(args)?;
        self.push_operation(
            object,
            &[body, name, bases, Value::NULL],
            site.operands(),
            after,
        )
    }

    /// `min` and `max`, of an iterable or of the arguments.
    fn call_extreme(
        &mut self,
        object: Value,
        callee: &Callee,
        site: Site,
        after: After,
    ) -> Result<Flow, Fault> {
        let start = self.frame()?.end();
        let args = self.gather(callee, site, start)?;
        let source = match args.positional {
            0 => return Err(self.context().raise(Error::ArgumentsMissing(1))),
            1 => self.at(args.start)?,
            count => {
                let tuple = self.heap.alloc_filling(Kind::Tuple, count)?;
                let items = self.stack.get(start..start + count);
                self.heap.fill(tuple, items.ok_or(Fault::Corrupt)?)?;
                tuple
            }
        };
        let [key, default] = self.keywords(args, [names::KEY, names::DEFAULT])?;
        let key = if key == Value::NONE { Value::NULL } else { key };
        // MicroPython ignores a default beside several arguments.
        let default = match args.positional {
            1 => default,
            _ => Value::NULL,
        };
        let slots = [source, Value::NULL, key, default];
        self.clear(args)?;
        self.push_operation(object, &slots, site.operands(), after)
    }

    /// The values of the keywords of these two names, `NULL` for one that is
    /// not given.
    fn keywords(&mut self, args: Args, known: [Value; 2]) -> Result<[Value; 2], Fault> {
        let mut named = [Value::NULL; 2];
        for n in 0..args.keywords {
            let key = self.at(args.start + args.positional + 2 * n)?;
            let value = self.at(args.start + args.positional + 2 * n + 1)?;
            let slot = known.iter().position(|&name| name == key);
            match slot.and_then(|at| named.get_mut(at)) {
                Some(slot) if slot.is_null() => *slot = value,
                _ => return Err(self.context().raise(Error::ExtraKeywords)),
            }
        }
        Ok(named)
    }

    /// `property` takes one keyword, `doc`, whose value is not kept, as in
    /// MicroPython.
    fn property_arguments(&mut self, args: Args) -> Result<(), Fault> {
        if args.positional > 4 {
            return Err(self.context().raise(Error::ExtraPositional));
        }
        if args.keywords != 0 {
            let key = self.at(args.start + args.positional)?;
            if args.keywords > 1 || args.positional == 4 || key != names::DOC {
                return Err(self.context().raise(Error::ExtraKeywords));
            }
        }
        Ok(())
    }

    /// The names of `enumerate(iterable, start)`, with `NULL` for no start.
    fn enumerate_arguments(&mut self, args: Args) -> Result<[Value; 2], Fault> {
        let mut named = [Value::NULL; 2];
        let given = args.positional;
        if given > named.len() {
            return Err(self.context().raise(Error::ExtraPositional));
        }
        for (n, slot) in named.iter_mut().take(given).enumerate() {
            *slot = self.at(args.start + n)?;
        }
        let known = [names::ITERABLE, names::START];
        for n in 0..args.keywords {
            let key = self.at(args.start + given + 2 * n)?;
            let value = self.at(args.start + given + 2 * n + 1)?;
            let slot = known.iter().position(|&name| name == key);
            match slot.and_then(|at| named.get_mut(at)) {
                Some(slot) if slot.is_null() => *slot = value,
                _ => return Err(self.context().raise(Error::ExtraKeywords)),
            }
        }
        match named {
            [Value::NULL, _] => {
                let name = names::ITERABLE;
                Err(self.context().raise(Error::ArgumentRequired(name)))
            }
            _ => Ok(named),
        }
    }

    /// The `*` arguments of a call have to be tuples or lists. Any other
    /// iterable is made a list first, in its place, and the instruction runs
    /// again. So is a `**` argument that is no `dict`, which is made one.
    /// `None` if there is none left.
    fn collect_stars(&mut self, site: Site) -> Result<Option<Flow>, Fault> {
        let stars = self.operand(0)?.as_int().ok_or(Fault::Corrupt)?;
        for n in 0..site.n_pos.min(STAR_BITS) {
            if (stars >> n) & 1 == 0 {
                continue;
            }
            let from_top = site.operands() - 1 - (site.first() + n);
            let value = self.operand(from_top)?;
            if seq::items(&self.heap, value)?.is_none() {
                return self
                    .collect_into_list(value, from_top, Value::INT_MAX as usize)
                    .map(Some);
            }
        }
        // What the walks and the hashes of the dictionaries cost together.
        let (mut walked, mut text) = (0, 0);
        let from_top = |n: usize| site.operands() - 1 - (site.first() + site.n_pos + 2 * n + 1);
        for n in 0..site.n_kw {
            if !self.peek_value(from_top(n) + 1)?.is_null() {
                continue;
            }
            let value = self.operand(from_top(n))?;
            if self.fits_one_step(value, &mut walked, &mut text)? {
                continue;
            }
            // As MicroPython, which takes the entries of the dictionaries
            // before this one before it calls anything.
            for before in 0..n {
                if self.peek_value(from_top(before) + 1)?.is_null() {
                    self.copy_entries(from_top(before))?;
                }
            }
            return self.collect_mapping(value, from_top(n)).map(Some);
        }
        Ok(None)
    }

    /// Whether the step of the call can take the entries of a `**` argument.
    /// It cannot for what is no `dict`, as MicroPython also not for a
    /// subclass, nor for one with many entries or much text in its keys.
    fn fits_one_step(
        &self,
        value: Value,
        walked: &mut usize,
        text: &mut usize,
    ) -> Result<bool, Fault> {
        if !value.is_reference() || self.heap.kind(value)? != Kind::Dict {
            return Ok(false);
        }
        *walked = walked.saturating_add(dict::used(&self.heap, value)?);
        if *walked > STAR_ENTRIES {
            return Ok(false);
        }
        let mut position = 0;
        while let Some((next, key, _)) = dict::next_entry(&self.heap, value, position)? {
            if key.is_reference()
                && self.heap.kind(key)? == Kind::Str
                && self.heap.flags(key)? & INTERNED == 0
            {
                *text = text.saturating_add(str_bytes(&self.heap, key)?.len());
            }
            position = next;
        }
        Ok(*text <= STAR_TEXT)
    }

    /// Puts a copy of a small `**` dictionary, whose keys are checked and
    /// looked up as names, in its place.
    fn copy_entries(&mut self, from_top: usize) -> Result<(), Fault> {
        let source = self.operand(from_top)?;
        let mut position = 0;
        while let Some((next, key, _)) = dict::next_entry(&self.heap, source, position)? {
            self.keyword(key)?;
            position = next;
        }
        // The copy takes the hashes that the dictionary has, and hashes none
        // of the names.
        let walked = dict::used(&self.heap, source)?;
        self.context().charge(walked.saturating_mul(3));
        let made = dict::copy(&mut self.heap, source)?;
        self.set_operand(from_top, made)?;
        // `None` for the key: the entries are taken.
        self.set_operand(from_top + 1, Value::NONE)
    }

    /// Starts the frame that prints, if there is a keyword or something that
    /// `print` cannot write at once: a large integer, many of them, more than
    /// 1,024 short values or more text than one step writes. `None` if there
    /// is none of these.
    fn call_long_print(
        &mut self,
        callee: &Callee,
        site: Site,
        after: After,
    ) -> Result<Option<Flow>, Fault> {
        let start = self.frame()?.end();
        let args = self.gather(callee, site, start)?;
        let mut long = args.keywords != 0;
        let mut text: usize = 0;
        // What the scans of all chains of exceptions use together.
        let mut spent = Spent::default();
        for n in 0..args.positional {
            // One reason is enough: the frame looks at each value again.
            if long || text > TEXT_STEP {
                break;
            }
            let value = self.at(args.start + n)?;
            let before = spent.words();
            long = class::native_part(&self.heap, value)? != value
                || int::is_long(&self.heap, value)?
                || display::str_target_within(&mut self.context(), value, &mut spent)?.is_some();
            // The class orders that were searched count as text too, four
            // bytes a word.
            let mut searched = spent.words() - before;
            if class::is_instance(&self.heap, value)? {
                let class = class::of(&self.heap, value)?;
                searched = searched.saturating_add(class::look_words(&self.heap, class)?);
            }
            text = text
                .saturating_add(self.print_cost(value)?)
                .saturating_add(searched.saturating_mul(4));
        }
        if !long && text <= TEXT_STEP {
            self.clear(args)?;
            return Ok(None);
        }
        let (sep, end) = self.print_keywords(args)?;
        let tuple = match args.positional {
            0 => Value::EMPTY_TUPLE,
            count => {
                let tuple = self.heap.alloc_filling(Kind::Tuple, count)?;
                let items = self.stack.get(start..start + count);
                self.heap.fill(tuple, items.ok_or(Fault::Corrupt)?)?;
                tuple
            }
        };
        self.clear(args)?;
        let mut slots = [Value::NULL; PRINT_SLOTS as usize];
        for (slot, value) in [(0, tuple), (PRINT_SEP, sep), (PRINT_END, end)] {
            *slots.get_mut(slot).ok_or(Fault::Corrupt)? = value;
        }
        self.push_operation(object::LONG_PRINT, &slots, site.operands(), after)
            .map(Some)
    }

    /// What writing `value` in one step costs, in bytes of a `str`. `bytes`
    /// are read three times for their quote and then written. An exception
    /// that needs no frame can hold a little of that. A large integer divides
    /// all its digits for each nine decimal ones. The rest is short.
    fn print_cost(&self, value: Value) -> Result<usize, Fault> {
        if exception::is_instance(&self.heap, value)? {
            return Ok(TEXT_STEP / 4);
        }
        let Some(bytes) = buffer(&self.heap, value)? else {
            if value.is_reference() && self.heap.kind(value)? == Kind::BigInt {
                let digits = self.heap.payload(value)?.len();
                return Ok(digits.saturating_mul(digits.saturating_add(4)));
            }
            return Ok(16);
        };
        let times = match string::text(&self.heap, value)? {
            Some(Text::Str(_)) => 1,
            _ => 4,
        };
        Ok(bytes.len().saturating_mul(times))
    }

    /// Makes an exception with the positional arguments as its `args`.
    fn call_exception(&mut self, class: Value, callee: &Callee, site: Site) -> Result<Flow, Fault> {
        let start = self.frame()?.end();
        let args = self.gather(callee, site, start)?;
        if args.keywords != 0 {
            return Err(self.context().raise(Error::NoKeywords));
        }
        let tuple = match args.positional {
            0 => Value::EMPTY_TUPLE,
            count => {
                let tuple = self.heap.alloc_filling(Kind::Tuple, count)?;
                let items = self.stack.get(start..args.end());
                self.heap.fill(tuple, items.ok_or(Fault::Corrupt)?)?;
                tuple
            }
        };
        let made = exception::new(&mut self.heap, class, tuple)?;
        self.clear(args)?;
        self.drop_operands(site.operands())?;
        self.load(made)
    }

    /// The `sep` and `end` of `print`, which take a `str` or `bytes`. `file` is
    /// RS13's, and there are no others.
    fn print_keywords(&mut self, args: Args) -> Result<(Value, Value), Fault> {
        let (mut sep, mut end) = (names::SPACE, names::NEWLINE);
        let mut file = false;
        for n in 0..args.keywords {
            let key = self.at(args.start + args.positional + 2 * n)?;
            let value = self.at(args.start + args.positional + 2 * n + 1)?;
            match key {
                names::SEP => sep = value,
                names::END => end = value,
                names::FILE => file = true,
                _ => return Err(self.context().raise(Error::ExtraKeywords)),
            }
        }
        if file {
            return Err(self.context().raise(Error::NotImplemented(Later::Rs13)));
        }
        for value in [sep, end] {
            if string::text(&self.heap, value)?.is_none() {
                let mut cx = self.context();
                let given = ops::type_name(&cx, value)?;
                return Err(cx.raise(Error::NotStr(given)));
            }
        }
        Ok((sep, end))
    }

    fn call_python(
        &mut self,
        function: Value,
        callee: &Callee,
        site: Site,
        after: After,
    ) -> Result<Flow, Fault> {
        let parts = self.heap.values(function)?;
        let (Some(block), Some(defaults), Some(kw_defaults)) =
            (parts.get(CODE), parts.get(DEFAULTS), parts.get(KW_DEFAULTS))
        else {
            return Err(Fault::Corrupt);
        };
        let code = code::read(&self.heap, block)?;
        // A generator gets its region here and its frame when it is resumed.
        let generator = code.prelude.scope_flags & GENERATOR != 0;
        let size = usize::from(code.prelude.n_state)
            + usize::from(code.prelude.n_exc_stack) * HANDLER_SLOTS;
        let base = self.frame()?.end();
        let full = !generator && self.depth >= self.frames.len();
        if full || base + size > self.stack.len() {
            return Err(self.context().raise(Error::Recursion));
        }
        // Cleared here and again when the frame is popped.
        self.context().charge(size.saturating_mul(2));
        self.stack
            .get_mut(base..base + size)
            .ok_or(Fault::Corrupt)?
            .fill(Value::NULL);
        let args = self.gather(callee, site, base + size)?;
        self.bind_arguments(&code, defaults, kw_defaults, base, args)?;
        self.make_cells(&code, base)?;
        if generator {
            let n_state = code.prelude.n_state;
            let made = self.new_generator(block, function, n_state, base, size)?;
            self.stack
                .get_mut(base..base + size)
                .ok_or(Fault::Corrupt)?
                .fill(Value::NULL);
            self.clear(args)?;
            self.drop_operands(site.operands())?;
            return self.load(made);
        }

        self.clear(args)?;
        self.drop_operands(site.operands())?;
        // The caller's offset stays on its instruction until the return.
        let advance = match after {
            After::Next(length) => length,
            After::Resume(phase) => {
                self.frame_mut()?.phase = phase;
                0
            }
        };
        self.push_frame(Frame {
            code: block,
            function,
            base: u32::try_from(base).map_err(|_| Fault::Corrupt)?,
            size: u32::try_from(size).map_err(|_| Fault::Corrupt)?,
            n_state: code.prelude.n_state,
            advance,
            ..Frame::EMPTY
        })?;
        Ok(Flow::Switched)
    }

    /// Writes the next argument. A call with more than the value stack holds
    /// is too deep.
    fn put(&mut self, at: &mut usize, value: Value) -> Result<(), Fault> {
        let Some(slot) = self.stack.get_mut(*at) else {
            return Err(self.context().raise(Error::Recursion));
        };
        *slot = value;
        *at += 1;
        Ok(())
    }

    pub(super) fn clear(&mut self, args: Args) -> Result<(), Fault> {
        self.stack
            .get_mut(args.start..args.end())
            .ok_or(Fault::Corrupt)?
            .fill(Value::NULL);
        Ok(())
    }

    /// Lays out the arguments from slot `start` on: what a closure closes over,
    /// the object of a bound method, `self`, the positional arguments with the
    /// starred ones taken apart, then the keyword pairs with `**` taken apart.
    pub(super) fn gather(
        &mut self,
        callee: &Callee,
        site: Site,
        start: usize,
    ) -> Result<Args, Fault> {
        let total = site.operands();
        // Operand `i` counted from the function, as an index from the top.
        let from_top = |i: usize| total - 1 - i;
        let stars = match site.var {
            true => self.operand(0)?.as_int().ok_or(Fault::Corrupt)?,
            false => 0,
        };
        let mut at = start;

        if !callee.closure.is_null() {
            let count = self.heap.values(callee.closure)?.len();
            for n in 1..count {
                let value = self.heap.values(callee.closure)?.get(n);
                self.put(&mut at, value.ok_or(Fault::Corrupt)?)?;
            }
        }
        if !callee.bound.is_null() {
            // The receiver of the innermost binding comes first.
            let (first, mut method) = (at, callee.bound);
            while method.is_reference() && self.heap.kind(method)? == Kind::BoundMethod {
                let parts = self.heap.values(method)?;
                let (Some(next), Some(object)) = (parts.get(0), parts.get(1)) else {
                    return Err(Fault::Corrupt);
                };
                self.put(&mut at, object)?;
                method = next;
            }
            let receivers = self.stack.get_mut(first..at).ok_or(Fault::Corrupt)?;
            receivers.reverse();
        }
        if site.method {
            let object = self.peek_value(from_top(1))?;
            if !object.is_null() {
                self.put(&mut at, object)?;
            }
        }
        for n in 0..site.n_pos {
            let value = self.operand(from_top(site.first() + n))?;
            if n < STAR_BITS && (stars >> n) & 1 != 0 {
                self.put_items(&mut at, value)?;
            } else {
                self.put(&mut at, value)?;
            }
        }
        let positional = at - start;
        let called = self.operand(total - 1)?;
        if takes_base(called) || (called == object::STR_TYPE && positional > 1) {
            // Only what is read by its kind: a function that is kept and a
            // value that is given back stay as they are.
            let skipped = usize::from(called == object::FILTER_TYPE);
            // No built-in here reads more than three, and one that gets more
            // refuses them, so the rest are not looked at in this step.
            let read = if called == object::NEXT {
                1
            } else {
                positional.min(3)
            };
            for n in skipped..read.min(at - start) {
                let value = self.at(start + n)?;
                // A method of the class comes before the built-in base.
                if self.overrides(called, value)? {
                    continue;
                }
                let part = class::native_part(&self.heap, value)?;
                *self.stack.get_mut(start + n).ok_or(Fault::Corrupt)? = part;
            }
        }

        for n in 0..site.n_kw {
            let pair = site.first() + site.n_pos + 2 * n;
            let key = self.peek_value(from_top(pair))?;
            let value = self.operand(from_top(pair + 1))?;
            if !key.is_null() && key != Value::NONE {
                let key = self.keyword(key)?;
                self.put(&mut at, key)?;
                self.put(&mut at, value)?;
            } else if site.var {
                self.put_entries(&mut at, value)?;
            } else {
                return Err(Fault::Corrupt);
            }
        }
        let args = Args {
            start,
            positional,
            keywords: (at - start - positional) / 2,
        };
        self.context().charge(at - start);
        Ok(args)
    }

    /// The items of a `*` argument.
    fn put_items(&mut self, at: &mut usize, sequence: Value) -> Result<(), Fault> {
        let sequence = class::native_part(&self.heap, sequence)?;
        if sequence == Value::EMPTY_TUPLE {
            return Ok(());
        }
        let kind = match sequence.is_reference() {
            true => Some(self.heap.kind(sequence)?),
            false => None,
        };
        match kind {
            Some(Kind::Tuple) => {
                for n in 0..self.heap.values(sequence)?.len() {
                    let item = self.heap.values(sequence)?.get(n);
                    self.put(at, item.ok_or(Fault::Corrupt)?)?;
                }
            }
            Some(Kind::List) => {
                for n in 0..list::len(&self.heap, sequence)? {
                    let item = list::get(&self.heap, sequence, n)?;
                    self.put(at, item.ok_or(Fault::Corrupt)?)?;
                }
            }
            _ => {
                ops::check_iterable(&mut self.context(), sequence)?;
                return Err(self.context().raise(Error::NotImplemented(Later::Rs13)));
            }
        }
        Ok(())
    }

    /// The pairs of a `**` argument.
    fn put_entries(&mut self, at: &mut usize, mapping: Value) -> Result<(), Fault> {
        let mapping = class::native_part(&self.heap, mapping)?;
        if !mapping.is_reference() || self.heap.kind(mapping)? != Kind::Dict {
            let class = ops::type_name(&self.context(), mapping)?;
            let name = names::KEYS;
            return Err(self.context().raise(Error::NoAttribute { class, name }));
        }
        // The walk goes over deleted entries too.
        let walked = dict::used(&self.heap, mapping)?;
        self.context().charge(walked.saturating_mul(3));
        let mut position = 0;
        while let Some((next, key, value)) = dict::next_entry(&self.heap, mapping, position)? {
            let key = self.keyword(key)?;
            self.put(at, key)?;
            self.put(at, value)?;
            position = next;
        }
        Ok(())
    }

    /// The name that the key of a keyword argument stands for.
    fn keyword(&mut self, key: Value) -> Result<Value, Fault> {
        match key.class() {
            Class::Name(_) => Ok(key),
            // A block that is a name already is not looked up again.
            Class::Ref(_)
                if self.heap.kind(key)? == Kind::Str && self.heap.flags(key)? & INTERNED == 0 =>
            {
                // Looking the name up hashes all of it.
                let len = str_bytes(&self.heap, key)?.len();
                if len > MAX_NAME_LEN {
                    return Err(self.context().raise(Error::NameTooLong));
                }
                self.context().charge(len / 4);
                self.names
                    .intern_value(&mut self.heap, key)?
                    .map_err(|_| Fault::Corrupt)
            }
            Class::Ref(_) if self.heap.kind(key)? == Kind::Str => Ok(key),
            _ => {
                let name = ops::type_name(&self.context(), key)?;
                Err(self.context().raise(Error::NotStr(name)))
            }
        }
    }

    /// Puts the arguments into the locals of the new region, as
    /// `mp_setup_code_state` does, with its checks in its order.
    fn bind_arguments(
        &mut self,
        code: &Code,
        defaults: Value,
        kw_defaults: Value,
        base: usize,
        args: Args,
    ) -> Result<(), Fault> {
        let flags = code.prelude.scope_flags;
        let n_pos = usize::from(code.prelude.n_pos_args);
        let n_kwonly = usize::from(code.prelude.n_kwonly_args);
        let n_def = usize::from(code.prelude.n_def_pos_args);
        let required = n_pos.checked_sub(n_def).ok_or(Fault::Corrupt)?;
        let named = n_pos + n_kwonly;
        let number = |n: usize| u32::try_from(n).map_err(|_| Fault::Corrupt);
        // The local of `*args` and after it the one of `**kwargs`.
        let mut special = named;
        let mut taken = args.positional;
        let by_name = args.keywords != 0 || flags & DEFKWARGS != 0;

        if args.positional > n_pos {
            if flags & VARARGS == 0 {
                return Err(self.context().raise(Error::ArgumentCount {
                    expected: number(n_pos)?,
                    given: number(args.positional)?,
                }));
            }
            let count = args.positional - n_pos;
            let rest = self.heap.alloc_filling(Kind::Tuple, count)?;
            let first = args.start + n_pos;
            let items = self.stack.get(first..first + count);
            self.heap.fill(rest, items.ok_or(Fault::Corrupt)?)?;
            self.set_at(local_at(code, base, special)?, rest)?;
            special += 1;
            taken = n_pos;
        } else {
            if flags & VARARGS != 0 {
                self.set_at(local_at(code, base, special)?, Value::EMPTY_TUPLE)?;
                special += 1;
            }
            if !by_name {
                if args.positional < required {
                    return Err(self.context().raise(Error::ArgumentCount {
                        expected: number(required)?,
                        given: number(args.positional)?,
                    }));
                }
                for n in args.positional..n_pos {
                    let value = self.item(defaults, n - required)?;
                    self.set_at(local_at(code, base, n)?, value)?;
                }
            }
        }
        for n in 0..taken {
            let value = self.at(args.start + n)?;
            self.set_at(local_at(code, base, n)?, value)?;
        }

        if !by_name {
            if n_kwonly != 0 {
                return Err(self.context().raise(Error::MissingKeywordOnly));
            }
            if flags & VARKEYWORDS != 0 {
                let kwargs = dict::new_dict(&mut self.heap)?;
                self.set_at(local_at(code, base, special)?, kwargs)?;
            }
            return Ok(());
        }

        let mut kwargs = Value::NULL;
        if flags & VARKEYWORDS != 0 {
            kwargs = dict::new_dict(&mut self.heap)?;
            self.set_at(local_at(code, base, special)?, kwargs)?;
        }
        for n in 0..args.keywords {
            let pair = args.start + args.positional + 2 * n;
            let (key, value) = (self.at(pair)?, self.at(pair + 1)?);
            self.context().charge(named);
            if let Some(found) = code.find_parameter(&self.heap, key, named)? {
                let slot = local_at(code, base, found)?;
                if !self.at(slot)?.is_null() {
                    return Err(self.context().raise(Error::MultipleValues(key)));
                }
                self.set_at(slot, value)?;
            } else if kwargs.is_null() {
                return Err(self.context().raise(Error::UnexpectedKeyword(key)));
            } else {
                // All of the names are hashed in this one step, each once.
                let len = string::text(&self.heap, key)?.map_or(0, |text| match text {
                    Text::Str(text) | Text::Bytes(text) => text.len(),
                });
                let cost = dict::rebuild_cost(&self.heap, kwargs)?;
                self.context().charge(cost.saturating_add(len / 4));
                let hash = dict::direct_hash(&self.heap, key)?.ok_or(Fault::Corrupt)?;
                if dict::get_hashed(&self.heap, kwargs, key, hash)?.is_some() {
                    return Err(self.context().raise(Error::MultipleValues(key)));
                }
                while !dict::reserve_step(&mut self.heap, kwargs)? {}
                if !dict::insert_new(&mut self.heap, kwargs, key, hash, value)? {
                    return Err(Fault::Corrupt);
                }
            }
        }

        for n in required..n_pos {
            let slot = local_at(code, base, n)?;
            if self.at(slot)?.is_null() {
                let value = self.item(defaults, n - required)?;
                self.set_at(slot, value)?;
            }
        }
        for n in (0..required).rev() {
            if self.at(local_at(code, base, n)?)?.is_null() {
                let error = Error::MissingPositional(number(n)?);
                return Err(self.context().raise(error));
            }
        }
        for n in n_pos..named {
            let slot = local_at(code, base, n)?;
            if !self.at(slot)?.is_null() {
                continue;
            }
            self.context().charge(n);
            let name = code.parameter(&self.heap, n)?;
            if name.is_null() {
                return Err(Fault::Corrupt);
            }
            let value = match kw_defaults {
                Value::NULL => None,
                _ => dict::get(&self.heap, kw_defaults, name)?,
            };
            let Some(value) = value else {
                return Err(self.context().raise(Error::MissingKeyword(name)));
            };
            self.set_at(slot, value)?;
        }
        Ok(())
    }

    pub(super) fn at(&self, slot: usize) -> Result<Value, Fault> {
        self.stack.get(slot).copied().ok_or(Fault::Corrupt)
    }

    fn set_at(&mut self, slot: usize, value: Value) -> Result<(), Fault> {
        *self.stack.get_mut(slot).ok_or(Fault::Corrupt)? = value;
        Ok(())
    }

    /// Item `n` of a tuple of defaults.
    fn item(&self, tuple: Value, n: usize) -> Result<Value, Fault> {
        self.heap.values(tuple)?.get(n).ok_or(Fault::Corrupt)
    }
}

/// Whether a call of `called` takes, for an instance of a class with a
/// built-in base, the value of that base: the built-in types and functions that
/// read their arguments by their kind. An argument that they keep or give back,
/// such as the function of `map` or the default of `next`, is left as it is.
/// `zip` and `map` are not here: their frames take one argument in each step,
/// and a call takes any number of them.
fn takes_base(called: Value) -> bool {
    [
        object::BOOL_TYPE,
        object::BYTEARRAY_TYPE,
        object::BYTES_TYPE,
        object::DICT_TYPE,
        object::ENUMERATE_TYPE,
        object::FILTER_TYPE,
        object::FLOAT_TYPE,
        object::FROZENSET_TYPE,
        object::INT_TYPE,
        object::LIST_TYPE,
        object::MEMORYVIEW_TYPE,
        object::RANGE_TYPE,
        object::REVERSED_TYPE,
        object::SET_TYPE,
        object::SLICE_TYPE,
        object::TUPLE_TYPE,
        object::ABS,
        object::CHR,
        object::HASH,
        object::HEX,
        object::ITER,
        object::LEN,
        object::NEXT,
        object::OCT,
    ]
    .contains(&called)
}
