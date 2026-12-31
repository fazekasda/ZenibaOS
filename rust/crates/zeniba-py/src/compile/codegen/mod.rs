//! The compiler: from the tree of the [parser](super::parser) to a `.mpy` image,
//! with the bytecode that `mpy-cross` makes (`py/compile.c`, `py/scope.c` and
//! `py/emitbc.c`).
//!
//! It does not recurse. Its work is a stack of tasks: a task is a call that is
//! still to be made, such as "compile this node" or "place this label". A rule
//! of the grammar is a function that appends the tasks of what `compile.c` does
//! for it, in its order, so it reads as `compile.c` does. The passes over the
//! scopes and the writing of the image are tasks too.
//!
//! All its state is in one block, which [`new_compiler`] makes, and in the
//! blocks that it refers to, so a collection may run between two calls of
//! [`compile_step`]. After [`Fault::NoSpace`] the compiler has not moved on and
//! the same call can be repeated: a step only appends above the task that it
//! runs, and takes that one off once nothing can fail any more.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/compile.c, MIT.
// Copyright (c) 2013-2020 Damien P. George

mod assign;
mod block;
mod comp;
mod driver;
mod emit;
mod error;
mod except;
mod expr;
mod func;
mod image;
mod rules;
mod scope;
mod stmt;
mod tables;
#[cfg(test)]
mod tests;
#[cfg(test)]
mod tests_comp;
#[cfg(test)]
mod tests_except;
#[cfg(test)]
mod tests_expr;
#[cfg(test)]
mod tests_func;
#[cfg(test)]
mod tests_mpy;
#[cfg(test)]
mod tests_stmt;
#[cfg(test)]
mod tests_walks;

pub use error::CompileError;

use crate::compile::parser::Input;
use crate::heap::{Heap, Kind};
use crate::host::WORDS_PER_FUEL;
use crate::int::TO_STR_SLOTS;
use crate::{Fault, Value};
use block::{get, int, number, set, set_number};
use emit::{EMIT_FIELDS, Emit};
use error::Stop;
use scope::ScopeKind;
use tables::Tables;

/// The most tasks that can wait at once, which limits the nesting of the source.
/// A level of the tree adds a few, and the parser takes 8,192 rules.
pub const MAX_TASKS: usize = 1 << 16;
/// The values of a task: what it is, a value and two numbers.
const TASK_VALUES: usize = 4;
/// The scopes that one task takes the tree from.
const DROPPED_PIECE: usize = 256;
/// The fuel of a step that moves a dictionary on, which writes at most 512
/// words. What it reads of the slots, the dictionary counts.
const REBUILD_FUEL: u32 = 32;

/// How far a compilation has got.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Compiled {
    /// The fuel is used up.
    More,
    /// The `bytes` of the `.mpy` image, which the
    /// [loader](crate::loader::new_loader) takes.
    Done(Value),
    /// The source is wrong. The compiler is of no further use.
    Failed {
        error: CompileError,
        /// From 1.
        line: u32,
        /// The name of the module or function, as a traceback names it.
        block: Value,
    },
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Status {
    Running,
    Done,
    Failed,
}

/// The values of the block of a compiler, before those of the [`Emit`] and of
/// the integer that is written.
#[derive(Clone, Copy)]
enum Field {
    Status,
    Root,
    /// A holder of the array of the tasks.
    Tasks,
    Top,
    /// A holder of the array of the scopes.
    Scopes,
    ScopeCount,
    ScopeIndex,
    NextLabel,
    MaxLabels,
    /// A holder of the `bytes` of the image.
    Out,
    OutLen,
    Error,
    ErrorLine,
    ErrorBlock,
    Result,
    BreakLabel,
    ContinueLabel,
    LoopLevel,
    ExceptLevel,
    Repl,
}

const OWN_FIELDS: usize = Field::Repl as usize + 1;
const FIELDS: usize = OWN_FIELDS + EMIT_FIELDS + TO_STR_SLOTS;

