//! One process: its VM, run in slices, and what the supervisor has to hear of
//! it (`DESIGN.md` of this crate).
//!
//! The owner keeps the arena, the stack, the frames and the [`ProcessHost`] of
//! each process, and makes all of them new for a new one. It calls
//! [`Runner::slice`] while the process may run, and drops the runner to end it
//! at once, whatever the program does. [`zeniba_core::Ipc`] then takes back what
//! the process held, through the supervisor.

use core::any::Any;

use zeniba_core::supervisor::{Cause, Slice};
use zeniba_core::{Ipc, ProcessId, Time, TimerId};
use zeniba_py::compile::parser::Input;
use zeniba_py::module::ModuleList;
use zeniba_py::{Clock, Error, Fault, Frame, Host, Status, Value, Vm, object};

/// Calls that wait for the process to take them.
pub const CALL_QUEUE: usize = 8;
/// Bytes of the end of the last traceback that are kept.
pub const ERROR_TEXT: usize = 512;
/// Sleeps of one process at once: the program's and that of one call.
const SLEEPS: usize = 2;

/// The system around all processes.
pub trait Platform: Any {
    /// Output of the program.
    fn write(&mut self, bytes: &[u8]);
    /// As [`Clock::ticks_us`].
    fn ticks_us(&mut self) -> u64;
    /// As [`Clock::unix_ns`].
    fn unix_ns(&mut self) -> u64;
    /// As [`Host::seed`].
    fn seed(&mut self) -> u32 {
        0
    }
}

/// What the VM of one process reaches, and what its modules leave for the
/// runner. A new process gets a new one, because the numbers of kept functions
/// start again in each VM.
pub struct ProcessHost<P> {
    pub platform: P,
    /// The number of the function that runs when the process ends.
    pub on_exit: Option<u32>,
    /// The process has called `present` or taken an event.
    pub alive: bool,
    operations: u32,
    /// Sleeps that have no timer yet, as number and microseconds.
    sleeps: [Option<(u32, u64)>; SLEEPS],
    /// The end of the last traceback.
    error: [u8; ERROR_TEXT],
    error_len: usize,
    reporting: bool,
}

impl<P: Platform> ProcessHost<P> {
    pub const fn new(platform: P) -> Self {
        Self {
            platform,
            on_exit: None,
            alive: false,
            operations: 0,
            sleeps: [None; SLEEPS],
            error: [0; ERROR_TEXT],
            error_len: 0,
            reporting: false,
        }
    }

    /// The number of a new operation that a function waits for.
    pub fn new_operation(&mut self) -> u32 {
        self.operations = self.operations.wrapping_add(1);
        self.operations
    }

    fn keep_error(&mut self, bytes: &[u8]) {
        let bytes = bytes
            .get(bytes.len().saturating_sub(ERROR_TEXT)..)
            .unwrap_or_default();
        let drop = (self.error_len + bytes.len()).saturating_sub(ERROR_TEXT);
        self.error.copy_within(drop.min(self.error_len).., 0);
        self.error_len = self.error_len.saturating_sub(drop);
        let room = self.error.get_mut(self.error_len..);
        if let Some(to) = room.and_then(|room| room.get_mut(..bytes.len())) {
            to.copy_from_slice(bytes);
            self.error_len += bytes.len();
        }
    }
}

impl<P: Platform> Host for ProcessHost<P> {
    fn write(&mut self, bytes: &[u8]) {
        if self.reporting {
            self.keep_error(bytes);
        }
        self.platform.write(bytes);
    }

    fn clock(&mut self) -> Option<&mut dyn Clock> {
        Some(self)
    }

    fn seed(&mut self) -> u32 {
        self.platform.seed()
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }

    fn as_any_ref(&self) -> &dyn Any {
        self
    }
}

impl<P: Platform> Clock for ProcessHost<P> {
    fn ticks_us(&mut self) -> u64 {
        self.platform.ticks_us()
    }

    fn unix_ns(&mut self) -> u64 {
        self.platform.unix_ns()
    }

    fn sleep(&mut self, us: u64) -> u32 {
        let number = self.new_operation();
        // The runner takes them after each run, so one is always free.
        if let Some(free) = self.sleeps.iter_mut().find(|sleep| sleep.is_none()) {
            *free = Some((number, us));
        }
        number
    }
}

/// What a process runs.
#[derive(Clone, Copy)]
pub enum Program<'a> {
    /// Source text, with the name of its file for tracebacks.
    Source(&'a [u8], &'a str),
    /// A `.mpy` file.
    Image(&'a [u8]),
}

/// What a slice showed. The owner tells the supervisor.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Turn {
    /// The program is loaded: `Supervisor::loaded`.
    Loaded,
    /// It ran and can go on: `Supervisor::slice`.
    Ran(Slice),
    /// Nothing to do until a timer, a result or a call. A sign of life.
    Waits,
    /// The program ended or failed: `Supervisor::finished`. Said once.
    Finished(Result<(), Cause>),
    /// `on_exit` is done: `Supervisor::exited`.
    Exited,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Stage {
    Loading,
    Running,
    /// It has failed and its traceback is being written.
    Reporting(Cause),
    /// The program has ended. Only `on_exit` can still run.
    Ended,
    /// `on_exit` runs.
    Exiting,
    Over,
}

