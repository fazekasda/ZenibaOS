//! The scopes inside a scope and their parameters (`def`, `lambda`,
//! comprehensions and generator expressions), `yield` and the walrus.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/compile.c, MIT.
// Copyright (c) 2013-2020 Damien P. George

use super::State;
use super::assign::Assign;
use super::block::{self, get, number, set, set_number};
use super::driver::Task;
use super::emit::{Comprehension, Pass};
use super::error::{CompileError, Stop};
use super::expr::{list_item, list_len, name_of};
use super::scope::{self, IS_DBL_STAR_PARAM, IS_PARAM, IS_STAR_PARAM, Id, IdKind, ScopeKind};
use crate::compile::Rule;
use crate::compile::lexer::TokenKind;
use crate::compile::node::{self, Node};
use crate::heap::Heap;
use crate::{Fault, Value, code, names, opcode};

/// The child of a `comp_for` that the parser left blank, for the scope that the
/// node makes.
const COMP_BLANK: usize = 3;
/// The names that one task looks at for a function to close over.
pub(super) const NAMES_PIECE: usize = 64;

/// How the parameters of a `def` and of a `lambda` are written in the tree.
pub(super) struct Params {
    list: Rule,
    name: Rule,
    star: Rule,
    double_star: Rule,
    /// The child of the node with the list, that of a parameter with its
    /// default, and the child of the node that the parser left blank.
    at: usize,
    default: usize,
    blank: usize,
}

/// `funcdef`: name, parameters, return annotation, body, blank.
const DEF: Params = Params {
    list: Rule::Typedargslist,
    name: Rule::TypedargslistName,
    star: Rule::TypedargslistStar,
    double_star: Rule::TypedargslistDblStar,
    at: 1,
    default: 2,
    blank: 4,
};

/// `lambdef`: parameters, body, blank.
const LAMBDA: Params = Params {
    list: Rule::Varargslist,
    name: Rule::VarargslistName,
    star: Rule::VarargslistStar,
    double_star: Rule::VarargslistDblStar,
    at: 0,
    default: 1,
    blank: 2,
};