/// The state of a compiler as a plain value. A step changes a copy, which is
/// dropped if the step fails.
#[derive(Clone, Copy)]
struct State {
    status: Status,
    root: Value,
    tasks: Value,
    top: usize,
    scopes: Value,
    scope_count: usize,
    /// The scope that is being compiled.
    scope_index: usize,
    next_label: usize,
    max_labels: usize,
    /// The loop around the statement that is being compiled.
    inner: stmt::Loop,
    /// The blocks of `try` and `with` around it, `cur_except_level`.
    except_level: usize,
    /// Whether expression statements of the module print their value.
    repl: bool,
    out: Value,
    out_len: usize,
    error: usize,
    error_line: u32,
    error_block: Value,
    result: Value,
    emit: Emit,
    /// The state of a large integer under way to text.
    integer: [Value; TO_STR_SLOTS],
    /// Where the next task is appended, only meaningful during a step.
    next: usize,
    /// The fuel that a step used beyond one.
    cost: u32,
}

impl State {
    fn save(&self, heap: &mut Heap<'_>, compiler: Value) -> Result<(), Fault> {
        use Field as F;
        let values = [
            (F::Status, int(self.status as usize)?),
            (F::Root, self.root),
            (F::Tasks, self.tasks),
            (F::Top, int(self.top)?),
            (F::Scopes, self.scopes),
            (F::ScopeCount, int(self.scope_count)?),
            (F::ScopeIndex, int(self.scope_index)?),
            (F::NextLabel, int(self.next_label)?),
            (F::MaxLabels, int(self.max_labels)?),
            (F::Out, self.out),
            (F::OutLen, int(self.out_len)?),
            (F::Error, int(self.error)?),
            (F::ErrorLine, int(self.error_line as usize)?),
            (F::ErrorBlock, self.error_block),
            (F::Result, self.result),
            (F::BreakLabel, int(self.inner.brk)?),
            (F::ContinueLabel, int(self.inner.cont)?),
            (F::LoopLevel, int(self.inner.level)?),
            (F::ExceptLevel, int(self.except_level)?),
            (F::Repl, int(self.repl.into())?),
        ];
        for (field, value) in values {
            set(heap, compiler, field as usize, value)?;
        }
        let emit = self.emit.save()?;
        for (at, value) in emit.iter().chain(&self.integer).enumerate() {
            set(heap, compiler, OWN_FIELDS + at, *value)?;
        }
        Ok(())
    }

    fn load(heap: &Heap<'_>, compiler: Value) -> Result<Self, Fault> {
        use Field as F;
        let value = |field: F| get(heap, compiler, field as usize);
        let count = |field: F| number(heap, compiler, field as usize);
        let mut emit = [Value::NULL; EMIT_FIELDS];
        let mut integer = [Value::NULL; TO_STR_SLOTS];
        for (at, place) in emit.iter_mut().chain(&mut integer).enumerate() {
            *place = get(heap, compiler, OWN_FIELDS + at)?;
        }
        Ok(Self {
            status: match count(F::Status)? {
                0 => Status::Running,
                1 => Status::Done,
                _ => Status::Failed,
            },
            root: value(F::Root)?,
            tasks: value(F::Tasks)?,
            top: count(F::Top)?,
            scopes: value(F::Scopes)?,
            scope_count: count(F::ScopeCount)?,
            scope_index: count(F::ScopeIndex)?,
            next_label: count(F::NextLabel)?,
            max_labels: count(F::MaxLabels)?,
            inner: stmt::Loop {
                brk: count(F::BreakLabel)?,
                cont: count(F::ContinueLabel)?,
                level: count(F::LoopLevel)?,
            },
            except_level: count(F::ExceptLevel)?,
            repl: count(F::Repl)? != 0,
            out: value(F::Out)?,
            out_len: count(F::OutLen)?,
            error: count(F::Error)?,
            error_line: count(F::ErrorLine)? as u32,
            error_block: value(F::ErrorBlock)?,
            result: value(F::Result)?,
            emit: Emit::load(&emit)?,
            integer,
            next: 0,
            cost: 0,
        })
    }

