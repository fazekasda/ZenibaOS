//! One process: its memory, its frames and the loop that runs it.
//!
//! [`Vm::run`] is the only way to make progress. It loads the program, runs one
//! instruction after the other and collects garbage, each in small pieces that
//! cost fuel. Between two calls all state is in the `Vm` and its memory.

pub(crate) mod access;
#[cfg(test)]
mod attribute_tests;
#[cfg(test)]
mod base_tests;
#[cfg(test)]
mod builtin_tests;
mod call;
#[cfg(test)]
mod call_tests;
#[cfg(test)]
mod class_tests;
pub(crate) mod compare;
pub(crate) mod construct;
#[cfg(test)]
mod container_tests;
mod data;
#[cfg(test)]
mod data_tests;
#[cfg(test)]
mod dict_tests;
pub(crate) mod display;
mod dynamic;
#[cfg(test)]
mod dynamic_tests;
#[cfg(test)]
mod exception_tests;
mod exit;
pub(crate) mod files;
#[cfg(test)]
mod files_tests;
pub(crate) mod fill;
pub(crate) mod format_stepped;
mod frame;
mod generator;
#[cfg(test)]
mod generator_tests;
#[cfg(test)]
mod handle_tests;
#[cfg(test)]
mod handler_tests;
pub(crate) mod import;
#[cfg(test)]
mod import_tests;
pub(crate) mod introspect;
pub(crate) mod json;
#[cfg(test)]
mod json_tests;
pub(crate) mod library;
#[cfg(test)]
mod library_tests;
#[cfg(test)]
mod long_text_tests;
mod names;
mod native;
pub(crate) mod number_stepped;
#[cfg(test)]
mod number_tests;
#[cfg(test)]
mod number_type_tests;
pub(crate) mod order;
mod outside;
mod report;
pub(crate) mod sequence;
#[cfg(test)]
mod sequence_tests;
#[cfg(test)]
mod set_tests;
pub(crate) mod special;
#[cfg(test)]
mod special_tests;
mod step;
pub(crate) mod stepped;
#[cfg(test)]
mod stepped_tests;
pub(crate) mod system;
#[cfg(test)]
mod system_tests;
#[cfg(test)]
mod testing;
#[cfg(test)]
mod tests;
pub(crate) mod text_stepped;
#[cfg(test)]
mod text_tests;
#[cfg(test)]
mod traceback_tests;
mod unwind;
#[cfg(test)]
mod unwrap_tests;
#[cfg(test)]
mod wait_tests;
pub(crate) mod waiting;
mod with;

pub(crate) use dynamic::{COMPILE_FUNCTION, EVAL_FUNCTION, EXEC_FUNCTION, REPL_PRINT, print_code};
pub use exit::SystemExit;
pub use frame::Frame;
pub(crate) use generator::RAW_WORDS as GENERATOR_RAW_WORDS;
pub(crate) use native::{Native, Step};

use dynamic::{Progress as Built, new_build};

use crate::callback::Callbacks;
use crate::code::{self, Code};
use crate::compile::parser::Input;
use crate::exception::trace;
use crate::handle;
use crate::heap::{ArenaError, Heap, Kind, Progress};
use crate::loader::{Load, load_step, new_loader};
use crate::module::{ModuleList, Modules};
use crate::names::{__MAIN__, __NAME__, Names};
use crate::string::{self, new_bytes};
use crate::{Context, Error, Fault, Host, Value, dict, exception, list, object};
use frame::HANDLER_SLOTS;
use outside::CALL_VALUES;
use report::Report;

/// Fuel that one piece of a collection takes.
const PIECE_FUEL: u32 = 16;
/// The exceptions that are made at the start get this much traceback then, and
/// no more.
const RESERVED_ENTRIES: usize = 8;