#[derive(Clone, Copy)]
struct Call {
    function: u32,
    argument: Value,
}

pub struct Runner<'m, P> {
    vm: Vm<'m>,
    id: ProcessId,
    stage: Stage,
    timers: [Option<(u32, TimerId)>; SLEEPS],
    /// Oldest first, all `None` at the end.
    calls: [Option<Call>; CALL_QUEUE],
    /// The last slice began with a call under way.
    calling: bool,
    platform: core::marker::PhantomData<P>,
}

impl<'m, P: Platform> Runner<'m, P> {
    /// A process that loads `program`. The memory may hold anything.
    pub fn new(
        id: ProcessId,
        arena: &'m mut [u32],
        stack: &'m mut [Value],
        frames: &'m mut [Frame],
        host: &'m mut ProcessHost<P>,
        modules: &ModuleList,
        program: Program<'_>,
    ) -> Result<Self, Cause> {
        let vm = Vm::new(arena, stack, frames, host).map_err(|_| Cause::NoArena)?;
        let mut vm = vm.with_modules(modules);
        let started = match program {
            Program::Source(source, file) => vm.start_source(source, file, Input::File),
            Program::Image(image) => vm.start(image),
        };
        started.map_err(|fault| match fault {
            Fault::NoSpace => Cause::ArenaFull,
            _ => Cause::Broken,
        })?;
        Ok(Self {
            vm,
            id,
            stage: Stage::Loading,
            timers: [None; SLEEPS],
            calls: [None; CALL_QUEUE],
            calling: false,
            platform: core::marker::PhantomData,
        })
    }

    pub fn id(&self) -> ProcessId {
        self.id
    }

    pub fn host(&mut self) -> Option<&mut ProcessHost<P>> {
        self.vm.host().as_any().downcast_mut()
    }

    /// The end of the traceback of the failure, for the error page and the
    /// development channel. Empty without one.
    pub fn error_text(&mut self) -> &[u8] {
        let host = self.host();
        host.and_then(|host| host.error.get(..host.error_len))
            .unwrap_or_default()
    }

    /// Queues a call of the kept function with this number, which the process
    /// takes between two of its steps. `false` when the queue is full. A
    /// function that has been released by then is not called. `argument` is a
    /// small integer, `None` or a `bool`.
    pub fn call(&mut self, function: u32, argument: Value) -> bool {
        let Some(free) = self.calls.iter_mut().find(|call| call.is_none()) else {
            return false;
        };
        *free = Some(Call { function, argument });
        true
    }

    /// Forgets a kept function, of a handle that has gone.
    pub fn release(&mut self, function: u32) {
        let _ = self.vm.release_callback(function);
    }

    /// Gives the result of an operation to the process. `false` when nothing
    /// waits for it any more, so the caller releases what it refers to.
    pub fn deliver(&mut self, operation: u32, value: Value) -> bool {
        self.vm.deliver(operation, value)
    }

    /// Runs the process for `fuel`, and until then moves timers and calls
    /// between it and `ipc`.
    pub fn slice(&mut self, ipc: &mut Ipc<'_>, now: Time, fuel: u32) -> Turn {
        match self.stage {
            Stage::Loading => return self.load(fuel),
            Stage::Reporting(cause) => return self.report(cause, fuel),
            Stage::Ended | Stage::Over => return Turn::Waits,
            Stage::Running | Stage::Exiting => {}
        }
        self.wake(ipc);
        if self.stage == Stage::Running {
            self.next_call();
        }
        let status = self.vm.run(fuel);
        self.sleep(ipc, now);
        let exiting = self.stage == Stage::Exiting;
        match status {
            Status::Spent => {
                let alive = self
                    .host()
                    .is_some_and(|host| core::mem::take(&mut host.alive));
                Turn::Ran(if alive { Slice::Alive } else { Slice::Busy })
            }
            Status::Waiting(_) => {
                // No room for a call: without this neither might move.
                if self.vm.call_stuck() {
                    // Only fails for a value that is no exception type.
                    let _ = self.vm.raise(object::RUNTIME_ERROR);
                    return Turn::Ran(Slice::Alive);
                }
                // A queued call that has had to stand back comes next.
                let next = !self.vm.in_call() && self.calls.first().is_some_and(Option::is_some);
                if next {
                    Turn::Ran(Slice::Alive)
                } else {
                    Turn::Waits
                }
            }
            _ if exiting => {
                self.stage = Stage::Over;
                Turn::Exited
            }
            Status::Finished => self.end(),
            Status::Failed => match self.vm.system_exit() {
                Ok(Some(_)) => self.end(),
                _ => {
                    let cause = self.failure(Cause::Exception);
                    self.fail(cause)
                }
            },
            Status::Corrupt => {
                self.stage = Stage::Over;
                Turn::Finished(Err(Cause::Exception))
            }
        }
    }