    fn outcome(&self) -> Result<Compiled, Fault> {
        Ok(match self.status {
            Status::Running => Compiled::More,
            Status::Done => Compiled::Done(self.result),
            Status::Failed => Compiled::Failed {
                error: CompileError::from_code(self.error).ok_or(Fault::Corrupt)?,
                line: self.error_line,
                block: self.error_block,
            },
        })
    }

    // Tasks.

    /// Appends a task. The tasks of one step run in the order in which they
    /// were appended.
    fn push(
        &mut self,
        heap: &mut Heap<'_>,
        task: driver::Task,
        value: Value,
        b: usize,
        c: usize,
    ) -> Result<(), Stop> {
        if self.next >= MAX_TASKS {
            return Err(CompileError::TooDeep.into());
        }
        let mut array = get(heap, self.tasks, 0)?;
        let used = self.next * TASK_VALUES;
        let copied = block::grow(heap, &mut array, used, used + TASK_VALUES)?;
        if copied > 0 {
            set(heap, self.tasks, 0, array)?;
            self.cost += (copied / 16) as u32;
        }
        set_number(heap, array, used, task as usize)?;
        set(heap, array, used + 1, value)?;
        set_number(heap, array, used + 2, b)?;
        set_number(heap, array, used + 3, c)?;
        self.next += 1;
        Ok(())
    }

    /// Runs the task on top, and puts what it appended in its place.
    fn piece(&mut self, heap: &mut Heap<'_>) -> Result<(), Stop> {
        let at = self.top.checked_sub(1).ok_or(Fault::Corrupt)?;
        let array = get(heap, self.tasks, 0)?;
        let from = at * TASK_VALUES;
        let task = driver::Task::from_number(number(heap, array, from)?)?;
        let value = get(heap, array, from + 1)?;
        let b = number(heap, array, from + 2)?;
        let c = number(heap, array, from + 3)?;
        self.next = self.top;
        self.run(heap, task, value, b, c)?;

        // The first of the new tasks is to run next, so it goes on top.
        let array = get(heap, self.tasks, 0)?;
        let added = self.next - self.top;
        for i in 0..added / 2 {
            let low = (self.top + i) * TASK_VALUES;
            let high = (self.next - 1 - i) * TASK_VALUES;
            for k in 0..TASK_VALUES {
                let x = get(heap, array, low + k)?;
                let y = get(heap, array, high + k)?;
                set(heap, array, low + k, y)?;
                set(heap, array, high + k, x)?;
            }
        }
        heap.copy_values(
            array,
            self.top * TASK_VALUES,
            array,
            from,
            added * TASK_VALUES,
        )?;
        self.top = at + added;
        // What is above holds nothing, so that the tree can go.
        for above in self.top..self.next {
            set(heap, array, above * TASK_VALUES + 1, Value::NULL)?;
        }
        Ok(())
    }

    fn label(&mut self) -> usize {
        let label = self.next_label;
        self.next_label += 1;
        label
    }

    fn scope(&self, heap: &Heap<'_>, index: usize) -> Result<Value, Fault> {
        get(heap, get(heap, self.scopes, 0)?, index)
    }

    /// Ends the compilation as failed, with the scope `index` as the block.
    fn fail(
        &mut self,
        heap: &Heap<'_>,
        error: CompileError,
        index: usize,
        line: u32,
    ) -> Result<(), Fault> {
        let scope = self.scope(heap, index)?;
        self.status = Status::Failed;
        self.error = error.code();
        self.error_line = line;
        self.error_block = get(heap, scope, scope::NAME)?;
        Ok(())
    }
}