/// What a [`Vm::run`] ended with.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Status {
    /// The fuel is used up. Run again.
    Spent,
    /// The program has ended.
    Finished,
    /// The program has raised an exception that nothing caught.
    Failed,
    /// The bytecode or the VM broke a rule. The process ends.
    Corrupt,
    /// The program waits for the result of this operation, which
    /// [`Vm::deliver`] gives. Running again does nothing until then, unless
    /// [`Vm::raise`] or [`Vm::interrupt`] has given it something else to do.
    Waiting(u32),
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum State {
    /// No program yet.
    Idle,
    /// The program is a file or a module that has no frame yet.
    Opening,
    /// The source is being compiled and loaded.
    Compiling,
    Loading,
    /// The program is loaded and has no frame yet.
    Entering,
    Running,
    Finished,
    Failed,
    Corrupt,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Collection {
    Off,
    /// The heap is marking or sweeping.
    Heap,
    /// Between the two, the table of names drops dead names.
    Names,
}

/// One Python process in memory that the caller lends.
pub struct Vm<'m> {
    heap: Heap<'m>,
    names: Names,
    stack: &'m mut [Value],
    frames: &'m mut [Frame],
    /// Frames in use.
    depth: usize,
    host: &'m mut dyn Host,
    fuel: u32,
    modules: Modules,
    state: State,
    collection: Collection,
    /// The step that runs next has already caused a collection.
    collected: bool,
    /// The program is a file or a module of which no code has run yet.
    reading: bool,
    /// `run` returns when `is_loading` ends, as [`Vm::run_load`] asks.
    until_loaded: bool,
    /// The loader and the loaded module, until the module has its frame.
    loader: Value,
    module: Value,
    /// The globals of the main module, which live as long as the process.
    globals: Value,
    /// The module that `import __main__` gives, made when first asked for.
    main_module: Value,
    /// What `__repl_print__` printed last, which the name `_` gives where no
    /// namespace of the program has it, as a built-in name. Else `NULL`.
    underscore: Value,
    /// An error that a step has raised and that has no exception yet.
    error: Option<Error>,
    /// The exception that is on its way, or that ended the program.
    raised: Value,
    /// The `MemoryError` that is made at the start, so that raising it needs no
    /// memory.
    memory_error: Value,
    /// The `KeyboardInterrupt` that [`Vm::raise`] raises, made at the start as
    /// MicroPython's `mp_kbd_exception` is.
    keyboard_interrupt: Value,
    /// The exception that is to be raised from outside, else `NULL`: the
    /// class that [`Vm::raise`] has asked for, or the exception that left an
    /// interrupting call.
    interrupted: Value,
    /// Counts the frames that walks ask for.
    walked: u32,
    /// The nested values that the report in hand has asked frames for.
    reported: u32,
    /// The function and arguments of a call that [`Vm::interrupt`] has asked
    /// for and that has no frame yet. The function is `NULL` without one.
    call: [Value; CALL_VALUES],
    call_arguments: usize,
    /// An interrupting call has a frame.
    calling: bool,
    /// The number of the pending call's function, if it was called by it.
    call_number: Option<u32>,
    /// The pending call ends the program, see [`Vm::end_with`].
    last: bool,
    /// The functions that the host keeps to call later.
    callbacks: Callbacks,
    report: Option<Report>,
}

impl<'m> Vm<'m> {
    /// An empty process. What the slices held before does not matter.
    pub fn new(
        arena: &'m mut [u32],
        stack: &'m mut [Value],
        frames: &'m mut [Frame],
        host: &'m mut dyn Host,
    ) -> Result<Self, ArenaError> {
        stack.fill(Value::NULL);
        frames.fill(Frame::EMPTY);
        Ok(Self {
            heap: Heap::new(arena)?,
            names: Names::new(),
            stack,
            frames,
            depth: 0,
            host,
            fuel: 0,
            modules: Modules::default(),
            state: State::Idle,
            collection: Collection::Off,
            collected: false,
            reading: false,
            until_loaded: false,
            loader: Value::NULL,
            module: Value::NULL,
            globals: Value::NULL,
            main_module: Value::NULL,
            underscore: Value::NULL,
            error: None,
            raised: Value::NULL,
            memory_error: Value::NULL,
            keyboard_interrupt: Value::NULL,
            interrupted: Value::NULL,
            walked: 0,
            reported: 0,
            call: [Value::NULL; CALL_VALUES],
            call_arguments: 0,
            calling: false,
            call_number: None,
            last: false,
            callbacks: Callbacks::default(),
            report: None,
        })
    }

    /// Adds the modules that `import` finds, to be called before
    /// [`Vm::start`].
    #[must_use]
    pub fn with_modules(mut self, modules: &ModuleList) -> Self {
        self.modules.give(modules);
        self
    }

    /// The state after a broken invariant, which no program brings about, so
    /// that the tests of an owner can see what it does then.
    #[doc(hidden)]
    pub fn corrupt_for_tests(&mut self) {
        self.state = State::Corrupt;
    }