    /// Runs `on_exit`, out of whatever the program does. `false` when there is
    /// none, or none may run, so the owner says `exited` at once. Else it
    /// slices until [`Turn::Exited`].
    pub fn exit(&mut self, ipc: &mut Ipc<'_>) -> bool {
        if !matches!(self.stage, Stage::Running | Stage::Ended) {
            return false;
        }
        let function = self.host().and_then(|host| host.on_exit);
        let function = function.and_then(|number| self.vm.callback(number));
        if !function.is_some_and(|function| self.vm.end_with(function)) {
            return false;
        }
        // Nothing below goes on, so nothing of it may wake the process.
        self.calls = [None; CALL_QUEUE];
        for (_, timer) in self.timers.iter_mut().filter_map(Option::take) {
            let _ = ipc.timers.cancel(timer);
        }
        self.stage = Stage::Exiting;
        true
    }

    /// One step at a time until the program is loaded, so that a failure of
    /// the load is told from one of the program.
    fn load(&mut self, mut fuel: u32) -> Turn {
        while fuel > 0 {
            fuel -= 1;
            let status = self.vm.run(1);
            if self.vm.is_loading() {
                continue;
            }
            return match status {
                Status::Failed | Status::Corrupt => {
                    let cause = self.failure(Cause::Broken);
                    self.fail(cause)
                }
                _ => {
                    self.stage = Stage::Running;
                    Turn::Loaded
                }
            };
        }
        Turn::Ran(Slice::Busy)
    }

    fn failure(&self, otherwise: Cause) -> Cause {
        match self.vm.error() {
            Some(Error::MemoryError) => Cause::ArenaFull,
            _ => otherwise,
        }
    }

    fn fail(&mut self, cause: Cause) -> Turn {
        if let Some(host) = self.host() {
            host.error_len = 0;
            host.reporting = true;
        }
        self.stage = Stage::Reporting(cause);
        Turn::Ran(Slice::Alive)
    }

    /// The failure is told when its text is there.
    fn report(&mut self, cause: Cause, fuel: u32) -> Turn {
        if let Ok(false) = self.vm.print_exception(fuel) {
            return Turn::Ran(Slice::Alive);
        }
        if let Some(host) = self.host() {
            host.reporting = false;
        }
        self.stage = Stage::Over;
        Turn::Finished(Err(cause))
    }

    fn end(&mut self) -> Turn {
        self.stage = Stage::Ended;
        Turn::Finished(Ok(()))
    }

    /// Delivers the sleeps whose timers have fired.
    fn wake(&mut self, ipc: &mut Ipc<'_>) {
        // Each turn takes one mark, and a process has a fixed number of timers.
        while let Ok(Some(fired)) = ipc.timers.take_fired(self.id) {
            let found = self
                .timers
                .iter_mut()
                .find(|entry| entry.is_some_and(|(_, timer)| timer == fired));
            if let Some((number, _)) = found.and_then(Option::take) {
                self.vm.deliver(number, Value::NONE);
            }
        }
    }

    /// Gives new sleeps their timers, and drops those whose wait has ended.
    fn sleep(&mut self, ipc: &mut Ipc<'_>, now: Time) {
        for entry in &mut self.timers {
            if let Some((number, timer)) = *entry
                && !self.vm.waits_for(number)
            {
                let _ = ipc.timers.cancel(timer);
                *entry = None;
            }
        }
        let sleeps = self.host().map(|host| core::mem::take(&mut host.sleeps));
        for (number, us) in sleeps.into_iter().flatten().flatten() {
            if !self.vm.waits_for(number) {
                continue;
            }
            let free = self.timers.iter_mut().find(|entry| entry.is_none());
            let timer = ipc.timers.once(self.id, now, us.div_ceil(1000));
            match (free, timer) {
                (Some(free), Ok(timer)) => *free = Some((number, timer)),
                // Nothing would ever end the wait.
                _ => {
                    let _ = self.vm.raise(object::RUNTIME_ERROR);
                }
            }
        }
    }

    /// Asks the VM for the oldest queued call, one at a time. A slice goes to
    /// the program between two, or calls that keep coming would be all that
    /// runs.
    fn next_call(&mut self) {
        let calling = self.vm.in_call() || self.vm.call_pending();
        if core::mem::replace(&mut self.calling, calling) || calling {
            return;
        }
        loop {
            let Some(call) = self.calls.first_mut().and_then(Option::take) else {
                return;
            };
            self.calls.rotate_left(1);
            if let Some(function) = self.vm.callback(call.function)
                && self.vm.interrupt(function, &[call.argument])
            {
                self.calling = true;
                return;
            }
        }
    }
}

#[cfg(test)]
mod tests;
