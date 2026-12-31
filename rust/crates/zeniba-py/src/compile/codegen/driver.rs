//! The tasks of the compiler, and the passes over the scopes
//! (`mp_compile_to_raw_code`).

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/compile.c, MIT.
// Copyright (c) 2013-2020 Damien P. George
// The close-over tasks follow `py/scope.c`:
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/scope.c, MIT.

use super::assign::Assign;
use super::block::{self, get, number, set, set_number};
use super::comp::NAMES_PIECE;
use super::emit::Pass;
use super::error::{CompileError, Stop};
use super::expr::{is_name, list_item, list_len, name_of};
use super::rules::{INTERN_LEN, declared_name};
use super::scope::{self, IdKind, ScopeKind};
use super::stmt::Loop;
use super::{DROPPED_PIECE, State, TASK_VALUES};
use crate::compile::Rule;
use crate::compile::node::{self, Node};
use crate::heap::{Heap, Kind};
use crate::host::WORDS_PER_FUEL;
use crate::loader::MAX_NAME_LEN;
use crate::{BinaryOp, Class, Fault, UnaryOp, Value, dict, string};

macro_rules! tasks {
    ($($(#[$doc:meta])* $name:ident,)*) => {
        /// What a task does. Its value and numbers are given as `(value; b, c)`.
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        pub(super) enum Task {
            $($(#[$doc])* $name,)*
        }

        const TASKS: &[Task] = &[$(Task::$name,)*];
    };
}

tasks! {
    /// `(; scope, pass)`: starts a pass.
    Begin,
    /// `(; i)`: the names of the parameters from `i` on, one a task.
    ArgumentNames,
    /// `(;)`: appends the body of the scope.
    Body,
    /// `(at; scope, pass)`: ends the pass, the cells from the name `at` on
    /// first, and appends what comes next.
    End,
    /// `(; scope, at)`: looks at the names of a scope from `at` on, after its
    /// scope pass, for those that an outer function has.
    Analyse,
    /// `(name; walk, scope)`: looks for the name of a scope in `walk` and out.
    CloseSearch,
    /// `(name; walk)`: makes the name free in `walk` and out, up to the scope
    /// that has it.
    CloseParents,
    /// `(node; scope, at)`: a `nonlocal` name must have been found. The node
    /// is the statement with the name at `at`, or the target of a walrus.
    NonlocalCheck,
    /// `(free; scope, at * 4 + walk)`: the numbers of the locals, a piece.
    Compute,
    /// `(;)`: the block of the labels, then the other passes.
    Labels,

    /// `(node)`: `compile_node`.
    Node,
    /// `(node; 0, rest)`: the children from `rest` on, one after the other, as
    /// `compile_generic_all_nodes`: an error gets the line of its child.
    Children,
    /// `(node; end, at)`: the children from `at` to the one before `end`,
    /// for the loops of `compile.c` that keep no line.
    Elements,
    /// `(node; jump_if, label)`: `c_if_cond`.
    Cond,
    /// `(node; at, jump_if + 2 * (skip_last + 2 * label))`: `c_if_cond` of each
    /// child from `at` on.
    CondEach,
    /// `(if_stmt; at, end)`: the `elif` blocks from `at` on and the `else`.
    Elif,
    /// `(node; kind)`: `c_assign`.
    Assign,
    /// `(list; at, last)`: the targets of a chain of assignments.
    AssignEach,
    /// `(list; at, star + 1)`: the search for the starred target from `at` on,
    /// then the unpacking.
    FindStar,
    /// `(list; at)`: the stores of an unpacking.
    UnpackEach,
    /// `(node)`: `c_del_stmt`.
    Delete,
    /// `(list; at)`
    DeleteEach,
    /// `(or_test; at, any + 2 * label)`
    OrAndEach,
    /// `(comparison; at, label + 1)`
    CompareEach,
    /// `(expr; at)`: operands of one operator.
    Chain,
    /// `(term; at)`: operands and operators.
    Term,
    /// `(atom_expr; at)`: the trailers from `at` on.
    Trailers,
    /// `(arglist; at, seen)`
    Arguments,
    /// `(arglist; method)`: the call.
    CallEnd,
    /// `(; positional)`: a call without keywords.
    Call,
    /// `(dictorsetmaker; at, dict)`
    BraceEach,
    /// `(node; code)`: an error in its place.
    Fail,
    /// `(; op, invert)`
    Binary,
    /// `(; op)`
    Unary,
    /// `(; op, n)`: one of the `BUILD_*`.
    Build,
    /// `(; label, any)`
    JumpIfOrPop,
    DupTop,
    DupTopTwo,
    RotTwo,
    RotThree,
    StoreMap,
    LoadSubscr,
    StoreSubscr,
    DeleteSubscr,
    /// `(name)`
    LoadAttr,
    /// `(dotted_name; at)`: the attributes from the part `at` on.
    LoadAttrs,
    /// `(name)`
    StoreAttr,
    /// `(name)`
    DeleteAttr,
    /// `(name; super)`
    LoadMethod,
    /// `(name)`
    LoadId,
    /// `(name)`: a keyword.
    LoadStr,
    LoadNull,
    /// `(name)`: the global of the name, whatever the scope knows of it.
    LoadGlobal,
    /// `(; n, down)`: the depth of the stack changes by `n`.
    Adjust,
    /// `(; kind, label)`: the block of a `try` or `with`.
    Enter,
    /// `(;)`: its end.
    Leave,
    /// `(excepts; at, end)`: the `except` blocks from `at` on.
    Excepts,
    /// `(with_stmt; at)`: the items from `at` on, then the body.
    WithItems,
    /// `(; label)`
    WithCleanup,
    /// `(; label)`
    PopExceptJump,
    /// `(; n)`: `RAISE_VARARGS`.
    Raise,
    /// The depth of the stack goes up by one.
    Grow,
    /// The depth of the stack goes down by one.
    Shrink,
    /// `(funcdef or lambdef; at, seen)`: the defaults from `at` on, then the
    /// function.
    Defaults,
    /// `(funcdef or lambdef; at, star)`: the parameters, in the scope pass.
    Param,
    LambdaEnd,
    /// `(funcdef)`: makes the function.
    Function,
    /// `(node; at, index * 1024 + made)`: what the scope `index` closes over,
    /// then it is made a function. The node gives an error its line.
    CloseOver,
    /// `(decorated; at, calls)`: the decorators from `at` on, then what they
    /// decorate.
    Decorators,
    /// `(; calls)`: the calls of the decorators.
    DecoratorCalls,
    /// `(; break, continue)`: the loop around what follows, as in `Loop`.
    Loop,
    /// `(classdef)`: makes the class.
    Class,
    /// `(;)`: what a class returns.
    ClassEnd,
    /// `(list; at)`: the modules of an `import`.
    ImportEach,
    /// `(module; as)`: `IMPORT_NAME`.
    ImportModule,
    ImportStar,
    /// `(import_from; at, level)`: a `from` import, the dots from `at` on.
    ImportFrom,
    /// `(list; at)`: the names of a `from` import.
    FromNames,
    /// `(list; at)`: their stores.
    FromStores,
    /// `(comp_for; depth)`: one `for` of a comprehension.
    CompLoop,
    /// `(comp_iter; top, depth)`: what follows the targets of a `for`.
    CompIter,
    /// `(; depth)`: `STORE_COMP`.
    StoreComp,
    /// `GET_ITER`, with `Stack` the form that a `for` keeps on the stack.
    GetIter,
    GetIterStack,
    /// `(; label)`
    ForIter,
    ForIterEnd,
    Yield,
    YieldFrom,
    /// `(name)`: the scope rules and the store of `:=`.
    Walrus,
    /// `(statement; at)`: the names of a `global` statement.
    Global,
    /// `(statement; at)`: the names of a `nonlocal` statement.
    Nonlocal,
    /// `(; label)`
    PopJumpIfTrue,
    /// `(; label)`
    PopJumpIfFalse,
    /// `(; label)`
    Jump,
    /// `(; label)`: `label_assign`.
    Place,
    PopTop,
    LoadNone,
    Return,

    /// `(; at)`: lets go of the scopes from `at` on, and with them the tree.
    DropTree,
    /// `(;)`: the head of the image.
    WriteHead,
    /// `(; at)`: the names from `at` on.
    WriteNames,
    /// `(; at)`: the constants from `at` on, then the functions.
    WriteConstants,
    /// `(value; depth)`: one constant.
    WriteConstant,
    /// `(tuple; at, depth)`
    WriteItems,
    /// `(source; from)`: bytes of a block or of a static name.
    WriteBytes,
    /// `(; byte)`
    WriteByte,
    /// `(; value)`: an unsigned number.
    WriteNumber,
    /// `(;)`: the digits of a large integer, which is in the state.
    WriteInteger,
    /// `(; scope, depth)`
    WriteFunction,
    /// `(; scope, at * 64 + depth)`: the functions inside, from `at` on.
    WriteChildren,
    Finish,
}

/// The line of a value that is a node with one. A short `str` is a leaf in
/// MicroPython, which has none.
fn node_line(heap: &Heap<'_>, value: Value) -> Result<Option<u32>, Fault> {
    if let Class::Ref(_) = value.class()
        && heap.kind(value)? == Kind::Values
        && let Node::Branch(branch) = node::node(heap, value)?
    {
        if branch.rule == Rule::ConstObject
            && is_name(heap, node::child(heap, value, 0)?, INTERN_LEN)?
        {
            return Ok(None);
        }
        return Ok(Some(branch.line).filter(|&line| line > 0));
    }
    Ok(None)
}

impl Task {
    pub fn from_number(number: usize) -> Result<Self, Fault> {
        TASKS.get(number).copied().ok_or(Fault::Corrupt)
    }
}

const PASSES: [Pass; 4] = [Pass::Scope, Pass::StackSize, Pass::CodeSize, Pass::Emit];

impl State {
    /// The scope and the line of an error of the task on top. The line is that
    /// of the node of the task, else of the nearest statement around it, else
    /// of the tree of the scope (`compile_error_set_line`).
    pub(super) fn error_place(&self, heap: &Heap<'_>) -> Result<(usize, u32), Fault> {
        let top = self.top.checked_sub(1).ok_or(Fault::Corrupt)?;
        let array = get(heap, self.tasks, 0)?;
        let task = Task::from_number(number(heap, array, top * TASK_VALUES)?)?;
        // A pass starts, or the numbers of the locals are computed, while the
        // scope index is still that of the scope before. The writer has the
        // index of the last scope that was compiled.
        let index = if matches!(task, Task::Begin | Task::Compute | Task::WriteFunction) {
            number(heap, array, top * TASK_VALUES + 2)?
        } else {
            self.scope_index
        };
        if let Some(line) = node_line(heap, get(heap, array, top * TASK_VALUES + 1)?)? {
            return Ok((index, line));
        }
        // The statement lists below are those around the task, the inner ones
        // first. Each has the place of the statement after its current one.
        for at in (0..top).rev() {
            let from = at * TASK_VALUES;
            if number(heap, array, from)? != Task::Children as usize {
                continue;
            }
            let Some(item) = number(heap, array, from + 3)?.checked_sub(1) else {
                continue;
            };
            let list = get(heap, array, from + 1)?;
            if let Some(line) = node_line(heap, node::child(heap, list, item)?)? {
                return Ok((index, line));
            }
        }
        let tree = get(heap, self.scope(heap, index)?, scope::NODE)?;
        Ok((index, node_line(heap, tree)?.unwrap_or(1)))
    }

    pub(super) fn run(
        &mut self,
        heap: &mut Heap<'_>,
        task: Task,
        value: Value,
        b: usize,
        c: usize,
    ) -> Result<(), Stop> {
        match task {
            Task::Begin => self.begin(heap, b, c)?,
            Task::ArgumentNames => {
                if b < self.emit.argument_count(heap)? {
                    self.emit.argument_name(heap, b)?;
                    self.push(heap, Task::ArgumentNames, Value::NULL, b + 1, 0)?;
                } else {
                    self.push(heap, Task::Body, Value::NULL, 0, 0)?;
                }
            }
            Task::Body => self.body(heap)?,
            Task::End => self.end(heap, value, b, c)?,
            Task::Analyse => self.analyse(heap, b, c)?,
            Task::CloseSearch => self.close_search(heap, value, b, c)?,
            Task::CloseParents => self.close_parents(heap, value, b)?,
            Task::NonlocalCheck => {
                let scope = self.scope(heap, b)?;
                let name = if node::rule_of(heap, value)? == Some(Rule::NonlocalStmt) {
                    declared_name(heap, value, c)?.0
                } else {
                    name_of(heap, value)?
                };
                self.cost += scope::lookup_fuel(heap, name)?;
                let id = scope::find(heap, scope, name)?.ok_or(Fault::Corrupt)?;
                if id.kind == IdKind::GlobalImplicit {
                    return Err(CompileError::NoNonlocal.into());
                }
            }
            Task::Compute => {
                let scope = self.scope(heap, b)?;
                let outer = match scope::parent(heap, scope)? {
                    Some(parent) => Some(self.scope(heap, parent)?),
                    None => None,
                };
                let free = match value.as_int() {
                    Some(free) => usize::try_from(free).map_err(|_| Fault::Corrupt)?,
                    None => 0,
                };
                let done = scope::Numbering {
                    walk: c % 4,
                    at: c / 4,
                    free,
                    locals: number(heap, scope, scope::LOCALS)?,
                };
                self.cost += (NAMES_PIECE / 2) as u32;
                let done = scope::compute_things(heap, scope, outer, done, &mut self.cost)?
                    .ok_or(CompileError::TooManyLocals)?;
                // The next task first, as it allocates: the piece can be done
                // again, the counts of the scope cannot.
                if done.walk < scope::NUMBERED {
                    let free = block::int(done.free)?;
                    self.push(heap, Task::Compute, free, b, done.at * 4 + done.walk)?;
                    set_number(heap, scope, scope::LOCALS, done.locals)?;
                } else {
                    if b + 1 < self.scope_count {
                        self.push(heap, Task::Compute, Value::NULL, b + 1, 0)?;
                    } else {
                        self.push(heap, Task::Labels, Value::NULL, 0, 0)?;
                    }
                    if !scope::set_numbers(heap, scope, done)? {
                        return Err(CompileError::TooManyLocals.into());
                    }
                }
            }
            Task::Labels => {
                let labels = self.max_labels.max(1);
                // The allocation clears them.
                self.cost += (labels / WORDS_PER_FUEL) as u32;
                self.emit.labels = heap.alloc(Kind::Raw, labels)?;
                self.push(heap, Task::Begin, Value::NULL, 0, Pass::StackSize as usize)?;
            }
            Task::Node => self.node(heap, value)?,
            Task::Children => {
                let branch = node::branch(heap, value)?;
                if c < branch.len {
                    let child = node::child(heap, value, c)?;
                    self.push(heap, Task::Node, child, 0, 0)?;
                    self.push(heap, Task::Children, value, 0, c + 1)?;
                }
            }
            Task::Elements => {
                if c < b {
                    let child = node::child(heap, value, c)?;
                    self.push(heap, Task::Node, child, 0, 0)?;
                    self.push(heap, Task::Elements, value, b, c + 1)?;
                }
            }
            Task::Cond => self.cond(heap, value, b != 0, c)?,
            Task::CondEach => self.cond_each(heap, value, b, c)?,
            Task::Elif => self.elif(heap, value, b, c)?,
            Task::Assign => self.assign(heap, value, Assign::from_number(b)?)?,
            Task::AssignEach => self.assign_each(heap, value, b, c)?,
            Task::FindStar => self.find_star(heap, value, b, c)?,
            Task::UnpackEach => self.unpack_each(heap, value, b)?,
            Task::Delete => self.delete(heap, value)?,
            Task::DeleteEach => self.delete_each(heap, value, b)?,
            Task::OrAndEach => self.or_and_each(heap, value, b, c)?,
            Task::CompareEach => self.compare_each(heap, value, b, c)?,
            Task::Chain => self.chain(heap, value, b)?,
            Task::Term => self.term(heap, value, b)?,
            Task::Trailers => self.trailers(heap, value, b)?,
            Task::Arguments => self.arguments(heap, value, b, c)?,
            Task::CallEnd => self.call_end(heap, value, b)?,
            Task::Call => self.emit.call(heap, false, b, 0, false)?,
            Task::BraceEach => self.brace_each(heap, value, b, c != 0)?,
            Task::Fail => {
                let error = CompileError::from_code(b).ok_or(Fault::Corrupt)?;
                return Err(error.into());
            }
            Task::Binary => {
                let op = BinaryOp::from_code(b as u32).ok_or(Fault::Corrupt)?;
                self.emit.binary_op(heap, op, c != 0)?;
            }
            Task::Unary => {
                let op = UnaryOp::from_code(b as u32).ok_or(Fault::Corrupt)?;
                self.emit.unary_op(heap, op)?;
            }
            Task::Build => self.build(heap, b, c)?,
            Task::JumpIfOrPop => self.emit.jump_if_or_pop(heap, c != 0, b)?,
            Task::DupTop => self.emit.dup_top(heap)?,
            Task::DupTopTwo => self.emit.dup_top_two(heap)?,
            Task::RotTwo => self.emit.rot_two(heap)?,
            Task::RotThree => self.emit.rot_three(heap)?,
            Task::StoreMap => self.emit.store_map(heap)?,
            Task::LoadSubscr => self.emit.load_subscr(heap)?,
            Task::StoreSubscr => self.emit.store_subscr(heap)?,
            Task::DeleteSubscr => self.emit.delete_subscr(heap)?,
            Task::LoadAttr => self.emit.load_attr(heap, value)?,
            Task::LoadAttrs => {
                if b < list_len(heap, value, Rule::DottedName)? {
                    let part = list_item(heap, value, Rule::DottedName, b)?;
                    self.emit.load_attr(heap, part)?;
                    self.push(heap, Task::LoadAttrs, value, b + 1, 0)?;
                }
            }
            Task::StoreAttr => self.emit.store_attr(heap, value)?,
            Task::DeleteAttr => self.emit.delete_attr(heap, value)?,
            Task::LoadMethod => self.emit.load_method(heap, value, b != 0)?,
            Task::LoadId => self.emit.load_id(heap, value)?,
            Task::LoadStr => self.emit.load_str(heap, value)?,
            Task::LoadNull => self.emit.load_null(heap)?,
            Task::LoadGlobal => self.emit.load_global(heap, value)?,
            Task::Adjust => {
                let by = i32::try_from(b).map_err(|_| Fault::Corrupt)?;
                self.emit.adjust(heap, if c == 0 { by } else { -by })?;
            }
            Task::Enter => self.enter_block(heap, b, c)?,
            Task::Leave => self.leave_block(heap)?,
            Task::Excepts => self.excepts(heap, value, b, c)?,
            Task::WithItems => self.with_items(heap, value, b)?,
            Task::WithCleanup => self.emit.with_cleanup(heap, b)?,
            Task::PopExceptJump => self.emit.pop_except_jump(heap, b)?,
            Task::Raise => {
                let n = u8::try_from(b).map_err(|_| Fault::Corrupt)?;
                self.emit.raise(heap, n)?;
            }
            Task::Grow => self.emit.adjust(heap, 1)?,
            Task::Shrink => self.emit.adjust(heap, -1)?,
            Task::Defaults => self.defaults(heap, value, b, c)?,
            Task::Param => self.param(heap, value, b, c != 0)?,
            Task::LambdaEnd => self.lambda_end(heap)?,
            Task::Function => self.function(heap, value)?,
            Task::CloseOver => self.close_over_names(heap, value, b, c)?,
            Task::Decorators => self.decorators(heap, value, b, c)?,
            Task::DecoratorCalls => self.decorator_calls(heap, b)?,
            Task::Loop => {
                let level = value.as_int().and_then(|n| usize::try_from(n).ok());
                self.inner = Loop {
                    brk: b,
                    cont: c,
                    level: level.ok_or(Fault::Corrupt)?,
                };
            }
            Task::Class => self.class(heap, value)?,
            Task::ClassEnd => self.class_end(heap)?,
            Task::ImportEach => self.import_each(heap, value, b)?,
            Task::ImportModule => self.import_module(heap, value, b != 0)?,
            Task::ImportStar => self.emit.import_star(heap)?,
            Task::ImportFrom => self.import_from(heap, value, b, c)?,
            Task::FromNames => self.imported_names(heap, value, b)?,
            Task::FromStores => self.imported_stores(heap, value, b)?,
            Task::CompLoop => self.comprehension_loop(heap, value, b)?,
            Task::CompIter => self.comprehension_iter(heap, value, b, c)?,
            Task::StoreComp => self.store_element(heap, b)?,
            Task::GetIter => self.emit.get_iter(heap, false)?,
            Task::GetIterStack => self.emit.get_iter(heap, true)?,
            Task::ForIter => self.emit.for_iter(heap, b)?,
            Task::ForIterEnd => self.emit.for_iter_end(heap)?,
            Task::Yield => self.emit.yield_value(heap, false)?,
            Task::YieldFrom => self.yield_from(heap)?,
            Task::Walrus => self.walrus(heap, value)?,
            Task::Global => self.names(heap, value, b, true)?,
            Task::Nonlocal => self.names(heap, value, b, false)?,
            Task::PopJumpIfTrue => self.emit.pop_jump_if(heap, true, b)?,
            Task::PopJumpIfFalse => self.emit.pop_jump_if(heap, false, b)?,
            Task::Jump => self.emit.jump(heap, b)?,
            Task::Place => self.emit.label_assign(heap, b)?,
            Task::PopTop => self.emit.pop_top(heap)?,
            Task::LoadNone => self.emit.load_none(heap)?,
            Task::Return => self.emit.return_value(heap)?,
            Task::DropTree => self.drop_tree(heap, b)?,
            Task::WriteHead => self.write_head(heap)?,
            Task::WriteNames => self.write_name(heap, b)?,
            Task::WriteConstants => self.write_constants(heap, b)?,
            Task::WriteConstant => self.write_constant(heap, value, b)?,
            Task::WriteItems => self.write_items(heap, value, b, c)?,
            Task::WriteBytes => self.write_bytes(heap, value, b)?,
            Task::WriteByte => self.append(heap, &[b as u8])?,
            Task::WriteNumber => self.append_number(heap, b)?,
            Task::WriteInteger => self.write_integer(heap)?,
            Task::WriteFunction => self.write_function(heap, b, c)?,
            Task::WriteChildren => self.write_children(heap, b, c)?,
            Task::Finish => self.finish(heap)?,
        }
        Ok(())
    }

    /// `compile_scope` up to the prelude.
    fn begin(&mut self, heap: &mut Heap<'_>, index: usize, pass: usize) -> Result<(), Stop> {
        let pass = *PASSES.get(pass).ok_or(Fault::Corrupt)?;
        self.scope_index = index;
        self.next_label = 0;
        if index == 0 && pass == Pass::Scope {
            // The first name is that of the file.
            let (file, _) = dict::entry_at(heap, self.emit.tables.names, 0)?;
            if string::str_bytes(heap, file)?.len() > MAX_NAME_LEN {
                return Err(CompileError::NameTooLong.into());
            }
        }
        let scope = self.scope(heap, index)?;
        self.emit.start_pass(heap, pass, scope)?;
        self.push(heap, Task::ArgumentNames, Value::NULL, 0, 0)
    }

    /// The rest of `compile_scope`.
    fn body(&mut self, heap: &mut Heap<'_>) -> Result<(), Stop> {
        let (index, pass) = (self.scope_index, self.emit.pass);
        let scope = self.scope(heap, index)?;
        let root = get(heap, scope, scope::NODE)?;
        match scope::kind(heap, scope)? {
            ScopeKind::Module => {
                if node::rule_of(heap, root)? == Some(Rule::EvalInput) {
                    // Only the expression: its value is what the code returns.
                    let expression = node::child(heap, root, 0)?;
                    self.push(heap, Task::Node, expression, 0, 0)?;
                } else {
                    self.push(heap, Task::Node, root, 0, 0)?;
                    self.push(heap, Task::LoadNone, Value::NULL, 0, 0)?;
                }
            }
            ScopeKind::Lambda => self.lambda_body(heap, root)?,
            kind @ (ScopeKind::ListComp
            | ScopeKind::DictComp
            | ScopeKind::SetComp
            | ScopeKind::GenExpr) => self.comprehension_body(heap, root, kind)?,
            ScopeKind::Function => self.function_body(heap, root)?,
            ScopeKind::Class => self.class_body(heap, root)?,
        }
        self.push(heap, Task::Return, Value::NULL, 0, 0)?;
        self.push(heap, Task::End, Value::NULL, index, pass as usize)?;
        Ok(())
    }

    fn end(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        index: usize,
        pass: usize,
    ) -> Result<(), Stop> {
        let pass = *PASSES.get(pass).ok_or(Fault::Corrupt)?;
        // All passes but the first write the cells, a piece in a task.
        if pass != Pass::Scope {
            let at = value.as_int().and_then(|at| usize::try_from(at).ok());
            let at = at.unwrap_or(0);
            self.cost += (NAMES_PIECE / 8) as u32;
            let next = self.emit.cells(heap, at, NAMES_PIECE)?;
            let scope = self.scope(heap, index)?;
            if next < scope::id_count(heap, scope)? {
                let next = block::int(next)?;
                return self.push(heap, Task::End, next, index, pass as usize);
            }
        }
        let complete = self.emit.end_pass(heap)?;
        let next = |pass: Pass| pass as usize;
        match pass {
            Pass::Scope => self.push(heap, Task::Analyse, Value::NULL, index, 0)?,
            Pass::StackSize => {
                self.push(heap, Task::Begin, Value::NULL, index, next(Pass::CodeSize))?;
            }
            Pass::CodeSize => {
                self.push(heap, Task::Begin, Value::NULL, index, next(Pass::Emit))?;
            }
            Pass::Emit if !complete => {
                self.push(heap, Task::Begin, Value::NULL, index, next(Pass::Emit))?;
            }
            Pass::Emit if index + 1 < self.scope_count => {
                let pass = next(Pass::StackSize);
                self.push(heap, Task::Begin, Value::NULL, index + 1, pass)?;
            }
            Pass::Emit => self.push(heap, Task::DropTree, Value::NULL, 0, 0)?,
        }
        Ok(())
    }

    /// The code is complete, so the writer needs neither the tree nor the
    /// labels. The scopes let go of their nodes from `at` on, a part of them
    /// in a task.
    fn drop_tree(&mut self, heap: &mut Heap<'_>, at: usize) -> Result<(), Stop> {
        let end = self.scope_count.min(at + DROPPED_PIECE);
        for index in at..end {
            let scope = self.scope(heap, index)?;
            set(heap, scope, scope::NODE, Value::NULL)?;
        }
        self.cost += ((end - at) / 8) as u32;
        if end < self.scope_count {
            return self.push(heap, Task::DropTree, Value::NULL, end, 0);
        }
        self.root = Value::NULL;
        self.emit.labels = Value::NULL;
        self.push(heap, Task::WriteHead, Value::NULL, 0, 0)
    }

    /// The close-over pass after the scope pass of a scope, one name a task.
    fn analyse(&mut self, heap: &mut Heap<'_>, index: usize, at: usize) -> Result<(), Stop> {
        let scope = self.scope(heap, index)?;
        if at < scope::id_count(heap, scope)? {
            let (name, id) = scope::id_at(heap, scope, at)?;
            if id.kind == IdKind::GlobalImplicit
                && let Some(parent) = scope::parent(heap, scope)?
            {
                self.push(heap, Task::CloseSearch, name, parent, index)?;
            }
            self.push(heap, Task::Analyse, Value::NULL, index, at + 1)?;
        } else {
            self.max_labels = self.max_labels.max(self.next_label);
            if index + 1 < self.scope_count {
                let pass = Pass::Scope as usize;
                self.push(heap, Task::Begin, Value::NULL, index + 1, pass)?;
            } else {
                self.push(heap, Task::Compute, Value::NULL, 0, 0)?;
            }
        }
        Ok(())
    }

    /// `scope_check_to_close_over`, one scope a task. The module is not looked
    /// at: its names are globals.
    fn close_search(
        &mut self,
        heap: &mut Heap<'_>,
        name: Value,
        walk: usize,
        index: usize,
    ) -> Result<(), Stop> {
        let outer = self.scope(heap, walk)?;
        let Some(next) = scope::parent(heap, outer)? else {
            return Ok(());
        };
        self.cost += scope::lookup_fuel(heap, name)?;
        match scope::find(heap, outer, name)? {
            Some(id) if matches!(id.kind, IdKind::Local | IdKind::Cell | IdKind::Free) => {
                let scope = self.scope(heap, index)?;
                self.cost += 2 * scope::lookup_fuel(heap, name)?;
                let mut own = scope::find(heap, scope, name)?.ok_or(Fault::Corrupt)?;
                own.kind = IdKind::Free;
                if !scope::put(heap, scope, name, own)? {
                    return Err(Stop::Again);
                }
                let parent = scope::parent(heap, scope)?.ok_or(Fault::Corrupt)?;
                self.push(heap, Task::CloseParents, name, parent, 0)?;
            }
            Some(_) => {}
            None => self.push(heap, Task::CloseSearch, name, next, index)?,
        }
        Ok(())
    }

    /// `scope_close_over_in_parents`, one scope a task.
    fn close_parents(&mut self, heap: &mut Heap<'_>, name: Value, walk: usize) -> Result<(), Stop> {
        let scope = self.scope(heap, walk)?;
        let parent = scope::parent(heap, scope)?.ok_or(Fault::Corrupt)?;
        self.cost += 2 * scope::lookup_fuel(heap, name)?;
        let Some(mut id) = scope::find_or_add(heap, scope, name, IdKind::Undecided)? else {
            return Err(Stop::Again);
        };
        // The task for the outer scope first: after `NoSpace` this one has to
        // find the name as it was.
        if id.kind == IdKind::Undecided {
            self.push(heap, Task::CloseParents, name, parent, 0)?;
            id.kind = IdKind::Free;
        } else if id.kind == IdKind::Local {
            id.kind = IdKind::Cell;
        }
        if !scope::put(heap, scope, name, id)? {
            return Err(Stop::Again);
        }
        Ok(())
    }

    /// `compile_global_nonlocal_stmt` for the name at `at`, and the task for
    /// the next one. All tasks are appended before the name changes: after
    /// `NoSpace` the same name has to be found as it was, or a `nonlocal` one
    /// counts as redefined.
    pub(super) fn declare(
        &mut self,
        heap: &mut Heap<'_>,
        statement: Value,
        at: usize,
        global: bool,
    ) -> Result<(), Stop> {
        let (name, more) = declared_name(heap, statement, at)?;
        let next = more.then_some(if global { Task::Global } else { Task::Nonlocal });
        self.declare_name(heap, name, statement, at, next, global)
    }

    /// `compile_declare_global` or `compile_declare_nonlocal`. `node` is the
    /// statement or the name whose line an error has, `next` a task for the
    /// name after this one.
    pub(super) fn declare_name(
        &mut self,
        heap: &mut Heap<'_>,
        name: Value,
        node: Value,
        at: usize,
        next: Option<Task>,
        global: bool,
    ) -> Result<(), Stop> {
        // The name is hashed to find and to keep it, here and in the module.
        self.cost += 2 * scope::lookup_fuel(heap, name)?;
        let scope = self.scope(heap, self.scope_index)?;
        let Some(mut id) = scope::find_or_add(heap, scope, name, IdKind::Undecided)? else {
            return Err(Stop::Again);
        };
        if global {
            if !matches!(id.kind, IdKind::Undecided | IdKind::GlobalExplicit) {
                return Err(CompileError::RedefinedGlobal.into());
            }
            id.kind = IdKind::GlobalExplicit;
            if let Some(task) = next {
                self.push(heap, task, node, at + 1, 0)?;
            }
            if !scope::put(heap, scope, name, id)? {
                return Err(Stop::Again);
            }
            // If the module has the name already, it is global there too.
            let module = self.scope(heap, 0)?;
            if let Some(mut outer) = scope::find(heap, module, name)? {
                outer.kind = IdKind::GlobalExplicit;
                if !scope::put(heap, module, name, outer)? {
                    return Err(Stop::Again);
                }
            }
        } else if id.kind == IdKind::Undecided {
            let parent = scope::parent(heap, scope)?.ok_or(Fault::Corrupt)?;
            let index = self.scope_index;
            self.push(heap, Task::CloseSearch, name, parent, index)?;
            self.push(heap, Task::NonlocalCheck, node, index, at)?;
            if let Some(task) = next {
                self.push(heap, task, node, at + 1, 0)?;
            }
            id.kind = IdKind::GlobalImplicit;
            if !scope::put(heap, scope, name, id)? {
                return Err(Stop::Again);
            }
        } else if id.kind != IdKind::Free {
            return Err(CompileError::RedefinedNonlocal.into());
        } else if let Some(task) = next {
            self.push(heap, task, node, at + 1, 0)?;
        }
        Ok(())
    }
}