    /// What a built-in gets to work with, so that the tests of a module can
    /// call its functions without a program. Its values are not kept alive by
    /// a collection.
    #[doc(hidden)]
    pub fn context_for_tests(&mut self) -> Context<'_, 'm> {
        self.context()
    }

    /// Takes a program in the `.mpy` format, which [`Vm::run`] then loads and
    /// runs. It is copied into the arena. A `Vm` runs one program.
    pub fn start(&mut self, image: &[u8]) -> Result<(), Fault> {
        self.prepare()?;
        let image = new_bytes(&mut self.heap, image)?;
        self.loader = new_loader(&mut self.heap, image)?;
        self.state = State::Loading;
        Ok(())
    }

    /// Takes a program as source, which [`Vm::run`] then compiles, loads and
    /// runs. `file` is its name in tracebacks. With [`Input::Single`] it is a
    /// statement of an interactive session, whose expressions are printed.
    pub fn start_source(&mut self, source: &[u8], file: &str, input: Input) -> Result<(), Fault> {
        self.prepare()?;
        self.compile_source(source, file, input)
    }

    /// Takes the next source of a program that has ended, as a REPL does: it
    /// runs with the globals that the earlier ones have left. Before a module
    /// has run, there are none and this is [`Vm::start_source`]. A heap
    /// without room for the source is collected here, in one go: nothing runs
    /// that would do it. What the last program raised and its report stay until
    /// the source is accepted, or until there is no room for it and
    /// [`Vm::print_exception`] has said that all is written: then they go
    /// before the collection. While the report is not finished they stay, and
    /// `NoSpace` says to finish it first. So a host that prints every report
    /// always gets on.
    pub fn next_source(&mut self, source: &[u8], file: &str, input: Input) -> Result<(), Fault> {
        if !matches!(self.state, State::Finished | State::Failed) {
            return Err(Fault::Corrupt);
        }
        match self.compile_source(source, file, input) {
            Err(Fault::NoSpace) => {
                if self.report.is_some_and(|report| report.written) {
                    self.raised = Value::NULL;
                    self.error = None;
                    self.report = None;
                }
                self.collect_all()?;
                self.compile_source(source, file, input)
            }
            done => done,
        }
    }

    /// A whole collection at once.
    fn collect_all(&mut self) -> Result<(), Fault> {
        let fuel = self.fuel;
        if self.collection == Collection::Off {
            self.start_collection()?;
        }
        while self.collection != Collection::Off {
            self.fuel = PIECE_FUEL;
            self.collect()?;
        }
        self.fuel = fuel;
        Ok(())
    }

    fn compile_source(&mut self, source: &[u8], file: &str, input: Input) -> Result<(), Fault> {
        let source = new_bytes(&mut self.heap, source)?;
        let file = string::new_str(&mut self.heap, file.as_bytes())?.ok_or(Fault::Corrupt)?;
        self.loader = new_build(&mut self.heap, source, file, input)?;
        self.raised = Value::NULL;
        self.error = None;
        self.report = None;
        self.reading = false;
        self.state = State::Compiling;
        Ok(())
    }

    /// Makes what a program needs before its first step.
    fn prepare(&mut self) -> Result<(), Fault> {
        if self.state != State::Idle {
            return Err(Fault::Corrupt);
        }
        self.modules
            .set_state(crate::system::new_state(&mut self.heap)?);
        self.memory_error = exception::new_error(&mut self.heap, Error::MemoryError)?;
        trace::reserve(&mut self.heap, self.memory_error, RESERVED_ENTRIES)?;
        let interrupt = Error::Raised(object::KEYBOARD_INTERRUPT);
        self.keyboard_interrupt = exception::new_error(&mut self.heap, interrupt)?;
        trace::reserve(&mut self.heap, self.keyboard_interrupt, RESERVED_ENTRIES)?;
        Ok(())
    }

    /// Whether the program is still compiled or loaded, so that none of it has
    /// run.
    pub fn is_loading(&self) -> bool {
        match self.state {
            State::Opening | State::Compiling | State::Loading | State::Entering => true,
            // A file is read and built in the first frame.
            State::Running => self.reading,
            State::Idle | State::Finished | State::Failed | State::Corrupt => false,
        }
    }