fn params_of(heap: &Heap<'_>, node: Value) -> Result<&'static Params, Fault> {
    Ok(if node::rule_of(heap, node)? == Some(Rule::Funcdef) {
        &DEF
    } else {
        &LAMBDA
    })
}

// What `compile_funcdef_lambdef_param` has seen.
const STAR: usize = 1;
const DEFAULT: usize = 2;
const DICT: usize = 4;

fn set_child(heap: &mut Heap<'_>, node: Value, at: usize, child: Value) -> Result<(), Fault> {
    set(heap, node, at + 1, child)
}

impl State {
    /// `scope_new_and_link`: a scope inside the current one, after all others.
    /// Its index goes into the blank child of `holder`, where the later passes
    /// find it.
    pub(super) fn link_scope(
        &mut self,
        heap: &mut Heap<'_>,
        kind: ScopeKind,
        node: Value,
        holder: Value,
        blank: usize,
    ) -> Result<(), Stop> {
        if self.emit.pass != Pass::Scope {
            return Ok(());
        }
        let count = self.scope_count;
        let array = get(heap, self.scopes, 0)?;
        // A step that was taken back may have left its scope here. It is used
        // again: a new one would have to find room while this one is held.
        if count < heap.values(array)?.len() {
            let left = get(heap, array, count)?;
            if !left.is_null() && get(heap, left, scope::NODE)? == node {
                self.scope_count += 1;
                return Ok(set_child(heap, holder, blank, block::int(count)?)?);
            }
        }
        let parent = Some(self.scope_index);
        let name = match kind {
            ScopeKind::Function | ScopeKind::Class => node::child(heap, node, 0)?,
            _ => kind.simple_name(),
        };
        let new = scope::new_scope(heap, kind, parent, node, name)?;
        let mut array = get(heap, self.scopes, 0)?;
        let copied = block::grow(heap, &mut array, count, count + 1)?;
        if copied > 0 {
            set(heap, self.scopes, 0, array)?;
            self.cost += (copied / 64) as u32;
        }
        set(heap, array, count, new)?;
        self.scope_count += 1;
        Ok(set_child(heap, holder, blank, block::int(count)?)?)
    }

    pub(super) fn linked_scope(
        &self,
        heap: &Heap<'_>,
        holder: Value,
        blank: usize,
    ) -> Result<usize, Fault> {
        let child = node::child(heap, holder, blank)?;
        match node::node(heap, child)? {
            Node::Int(index) => usize::try_from(index).map_err(|_| Fault::Corrupt),
            _ => Err(Fault::Corrupt),
        }
    }

    /// `close_over_variables_etc`: loads what the scope `index` takes from this
    /// one, and makes the function.
    pub(super) fn close_over(
        &mut self,
        heap: &mut Heap<'_>,
        index: usize,
        positional: usize,
        keyword: usize,
    ) -> Result<(), Stop> {
        let child = self.scope(heap, index)?;
        if keyword > 0 {
            let flags = number(heap, child, scope::FLAGS)? | usize::from(code::DEFKWARGS);
            set_number(heap, child, scope::FLAGS, flags)?;
        }
        set_number(heap, child, scope::DEF_POS, positional)?;

        let defaults = positional > 0 || keyword > 0;
        // There is nothing to pass to a scope without names, such as any in
        // the scope pass of this one, and the module passes nothing on.
        let own = self.scope(heap, self.scope_index)?;
        if scope::id_count(heap, child)? == 0 || scope::kind(heap, own)? == ScopeKind::Module {
            return self.emit.make_function(heap, index, 0, defaults);
        }
        let index = block::int(index)?;
        self.push(heap, Task::CloseOver, index, 0, usize::from(defaults))
    }

    /// The cells of this scope that the scope `index` takes, from the name `at`
    /// on and in the order of the names, then the function. `made` is twice the
    /// number of cells loaded so far, with 1 added for defaults.
    pub(super) fn close_over_names(
        &mut self,
        heap: &mut Heap<'_>,
        index: Value,
        at: usize,
        made: usize,
    ) -> Result<(), Stop> {
        let scope_index = index.as_int().and_then(|n| usize::try_from(n).ok());
        let scope_index = scope_index.ok_or(Fault::Corrupt)?;
        let child = self.scope(heap, scope_index)?;
        let own = self.scope(heap, self.scope_index)?;
        let count = scope::id_count(heap, own)?;
        let end = count.min(at + NAMES_PIECE);
        let mut made = made;
        for at in at..end {
            let (name, id) = scope::id_at(heap, own, at)?;
            if matches!(id.kind, IdKind::Cell | IdKind::Free)
                && scope::find(heap, child, name)?.is_some_and(|c| c.kind == IdKind::Free)
            {
                self.emit.load_fast(heap, id.local)?;
                made += 2;
            }
        }
        self.cost += ((end - at) / 8) as u32;
        if end < count {
            self.push(heap, Task::CloseOver, index, end, made)
        } else {
            self.emit
                .make_function(heap, scope_index, made / 2, made % 2 == 1)
        }
    }

    /// `compile_lambdef`.
    pub(super) fn lambda(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        self.link_scope(heap, ScopeKind::Lambda, value, value, LAMBDA.blank)?;
        self.push(heap, Task::Defaults, value, 0, 0)
    }

    /// `compile_funcdef_helper`: makes the function of a `funcdef` and leaves
    /// it on the stack. The annotations are not compiled.
    pub(super) fn function(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        self.link_scope(heap, ScopeKind::Function, value, value, DEF.blank)?;
        self.push(heap, Task::Defaults, value, 0, 0)
    }

    /// The defaults of the parameters of a `def` or `lambda` from `at` on, then
    /// the function: `compile_funcdef_lambdef`.
    pub(super) fn defaults(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        at: usize,
        seen: usize,
    ) -> Result<(), Stop> {
        let shape = params_of(heap, value)?;
        let params = node::child(heap, value, shape.at)?;
        if at >= list_len(heap, params, shape.list)? {
            let (positional, keyword) = self.count_defaults(heap, shape, params, at)?;
            if positional > 0 && keyword == 0 {
                self.emit.build(heap, opcode::BUILD_TUPLE, positional)?;
                self.emit.load_null(heap)?;
            }
            let index = self.linked_scope(heap, value, shape.blank)?;
            return self.close_over(heap, index, positional, keyword);
        }
        let param = list_item(heap, params, shape.list, at)?;
        let mut seen_now = seen;
        // A parameter without a default, with or without an annotation.
        let mut plain = false;
        match node::node(heap, param)? {
            Node::Name(_) => plain = true,
            Node::Branch(branch) if branch.rule == shape.star => seen_now |= STAR,
            Node::Branch(branch) if branch.rule == shape.name => {
                let name = name_of(heap, node::child(heap, param, 0)?)?;
                let default = node::child(heap, param, shape.default)?;
                if default.is_null() {
                    plain = true;
                } else if seen & STAR == 0 {
                    seen_now |= DEFAULT;
                    self.compile(heap, default)?;
                } else {
                    // The first default after a star makes the tuple of the
                    // positional ones and the map.
                    if seen & DICT == 0 {
                        let (positional, _) = self.count_defaults(heap, shape, params, at)?;
                        if positional > 0 {
                            self.emit.build(heap, opcode::BUILD_TUPLE, positional)?;
                        } else {
                            self.emit.load_null(heap)?;
                        }
                        self.emit.build(heap, opcode::BUILD_MAP, 0)?;
                        seen_now |= DICT;
                    }
                    self.compile(heap, default)?;
                    self.push(heap, Task::LoadStr, name, 0, 0)?;
                    self.then(heap, Task::StoreMap, 0)?;
                }
            }
            _ => {}
        }
        if plain && seen & (STAR | DEFAULT) == DEFAULT {
            return self.fail_at(heap, param, CompileError::NonDefaultAfterDefault);
        }
        self.push(heap, Task::Defaults, value, at + 1, seen_now)
    }

    /// The defaults before and after the star among the first `end`
    /// parameters.
    fn count_defaults(
        &mut self,
        heap: &Heap<'_>,
        shape: &Params,
        params: Value,
        end: usize,
    ) -> Result<(usize, usize), Fault> {
        let (mut positional, mut keyword, mut star) = (0, 0, false);
        for at in 0..end {
            let param = list_item(heap, params, shape.list, at)?;
            match node::rule_of(heap, param)? {
                Some(rule) if rule == shape.star => star = true,
                Some(rule)
                    if rule == shape.name
                        && !node::child(heap, param, shape.default)?.is_null() =>
                {
                    if star {
                        keyword += 1;
                    } else {
                        positional += 1;
                    }
                }
                _ => {}
            }
        }
        self.cost += (end / 16) as u32;
        Ok((positional, keyword))
    }

    /// `compile_scope_func_lambda_param` of the parameters from `at` on, in the
    /// scope pass of the function.
    pub(super) fn param(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        at: usize,
        star: bool,
    ) -> Result<(), Stop> {
        let shape = params_of(heap, value)?;
        let params = node::child(heap, value, shape.at)?;
        if at >= list_len(heap, params, shape.list)? {
            return Ok(());
        }
        let param = list_item(heap, params, shape.list, at)?;
        let scope = self.scope(heap, self.scope_index)?;
        let flags = number(heap, scope, scope::FLAGS)?;
        // `**` is the last one.
        if flags & usize::from(code::VARKEYWORDS) != 0 {
            return self.fail_at(heap, param, CompileError::InvalidSyntax);
        }
        let positional = number(heap, scope, scope::POS)?;
        let counted = if star { scope::KWONLY } else { scope::POS };
        let mut name = None;
        let mut id_flags = IS_PARAM;
        let mut count = None;
        let mut new_flags = 0;
        let mut star_now = star;
        let mut slash = false;
        match node::node(heap, param)? {
            Node::Name(found) => (name, count) = (Some(found), Some(counted)),
            Node::Token(TokenKind::OpSlash) => {
                let pos_only = number(heap, scope, scope::POS_ONLY)?;
                if star || positional == 0 || pos_only != 0 {
                    return self.fail_at(heap, param, CompileError::InvalidSyntax);
                }
                slash = true;
            }
            Node::Branch(branch) if branch.rule == shape.name => {
                name = Some(name_of(heap, node::child(heap, param, 0)?)?);
                count = Some(counted);
            }
            Node::Branch(branch) if branch.rule == shape.star => {
                if star {
                    return self.fail_at(heap, param, CompileError::InvalidSyntax);
                }
                star_now = true;
                id_flags |= IS_STAR_PARAM;
                let child = node::child(heap, param, 0)?;
                if !child.is_null() {
                    // `def` has a `tfpdef` around the name, for the annotation.
                    let child = if node::rule_of(heap, child)? == Some(Rule::Tfpdef) {
                        node::child(heap, child, 0)?
                    } else {
                        child
                    };
                    name = Some(name_of(heap, child)?);
                    new_flags = code::VARARGS;
                }
            }
            Node::Branch(branch) if branch.rule == shape.double_star => {
                name = Some(name_of(heap, node::child(heap, param, 0)?)?);
                id_flags |= IS_DBL_STAR_PARAM;
                new_flags = code::VARKEYWORDS;
            }
            _ => return Err(Fault::Corrupt.into()),
        }
        // An error comes before the task of the next parameter is pushed, so
        // that no other one runs in front of it.
        if let Some(name) = name {
            let Some(id) = scope::find_or_add(heap, scope, name, IdKind::Undecided)? else {
                return Err(Stop::Again);
            };
            if id.kind != IdKind::Undecided {
                return self.fail_at(heap, param, CompileError::ArgumentReused);
            }
        }
        // The counts may change only once: they come after every allocation.
        self.push(heap, Task::Param, value, at + 1, usize::from(star_now))?;
        if let Some(name) = name {
            let id = Id {
                kind: IdKind::Local,
                flags: id_flags,
                local: 0,
            };
            if !scope::put(heap, scope, name, id)? {
                return Err(Stop::Again);
            }
        }
        // Nothing below can fail for lack of memory.
        if slash {
            set_number(heap, scope, scope::POS_ONLY, positional)?;
        }
        set_number(heap, scope, scope::FLAGS, flags | usize::from(new_flags))?;
        if let Some(field) = count {
            let n = number(heap, scope, field)?;
            set_number(heap, scope, field, n + 1)?;
        }
        Ok(())
    }

    /// The body of a `lambda`.
    pub(super) fn lambda_body(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let line = node::branch(heap, value)?.line;
        self.emit.set_source_line(heap, line)?;
        if self.emit.pass == Pass::Scope {
            self.push(heap, Task::Param, value, 0, 0)?;
        }
        self.compile(heap, node::child(heap, value, 1)?)?;
        self.then(heap, Task::LambdaEnd, 0)
    }

    /// The body of a `def`, which returns `None` at its end.
    pub(super) fn function_body(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        if self.emit.pass == Pass::Scope {
            self.push(heap, Task::Param, value, 0, 0)?;
        }
        self.compile(heap, node::child(heap, value, 3)?)?;
        self.then(heap, Task::LoadNone, 0)
    }

    /// A `lambda` that yields returns `None`, not its expression.
    pub(super) fn lambda_end(&mut self, heap: &mut Heap<'_>) -> Result<(), Stop> {
        let scope = self.scope(heap, self.scope_index)?;
        if number(heap, scope, scope::FLAGS)? & usize::from(code::GENERATOR) != 0 {
            self.emit.pop_top(heap)?;
            self.emit.load_none(heap)?;
        }
        Ok(())
    }

    /// `compile_comprehension` of a node with the element and the `comp_for`:
    /// the function is called with the first iterable.
    pub(super) fn comprehension(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        kind: ScopeKind,
    ) -> Result<(), Stop> {
        let comp_for = node::child(heap, value, 1)?;
        self.link_scope(heap, kind, value, comp_for, COMP_BLANK)?;
        let index = self.linked_scope(heap, comp_for, COMP_BLANK)?;
        self.close_over(heap, index, 0, 0)?;
        self.compile(heap, node::child(heap, comp_for, 1)?)?;
        if kind == ScopeKind::GenExpr {
            self.then(heap, Task::GetIter, 0)?;
        }
        self.push(heap, Task::Call, Value::NULL, 1, 0)
    }

    /// The body of the scope of a comprehension or generator expression, whose
    /// one parameter is the first iterator.
    ///
    /// `compile_scope_comp_iter` is [`Task::CompLoop`] for one `for`, whose
    /// labels and end it appends at once, and [`Task::CompIter`] for what
    /// follows it: each `if` appends its test and itself for the rest, a `for`
    /// appends its iterable and another loop one level deeper, and the end of
    /// the chain compiles the element of the tree of the scope.
    pub(super) fn comprehension_body(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        kind: ScopeKind,
    ) -> Result<(), Stop> {
        let scope = self.scope(heap, self.scope_index)?;
        // The parameter has the empty name, which no program can use. Both
        // changes give the same when they are done again, so a step that is
        // repeated after `NoSpace` may do them before what allocates.
        if self.emit.pass == Pass::Scope {
            if scope::find_or_add(heap, scope, names::EMPTY, IdKind::Local)?.is_none() {
                return Err(Stop::Again);
            }
            set_number(heap, scope, scope::POS, 1)?;
        }
        let line = node::branch(heap, value)?.line;
        self.emit.set_source_line(heap, line)?;
        match kind {
            ScopeKind::ListComp => self.emit.build(heap, opcode::BUILD_LIST, 0)?,
            ScopeKind::DictComp => self.emit.build(heap, opcode::BUILD_MAP, 0)?,
            ScopeKind::SetComp => self.emit.build(heap, opcode::BUILD_SET, 0)?,
            _ => {}
        }
        // Four slots for the iterator, the first NULL to say that the second
        // one is the iterator itself.
        if kind == ScopeKind::GenExpr {
            self.emit.load_null(heap)?;
            self.emit.load_id(heap, names::EMPTY)?;
            self.emit.load_null(heap)?;
            self.emit.load_null(heap)?;
        } else {
            self.emit.load_id(heap, names::EMPTY)?;
            self.emit.get_iter(heap, true)?;
        }
        let comp_for = node::child(heap, value, 1)?;
        self.push(heap, Task::CompLoop, comp_for, 0, 0)?;
        if kind == ScopeKind::GenExpr {
            self.then(heap, Task::LoadNone, 0)?;
        }
        Ok(())
    }

    pub(super) fn comprehension_loop(
        &mut self,
        heap: &mut Heap<'_>,
        comp_for: Value,
        depth: usize,
    ) -> Result<(), Stop> {
        let top = self.label();
        let end = self.label();
        self.then(heap, Task::Place, top)?;
        self.then(heap, Task::ForIter, end)?;
        let target = node::child(heap, comp_for, 0)?;
        self.push(heap, Task::Assign, target, Assign::Store as usize, 0)?;
        let rest = node::child(heap, comp_for, 2)?;
        self.push(heap, Task::CompIter, rest, top, depth)?;
        self.then(heap, Task::Jump, top)?;
        self.then(heap, Task::Place, end)?;
        self.then(heap, Task::ForIterEnd, 0)
    }

    pub(super) fn comprehension_iter(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        top: usize,
        depth: usize,
    ) -> Result<(), Stop> {
        match node::rule_of(heap, value)? {
            Some(Rule::CompIf) => {
                let condition = node::child(heap, value, 0)?;
                self.push(heap, Task::Cond, condition, 0, top)?;
                let rest = node::child(heap, value, 1)?;
                self.push(heap, Task::CompIter, rest, top, depth)
            }
            Some(Rule::CompFor) => {
                self.compile(heap, node::child(heap, value, 1)?)?;
                self.then(heap, Task::GetIterStack, 0)?;
                self.push(heap, Task::CompLoop, value, depth + 1, 0)
            }
            _ => {
                let scope = self.scope(heap, self.scope_index)?;
                let tree = get(heap, scope, scope::NODE)?;
                self.compile(heap, node::child(heap, tree, 0)?)?;
                if scope::kind(heap, scope)? == ScopeKind::GenExpr {
                    self.then(heap, Task::Yield, 0)?;
                    self.then(heap, Task::PopTop, 0)
                } else {
                    self.then(heap, Task::StoreComp, depth)
                }
            }
        }
    }

    /// Adds the element to the collection below the iterators of `depth`
    /// further loops.
    pub(super) fn store_element(&mut self, heap: &mut Heap<'_>, depth: usize) -> Result<(), Stop> {
        let scope = self.scope(heap, self.scope_index)?;
        let kind = match scope::kind(heap, scope)? {
            ScopeKind::ListComp => Comprehension::List,
            ScopeKind::DictComp => Comprehension::Dict,
            ScopeKind::SetComp => Comprehension::Set,
            _ => return Err(Fault::Corrupt.into()),
        };
        Ok(self.emit.store_comp(heap, kind, 4 * depth + 5)?)
    }

    /// `compile_yield_expr`.
    pub(super) fn yield_expr(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<(), Stop> {
        let scope = self.scope(heap, self.scope_index)?;
        if !matches!(
            scope::kind(heap, scope)?,
            ScopeKind::Function | ScopeKind::Lambda
        ) {
            return Err(CompileError::YieldOutside.into());
        }
        let argument = node::child(heap, value, 0)?;
        if argument.is_null() {
            self.emit.load_none(heap)?;
            Ok(self.emit.yield_value(heap, false)?)
        } else if node::rule_of(heap, argument)? == Some(Rule::YieldArgFrom) {
            self.compile(heap, node::child(heap, argument, 0)?)?;
            self.then(heap, Task::YieldFrom, 0)
        } else {
            self.compile(heap, argument)?;
            self.then(heap, Task::Yield, 0)
        }
    }

    /// `compile_yield_from`.
    pub(super) fn yield_from(&mut self, heap: &mut Heap<'_>) -> Result<(), Stop> {
        self.emit.get_iter(heap, false)?;
        self.emit.load_none(heap)?;
        Ok(self.emit.yield_value(heap, true)?)
    }

    /// `compile_namedexpr_helper`: the value, then [`Task::Walrus`].
    pub(super) fn named(
        &mut self,
        heap: &mut Heap<'_>,
        target: Value,
        expression: Value,
    ) -> Result<(), Stop> {
        if !matches!(node::node(heap, target)?, Node::Name(_)) {
            return self.fail_at(heap, target, CompileError::CantAssign);
        }
        self.compile(heap, expression)?;
        self.then(heap, Task::DupTop, 0)?;
        self.push(heap, Task::Walrus, target, 0, 0)
    }

    /// The store of a walrus. In a comprehension the name is one of the scope
    /// around it, which the scope pass declares as `global` or `nonlocal`. The
    /// store is a task of its own, after the search for a `nonlocal` name.
    ///
    /// A run that is repeated after `NoSpace` does the same: the changes to
    /// the names before the last one lead to the same branch again.
    pub(super) fn walrus(&mut self, heap: &mut Heap<'_>, target: Value) -> Result<(), Stop> {
        let name = name_of(heap, target)?;
        let own = self.scope(heap, self.scope_index)?;
        let comprehension = matches!(
            scope::kind(heap, own)?,
            ScopeKind::ListComp | ScopeKind::DictComp | ScopeKind::SetComp | ScopeKind::GenExpr
        );
        if self.emit.pass == Pass::Scope && comprehension {
            let index = scope::parent(heap, own)?.ok_or(Fault::Corrupt)?;
            let parent = self.scope(heap, index)?;
            if !scope::modify(heap, parent, name)? {
                return Err(Stop::Again);
            }
            let outer = scope::find(heap, parent, name)?.ok_or(Fault::Corrupt)?;
            let explicit = outer.kind == IdKind::GlobalExplicit;
            let kind = if explicit {
                IdKind::GlobalExplicit
            } else {
                IdKind::Undecided
            };
            let Some(mut id) = scope::find_or_add(heap, own, name, kind)? else {
                return Err(Stop::Again);
            };
            if !explicit {
                // Whether the comprehension is one of the module.
                let global = scope::parent(heap, parent)?.is_none();
                // It was only read so far, and now has to be closed over.
                if !global && id.kind == IdKind::GlobalImplicit {
                    id.kind = IdKind::Undecided;
                    if !scope::put(heap, own, name, id)? {
                        return Err(Stop::Again);
                    }
                }
                self.declare_name(heap, name, target, 0, None, global)?;
            }
        }
        self.push(heap, Task::Assign, target, Assign::Store as usize, 0)
    }
}