/// A compiler of the tree at `root`, from the source file with the name `file`.
/// `input` is what the parser was asked for: with [`Input::Single`] an
/// expression statement of the module prints its value.
pub fn new_compiler(
    heap: &mut Heap<'_>,
    root: Value,
    file: Value,
    input: Input,
) -> Result<Value, Fault> {
    let tables = Tables::new(heap, file)?;
    let tasks = heap.alloc(Kind::Values, 1)?;
    let array = heap.alloc(Kind::Values, 64 * TASK_VALUES)?;
    set(heap, tasks, 0, array)?;
    let scopes = heap.alloc(Kind::Values, 1)?;
    let array = heap.alloc(Kind::Values, 4)?;
    set(heap, scopes, 0, array)?;
    let module = scope::new_scope(
        heap,
        ScopeKind::Module,
        None,
        root,
        ScopeKind::Module.simple_name(),
    )?;
    set(heap, array, 0, module)?;
    let out = heap.alloc(Kind::Values, 1)?;
    let bytes = heap.alloc_bytes_uninit(Kind::Bytes, 256)?;
    set(heap, out, 0, bytes)?;

    let compiler = heap.alloc(Kind::Values, FIELDS)?;
    let mut state = State {
        status: Status::Running,
        root,
        tasks,
        top: 0,
        scopes,
        scope_count: 1,
        scope_index: 0,
        next_label: 0,
        max_labels: 0,
        inner: stmt::Loop {
            brk: 0,
            cont: 0,
            level: 0,
        },
        except_level: 0,
        repl: input == Input::Single,
        out,
        out_len: 0,
        error: 0,
        error_line: 0,
        error_block: Value::NULL,
        result: Value::NULL,
        emit: Emit::new(tables),
        integer: [Value::NULL; TO_STR_SLOTS],
        next: 0,
        cost: 0,
    };
    // The first task is the only one that is not appended by a task.
    state
        .push(
            heap,
            driver::Task::Begin,
            Value::NULL,
            0,
            emit::Pass::Scope as usize,
        )
        .map_err(|_| Fault::NoSpace)?;
    state.top = 1;
    state.save(heap, compiler)?;
    Ok(compiler)
}

/// The fuel of what the step's dictionaries have read past what every look-up
/// may, which names with one hash make much.
fn read_fuel(heap: &Heap<'_>) -> u32 {
    let words = heap.take_read(WORDS_PER_FUEL);
    u32::try_from(words / WORDS_PER_FUEL).unwrap_or(u32::MAX - 1)
}

/// Does about `fuel` pieces of work, and at least one. After [`Compiled::Done`]
/// or [`Compiled::Failed`] it gives the same again.
pub fn compile_step(
    heap: &mut Heap<'_>,
    compiler: Value,
    fuel: &mut u32,
) -> Result<Compiled, Fault> {
    let mut state = State::load(heap, compiler)?;
    while state.status == Status::Running {
        (state.cost, state.emit.cost) = (0, 0);
        let before = state;
        match state.piece(heap) {
            Ok(()) => {}
            // The same piece again, as after a part of the growth of a
            // dictionary. What was done for it stays charged.
            Err(stop @ (Stop::Again | Stop::More)) => {
                let cost = (state.cost, state.emit.cost);
                state = before;
                (state.cost, state.emit.cost) = cost;
                if matches!(stop, Stop::Again) {
                    state.cost = state.cost.saturating_add(REBUILD_FUEL);
                }
            }
            // A step that ends in an error has done its work too.
            Err(Stop::Error(error)) => {
                let (index, line) = before.error_place(heap)?;
                let cost = (state.cost, state.emit.cost);
                state = before;
                (state.cost, state.emit.cost) = cost;
                state.fail(heap, error, index, line)?;
            }
            Err(Stop::Fault(fault)) => {
                let cost = state.cost.saturating_add(state.emit.cost);
                *fuel = fuel.saturating_sub(cost.saturating_add(read_fuel(heap) + 1));
                before.save(heap, compiler)?;
                return Err(fault);
            }
        }
        let cost = state.cost.saturating_add(state.emit.cost);
        *fuel = fuel.saturating_sub(cost.saturating_add(read_fuel(heap) + 1));
        if *fuel == 0 {
            break;
        }
    }
    state.save(heap, compiler)?;
    state.outcome()
}