    /// As [`Vm::run`], and returns `Spent` as soon as [`Vm::is_loading`] is
    /// false, before the first code of the program. An owner that tells a
    /// failure of the load from one of the program calls it with all the fuel
    /// it has: fuel for one step loses what the step charges beyond that.
    pub fn run_load(&mut self, fuel: u32) -> Status {
        self.until_loaded = true;
        let status = self.run(fuel);
        self.until_loaded = false;
        status
    }

    /// The owner's host.
    pub fn host(&mut self) -> &mut dyn Host {
        &mut *self.host
    }

    /// The error of the exception that ended the program. `None` while it runs,
    /// and for an exception that the program made itself.
    pub fn error(&self) -> Option<Error> {
        exception::error_of(&self.heap, self.exception()?)
            .ok()
            .flatten()
    }

    /// The exception that ended the program.
    pub fn exception(&self) -> Option<Value> {
        Some(self.raised).filter(|raised| self.state == State::Failed && !raised.is_null())
    }

    /// What the last [`Self::run`] has not used. All of it: nothing has run.
    pub fn fuel_left(&self) -> u32 {
        self.fuel
    }

    /// Goes on until the fuel is used up or the program ends.
    pub fn run(&mut self, fuel: u32) -> Status {
        self.fuel = fuel;
        loop {
            match self.state {
                State::Idle | State::Finished => return Status::Finished,
                State::Failed => return Status::Failed,
                State::Corrupt => return Status::Corrupt,
                State::Opening
                | State::Compiling
                | State::Loading
                | State::Entering
                | State::Running => {}
            }
            if self.until_loaded && !self.is_loading() {
                return Status::Spent;
            }
            if let Some(operation) = self.blocked() {
                return Status::Waiting(operation);
            }
            if self.fuel == 0 {
                return Status::Spent;
            }
            let result = match self.collection {
                Collection::Off => self.advance().map(|()| self.collected = false),
                _ => self.collect(),
            };
            if let Err(fault) = result {
                self.fail(fault);
            }
            // What the step's dictionaries read, which names with one hash
            // make many.
            let read = self.heap.take_read(crate::host::WORDS_PER_FUEL);
            self.context().charge(read);
            #[cfg(test)]
            crate::host::largest::end_step();
        }
    }

    /// Whether an exception from outside can be raised between two steps
    /// here.
    fn may_take(&self) -> Result<bool, Fault> {
        let frame = self.frame()?;
        // A job has a frame only if its operator did not finish at once. It
        // has changed nothing that the program sees, so dropping it leaves the
        // operator as one that never ran. A format has a frame also when it is
        // short, which takes nothing until it has used up a step. Its fields
        // may have called `str` or `repr` by then, and with RS13 a `__str__`
        // of the program, whose effects stay.
        let format = [
            object::MODULO,
            object::STR_FORMAT,
            object::BYTES_FORMAT,
            object::BYTEARRAY_FORMAT,
        ];
        let job = [object::LONG_JOB, object::TEXT_JOB].contains(&frame.function)
            || format.contains(&frame.function) && self.format_is_long()?;
        Ok(frame.waiting || job || self.at_branch()?)
    }

    /// One step of the program.
    fn advance(&mut self) -> Result<(), Fault> {
        let ending = self.last && self.call_pending();
        if self.error.is_some() || !self.raised.is_null() {
            if ending {
                // An exception on its way is no failure yet: it could still be
                // caught. It goes with the frames.
                self.raised = Value::NULL;
                self.error = None;
                return self.push_call();
            }
            return self.propagate();
        }
        if self.state == State::Running {
            // A wait ends at once, and so does a job, which may else take
            // practically without end. Other code takes it where it may.
            // It stays for the last call, which starts first. Without a frame
            // there is nothing to raise in.
            if !self.interrupted.is_null() && !ending && self.depth > 0 && self.may_take()? {
                // From here on `deliver` finds no wait to end.
                self.frame_mut()?.waiting = false;
                self.take_interrupt()?;
                return self.propagate();
            }
            // Not between a step and its repeat after a collection. With no
            // frame there is no step to repeat.
            // The last call repeats no step, so it need not wait for one.
            if (!self.collected || ending) && self.call_can_start() {
                return self.push_call();
            }
        }
        match self.state {
            State::Opening => self.open_program(),
            State::Compiling => self.compile_piece(),
            State::Loading => self.load_piece(),
            State::Entering => self.enter(),
            State::Running => {
                self.fuel = self.fuel.saturating_sub(1);
                self.step()
            }
            _ => Err(Fault::Corrupt),
        }
    }

    /// Gives a raised error its exception and passes that on by one frame.
    fn propagate(&mut self) -> Result<(), Fault> {
        self.fuel = self.fuel.saturating_sub(1);
        if let Some(error) = self.error {
            self.raised = exception::new_error(&mut self.heap, error)?;
            self.error = None;
        }
        self.unwind()
    }

    /// Acts on a step that did not finish. The step has changed nothing that
    /// Python can see, so after [`Fault::NoSpace`] it runs again.
    fn fail(&mut self, fault: Fault) {
        match fault {
            Fault::NoSpace if !self.collected && self.collects() => {
                self.collected = true;
                if self.start_collection().is_err() {
                    self.state = State::Corrupt;
                }
            }
            Fault::NoSpace => {
                // It needs no memory: the exception was made at the start.
                self.error = None;
                self.raised = self.memory_error;
                if trace::clear(&mut self.heap, self.memory_error).is_err() {
                    self.state = State::Corrupt;
                }
            }
            // A `Raise` that names nothing would come back for ever.
            Fault::Raise if self.error.is_none() && self.raised.is_null() => {
                self.state = State::Corrupt;
            }
            // The next step passes the exception on. It is another step than
            // one that was repeated, so it may collect again.
            Fault::Raise => self.collected = false,
            Fault::Corrupt | Fault::Grow(_) => self.state = State::Corrupt,
        }
    }

    /// Whether a heap that is full collects, which `gc.disable` turns off.
    fn collects(&self) -> bool {
        let state = self.modules.state();
        crate::system::get(&self.heap, state, crate::system::GC_ENABLED) != Ok(Value::FALSE)
    }

    /// A whole collection between two runs of a program under way, in one go.
    /// It lets an owner test that a program keeps what it needs whenever it is
    /// collected.
    pub fn collect_garbage(&mut self) -> Result<(), Fault> {
        match self.state {
            State::Running => self.collect_all(),
            _ => Ok(()),
        }
    }

    /// Fills `sys.argv` and `sys.path`, after [`Vm::start`] or one of its
    /// kind and before the first run.
    pub fn set_arguments(&mut self, argv: &[&str], path: &[&str]) -> Result<(), Fault> {
        if !matches!(
            self.state,
            State::Opening | State::Compiling | State::Loading
        ) {
            return Err(Fault::Corrupt);
        }
        for (at, given) in [(crate::system::ARGV, argv), (crate::system::PATH, path)] {
            let list = crate::system::get(&self.heap, self.modules.state(), at)?;
            for text in given {
                let text = string::new_str(&mut self.heap, text.as_bytes())?;
                list::append(&mut self.heap, list, text.ok_or(Fault::Corrupt)?)?;
            }
        }
        Ok(())
    }

    /// A piece of the compilation of the program.
    fn compile_piece(&mut self) -> Result<(), Fault> {
        let build = self.loader;
        match dynamic::build_step(&mut self.context(), build)? {
            Built::More => {}
            Built::Code(module) => {
                self.module = module;
                self.loader = Value::NULL;
                self.state = State::Entering;
            }
            Built::Raise(exception) => {
                self.loader = Value::NULL;
                self.raised = exception;
                return Err(Fault::Raise);
            }
        }
        Ok(())
    }

    /// One piece of the loader, so that each repeat after a collection starts
    /// where the last one failed.
    fn load_piece(&mut self) -> Result<(), Fault> {
        self.fuel = self.fuel.saturating_sub(1);
        match load_step(&mut self.heap, &mut self.names, self.loader, 1)? {
            Load::More => {}
            Load::Done(module) => {
                self.module = module;
                self.loader = Value::NULL;
                self.state = State::Entering;
            }
            Load::Failed(error) => return Err(self.context().raise(Error::Load(error))),
        }
        Ok(())
    }

    /// Gives the loaded module its name and its frame.
    fn enter(&mut self) -> Result<(), Fault> {
        self.fuel = self.fuel.saturating_sub(1);
        let code = code::read(&self.heap, self.module)?;
        let mut globals = code::context(&self.heap, code.context)?.globals;
        if self.globals.is_null() {
            if !dict::set_step(&mut self.heap, globals, __NAME__, __MAIN__)? {
                return Ok(());
            }
        } else {
            globals = self.globals;
            code::set_globals(&mut self.heap, code.context, globals)?;
        }
        let size = usize::from(code.prelude.n_state)
            + usize::from(code.prelude.n_exc_stack) * HANDLER_SLOTS;
        let Some(region) = self.stack.get_mut(..size) else {
            return Err(self.context().raise(Error::Recursion));
        };
        region.fill(Value::NULL);
        if self.frames.is_empty() {
            return Err(self.context().raise(Error::Recursion));
        }
        self.make_cells(&code, 0)?;
        self.push_frame(Frame {
            code: self.module,
            size: size as u32,
            n_state: code.prelude.n_state,
            ..Frame::EMPTY
        })?;
        self.module = Value::NULL;
        self.globals = globals;
        self.state = State::Running;
        Ok(())
    }

    /// Puts the locals that the function closes over into cells, in the region
    /// that starts at `base`.
    fn make_cells(&mut self, code: &Code, base: usize) -> Result<(), Fault> {
        let count = code.cells(&self.heap)?.len();
        for n in 0..count {
            let &local = code.cells(&self.heap)?.get(n).ok_or(Fault::Corrupt)?;
            let at = usize::from(code.prelude.n_state)
                .checked_sub(usize::from(local) + 1)
                .ok_or(Fault::Corrupt)?;
            let cell = self.heap.alloc(Kind::Cell, 1)?;
            let slot = self.stack.get_mut(base + at).ok_or(Fault::Corrupt)?;
            if !self.heap.values_mut(cell)?.set(0, *slot) {
                return Err(Fault::Corrupt);
            }
            *slot = cell;
        }
        Ok(())
    }

    fn context(&mut self) -> Context<'_, 'm> {
        Context {
            heap: &mut self.heap,
            names: &mut self.names,
            host: &mut *self.host,
            fuel: &mut self.fuel,
            modules: self.modules,
            error: &mut self.error,
            callbacks: &mut self.callbacks,
        }
    }

    /// Gives every value that the process still uses to a new collection.
    fn start_collection(&mut self) -> Result<(), Fault> {
        // A call whose function was released must not keep it.
        if !self.call[0].is_null() && !self.call_pending() {
            self.drop_call();
        }
        self.heap.gc_start()?;
        self.collection = Collection::Heap;
        self.names.mark_roots(&mut self.heap)?;
        let top = match self.depth {
            0 => 0,
            _ => self.frame()?.end(),
        };
        for &value in self.stack.get(..top).ok_or(Fault::Corrupt)? {
            self.heap.mark_root(value)?;
        }
        for frame in self.frames.get(..self.depth).ok_or(Fault::Corrupt)? {
            let block = [frame.code, frame.function, frame.locals, frame.generator];
            for value in block {
                self.heap.mark_root(value)?;
            }
        }
        let [first, second] = self.error.map_or([Value::NULL; 2], Error::values);
        let exceptions = [first, second, self.raised, self.memory_error];
        for value in [
            self.loader,
            self.module,
            self.globals,
            self.main_module,
            self.keyboard_interrupt,
            self.underscore,
        ] {
            self.heap.mark_root(value)?;
        }
        for value in exceptions {
            self.heap.mark_root(value)?;
        }
        self.heap.mark_root(self.modules.state())?;
        self.heap.mark_root(self.interrupted)?;
        for value in self.callbacks.roots().chain(self.call) {
            self.heap.mark_root(value)?;
        }
        Ok(())
    }

    /// One piece of the collection.
    fn collect(&mut self) -> Result<(), Fault> {
        let fuel = self.fuel.min(PIECE_FUEL);
        self.fuel -= fuel;
        match self.collection {
            Collection::Heap => match self.heap.gc_step(fuel, |payload| {
                if let Some((kind, number)) = handle::dead(payload) {
                    self.host.close_handle(kind, number);
                }
            })? {
                Progress::More => {}
                Progress::Marked => self.collection = Collection::Names,
                Progress::Done => self.collection = Collection::Off,
            },
            Collection::Names => {
                if self.names.sweep_step(&mut self.heap, fuel)? {
                    self.collection = Collection::Heap;
                }
            }
            Collection::Off => return Err(Fault::Corrupt),
        }
        Ok(())
    }
}
