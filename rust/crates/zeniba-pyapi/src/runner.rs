//! One process: its VM, run in slices, and what the supervisor has to hear of
//! it (`DESIGN.md` of this crate).
//!
//! The owner keeps the arena, the stack, the frames and the [`ProcessHost`] of
//! each process, and makes all of them new for a new one. It calls
//! [`Runner::slice`] while the process may run, and drops the runner to end it
//! at once, whatever the program does. [`zeniba_core::Ipc`] then takes back what
//! the process held, through the supervisor.

use core::any::Any;
use core::num::NonZeroU64;

use zeniba_core::supervisor::{Cause, Slice};
use zeniba_core::{Ipc, ProcessId, Slot, Time, TimerId, WakeSet};
use zeniba_draw::frame::Frame as Pixels;
use zeniba_py::compile::parser::Input;
use zeniba_py::handle::PyClass;
use zeniba_py::module::ModuleList;
use zeniba_py::{Clock, Error, Fault, Files, Frame, Host, ReportPart, Status, Value, Vm, object};

use crate::app::DriveWait;
use crate::badge::zeniba::Events;
use crate::draw::draw::Frame as Drawn;
use crate::failure::Failure;
use crate::peers::{Outcome, abandon};
use crate::process::{ProcessState, Short, WAITS, Wait, cancel};
use crate::talk::ipc::{Call as CallHandle, Service, Subscription};

/// What stands in place of a traceback when a load is given up.
const NO_ANSWER: &[u8] = b"OSError: the drive did not answer\n";

/// Calls that wait for the process to take them.
pub const CALL_QUEUE: usize = 8;
/// Bytes of the end of the last traceback that are kept.
pub const ERROR_TEXT: usize = 512;
/// Sleeps of one process at once: the program's and that of one call.
const SLEEPS: usize = 2;

/// The system around all processes.
pub trait Platform: Any + Send {
    /// Output of the program.
    fn write(&mut self, bytes: &[u8]);
    /// As [`Host::close_handle`].
    fn close_handle(&mut self, kind: u16, number: NonZeroU64);
    /// As [`Clock::ticks_us`]. It has to go on as fast as the time of
    /// [`Ipc`], from any zero.
    fn ticks_us(&mut self) -> u64;
    /// As [`Clock::unix_ns`].
    fn unix_ns(&mut self) -> u64;
    /// As [`Host::files`]: what this process may read. An operation that an
    /// answer starts has a number from `1 << 31` up, as the runner counts its
    /// own below, and its end is told with [`Runner::deliver`].
    fn files(&mut self) -> Option<&mut dyn Files> {
        None
    }
    /// As [`Host::seed`].
    fn seed(&mut self) -> u32 {
        0
    }
    /// Locks what the processes share, runs `with` with the time of now, and
    /// unlocks. Everyone waits meanwhile, so `with` is short: `DESIGN.md` says
    /// how short.
    fn ipc<R>(&mut self, with: impl FnOnce(&mut Ipc<'_>, Time) -> R) -> R;
    /// Wakes the processes that a call of this one has given something to do.
    fn wake(&mut self, wake: WakeSet);
    /// The folder name of the app of this process.
    fn app_name(&self) -> &str {
        ""
    }
    /// Shows a notice of this background process. `false` when one may not
    /// be shown now.
    fn notify(&mut self, title: &str, text: &str) -> bool {
        let _ = (title, text);
        false
    }
}

/// What the VM of one process reaches, and what its modules leave for the
/// runner. A new process gets a new one, because the numbers of kept functions
/// start again in each VM.
pub struct ProcessHost<P> {
    pub platform: P,
    /// What the modules reach.
    pub state: ProcessState,
    /// Sleeps that have no timer yet.
    sleeps: [Option<Sleep>; SLEEPS],
    /// The end of the last traceback, as a ring from `error_from`.
    error: [u8; ERROR_TEXT],
    error_from: usize,
    error_len: usize,
    /// The start of the text has been written over.
    error_cut: bool,
    reporting: bool,
    failure: Failure,
}

impl<P: Platform> ProcessHost<P> {
    pub const fn new(platform: P) -> Self {
        Self {
            platform,
            state: ProcessState::new(),
            sleeps: [None; SLEEPS],
            error: [0; ERROR_TEXT],
            error_from: 0,
            error_len: 0,
            error_cut: false,
            reporting: false,
            failure: Failure::EMPTY,
        }
    }

    /// The work goes with the piece, however long the traceback is.
    fn keep_error(&mut self, bytes: &[u8]) {
        let skipped = bytes.len().saturating_sub(ERROR_TEXT);
        for &byte in bytes.get(skipped..).unwrap_or_default() {
            let at = (self.error_from + self.error_len) % ERROR_TEXT;
            if let Some(to) = self.error.get_mut(at) {
                *to = byte;
            }
            if self.error_len < ERROR_TEXT {
                self.error_len += 1;
            } else {
                self.error_from = (self.error_from + 1) % ERROR_TEXT;
                self.error_cut = true;
            }
        }
        self.error_cut |= skipped > 0;
    }

    /// The text in one piece, from a whole character.
    fn kept_error(&mut self) -> &[u8] {
        self.error.rotate_left(self.error_from);
        self.error_from = 0;
        let text = self.error.get(..self.error_len).unwrap_or_default();
        let cut = match self.error_cut {
            // Bytes that only go on a UTF-8 character.
            true => text
                .iter()
                .take(3)
                .take_while(|&&b| b & 0xC0 == 0x80)
                .count(),
            false => 0,
        };
        text.get(cut..).unwrap_or_default()
    }
}

impl<P: Platform> Host for ProcessHost<P> {
    fn write(&mut self, bytes: &[u8]) {
        if self.reporting {
            self.keep_error(bytes);
            self.failure.push(bytes);
        }
        self.platform.write(bytes);
    }

    fn close_handle(&mut self, kind: u16, number: NonZeroU64) {
        match kind {
            // The runner sees that its number has become 0.
            <Events as PyClass>::KIND => {}
            <Drawn as PyClass>::KIND => self.state.screen.close(),
            <Service as PyClass>::KIND
            | <CallHandle as PyClass>::KIND
            | <Subscription as PyClass>::KIND => self.state.close_peer(number),
            _ => self.platform.close_handle(kind, number),
        }
    }

    fn report_part(&mut self, part: ReportPart) {
        if self.reporting {
            self.failure.begin(part);
        }
    }

    fn clock(&mut self) -> Option<&mut dyn Clock> {
        Some(self)
    }

    fn files(&mut self) -> Option<&mut dyn Files> {
        self.platform.files()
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

    fn module_state(&mut self) -> Option<&mut dyn Any> {
        Some(&mut self.state)
    }

    fn module_state_ref(&self) -> Option<&dyn Any> {
        Some(&self.state)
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
        let number = self.state.new_operation();
        let from = self.platform.ticks_us();
        // The runner takes them after each run, so one is always free.
        if let Some(free) = self.sleeps.iter_mut().find(|sleep| sleep.is_none()) {
            *free = Some(Sleep { number, from, us });
        }
        number
    }
}

/// One wait of `sleep`. Its end is told by `ticks_us` alone: a timer only
/// says when to look, and may say it early.
#[derive(Clone, Copy)]
struct Sleep {
    number: u32,
    /// `ticks_us` at the call.
    from: u64,
    us: u64,
}

impl Sleep {
    /// What is left of it at `ticks`, `None` once it is over.
    fn left(self, ticks: u64) -> Option<u64> {
        let gone = ticks.wrapping_sub(self.from);
        self.us.checked_sub(gone).filter(|&left| left > 0)
    }
}

/// What a process runs.
#[derive(Clone, Copy)]
pub enum Program<'a> {
    /// Source text, with the name of its file for tracebacks.
    Source(&'a [u8], &'a str),
    /// A `.mpy` file.
    Image(&'a [u8]),
    /// The path of a file of [`Platform::files`], `.py` or `.mpy`. The VM
    /// reads it in pieces while the process loads.
    File(&'a str),
}

/// What a slice showed. The owner tells the supervisor.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Turn {
    /// The program is loaded: `Supervisor::loaded`.
    Loaded,
    /// The program has failed: `Supervisor::failing`. Its traceback is still
    /// to be written, so the owner slices on, also out of a pause, until
    /// `Finished` or until it is told to drop the process.
    Failing(Cause),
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
    /// What the load has waited for the drive.
    drive: DriveWait,
    /// The sleeps that go on, with no timer while none is free.
    sleeping: [Option<(Sleep, Option<TimerId>)>; SLEEPS],
    /// Oldest first, all `None` at the end.
    calls: [Option<Call>; CALL_QUEUE],
    /// The last slice began with a call under way.
    calling: bool,
    /// The last slice ran some of the program.
    ran: bool,
    /// The last slice used all its fuel.
    spent: bool,
    /// The last slice ended with nothing to do but look again.
    polls: bool,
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
        host.state.foreground = !matches!(id.slot(), Slot::Background0 | Slot::Background1);
        host.state.name = Short::new(host.platform.app_name());
        let vm = Vm::new(arena, stack, frames, host).map_err(|_| Cause::NoArena)?;
        let mut vm = vm.with_modules(modules);
        let started = match program {
            Program::Source(source, file) => vm.start_source(source, file, Input::File),
            Program::Image(image) => vm.start(image),
            Program::File(path) => vm.start_file(path).and_then(|()| {
                // Modules of the program lie beside its file.
                let folder = match path.rfind('/') {
                    Some(0) => "/",
                    Some(end) => path.get(..end).unwrap_or_default(),
                    None => "",
                };
                vm.set_arguments(&[path], &[folder])
            }),
        };
        started.map_err(|fault| match fault {
            Fault::NoSpace => Cause::ArenaFull,
            _ => Cause::Broken,
        })?;
        Ok(Self {
            vm,
            id,
            stage: Stage::Loading,
            drive: DriveWait::new(),
            sleeping: [None; SLEEPS],
            calls: [None; CALL_QUEUE],
            calling: false,
            ran: false,
            spent: false,
            polls: false,
            platform: core::marker::PhantomData,
        })
    }

    pub fn id(&self) -> ProcessId {
        self.id
    }

    pub fn host(&mut self) -> Option<&mut ProcessHost<P>> {
        self.vm.host().as_any().downcast_mut()
    }

    /// The facts of the failure, `None` without one.
    pub fn facts(&mut self) -> Option<&Failure> {
        let failure = &self.host()?.failure;
        failure.said().then_some(failure)
    }

    /// The end of the traceback of the failure, for the error page and the
    /// development channel. Empty without one.
    pub fn error_text(&mut self) -> &[u8] {
        match self.host() {
            Some(host) => host.kept_error(),
            None => &[],
        }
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

    /// Whether the program may still ask for what `operation` was for. A drive
    /// that keeps calls forgets those that are not expected.
    pub fn expects(&self, operation: u32) -> bool {
        self.vm.expects(operation)
    }

    /// Gives the result of an operation to the process. `false` when nothing
    /// waits for it any more, so the caller releases what it refers to. `now`
    /// ends a wait of the load for the drive, however late the next slice
    /// comes. An answer of the load at its deadline or later is not taken.
    pub fn deliver(&mut self, operation: u32, value: Value, now: Time) -> bool {
        if self.load_deadline().is_some_and(|end| now >= end) {
            return false;
        }
        let taken = self.stage != Stage::Over && self.vm.deliver(operation, value);
        if taken && self.stage == Stage::Loading {
            self.drive.went_on(now);
        }
        taken
    }

    /// When the load is given up if the drive does not answer: slice then.
    pub fn load_deadline(&self) -> Option<Time> {
        match self.stage {
            Stage::Loading => self.drive.deadline(),
            _ => None,
        }
    }

    /// The last slice used all its fuel, so the process can go on at once. The
    /// owner runs the chunks of a slice while it does.
    pub fn used_its_fuel(&self) -> bool {
        self.spent
    }

    /// The last slice gave `Ran` only because a sleep that has no timer can be
    /// seen to end by a later slice alone. The owner waits a moment before it.
    pub fn polls(&self) -> bool {
        self.polls
    }

    /// Runs the process for `fuel`, and moves timers and calls between it and
    /// [`Platform::ipc`] before and after. No lock is held while it runs.
    pub fn slice(&mut self, fuel: u32) -> Turn {
        (self.ran, self.spent, self.polls) = (false, false, false);
        match self.stage {
            Stage::Loading => {
                let now = self.now();
                return self.load(now, fuel);
            }
            Stage::Reporting(cause) => return self.report(cause, fuel),
            Stage::Ended | Stage::Over => return Turn::Waits,
            Stage::Running | Stage::Exiting => {}
        }
        self.wake();
        let before = self.serve();
        if self.stage == Stage::Running {
            self.next_call();
        }
        let status = self.vm.run(fuel);
        self.ran = self.vm.fuel_left() < fuel;
        self.sleep();
        // Also what was asked for in this run, which nothing else may wake.
        let served = self.serve();
        if (before || served)
            && let Some(host) = self.host()
        {
            host.state.alive = true;
        }
        // Without a timer only the next slice can end a sleep.
        let polls = self.sleeping.iter().flatten().any(|(_, t)| t.is_none());
        let exiting = self.stage == Stage::Exiting;
        match status {
            Status::Spent => {
                self.spent = true;
                let alive = self
                    .host()
                    .is_some_and(|host| core::mem::take(&mut host.state.alive));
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
                self.polls = polls && !next && !served;
                if polls || next || served {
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

    /// Whether the last slice ran some of the program, also one that
    /// [`Turn::Waits`] ended. That is work that used fuel, also the start of a
    /// callback and a collection.
    pub fn ran(&self) -> bool {
        self.ran
    }

    /// Runs `on_exit`, out of whatever the program does. `false` when there is
    /// none, or none may run, so the owner says `exited` at once. Else it
    /// slices until [`Turn::Exited`].
    pub fn exit(&mut self) -> bool {
        if !matches!(self.stage, Stage::Running | Stage::Ended) {
            return false;
        }
        let function = self.host().and_then(|host| host.state.on_exit);
        let function = function.and_then(|number| self.vm.callback(number));
        if !function.is_some_and(|function| self.vm.end_with(function)) {
            return false;
        }
        // Nothing below goes on, so nothing of it may wake the process.
        self.calls = [None; CALL_QUEUE];
        let timers = self
            .sleeping
            .map(|sleep| sleep.and_then(|(_, timer)| timer));
        self.sleeping = [None; SLEEPS];
        self.cancel(timers);
        let id = self.id;
        if let Some(host) = self.host() {
            let state = &mut host.state;
            host.platform.ipc(|ipc, _| state.drop_waits(ipc, id));
        }
        self.stage = Stage::Exiting;
        true
    }

    /// Runs until the program is loaded and no further, so that a failure of
    /// the load is told from one of the program.
    fn load(&mut self, now: Time, fuel: u32) -> Turn {
        let status = self.vm.run_load(fuel);
        self.spent = matches!(status, Status::Spent);
        // The file has not come yet.
        if self.vm.is_loading() && matches!(status, Status::Waiting(_)) {
            if self.drive.waits(now) {
                return self.give_up();
            }
            return Turn::Waits;
        }
        self.drive.went_on(now);
        if self.vm.is_loading() {
            return Turn::Ran(Slice::Busy);
        }
        match status {
            // A broken VM is not asked for a traceback.
            Status::Corrupt => {
                self.stage = Stage::Over;
                Turn::Finished(Err(Cause::Broken))
            }
            Status::Failed => {
                let cause = self.failure(Cause::Broken);
                self.fail(cause)
            }
            _ => {
                self.stage = Stage::Running;
                Turn::Loaded
            }
        }
    }

    /// Ends a load whose file does not come. No step of the VM follows.
    fn give_up(&mut self) -> Turn {
        if let Some(host) = self.host() {
            host.error_from = 0;
            host.error_len = 0;
            host.error_cut = false;
            host.failure = Failure::EMPTY;
            host.failure.begin(ReportPart::Class);
            host.failure.push(b"OSError");
            host.failure.begin(ReportPart::Message);
            host.failure.push(b"the drive did not answer");
            host.keep_error(NO_ANSWER);
            host.platform.write(NO_ANSWER);
        }
        self.stage = Stage::Over;
        Turn::Finished(Err(Cause::Broken))
    }

    fn failure(&self, otherwise: Cause) -> Cause {
        match self.vm.error() {
            Some(Error::MemoryError) => Cause::ArenaFull,
            _ => otherwise,
        }
    }

    fn fail(&mut self, cause: Cause) -> Turn {
        if let Some(host) = self.host() {
            host.error_from = 0;
            host.error_len = 0;
            host.error_cut = false;
            host.failure = Failure::EMPTY;
            host.reporting = true;
        }
        self.stage = Stage::Reporting(cause);
        Turn::Failing(cause)
    }

    /// The end is told when the text of the failure is there.
    fn report(&mut self, cause: Cause, fuel: u32) -> Turn {
        if let Ok(false) = self.vm.print_exception(fuel) {
            self.spent = true;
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

    /// The time of [`Ipc`]. `Time(0)` without a host, which no process is
    /// without.
    fn now(&mut self) -> Time {
        self.host()
            .map_or(Time(0), |host| host.platform.ipc(|_, now| now))
    }

    /// Delivers the sleeps that are over. One whose timer has fired too early,
    /// or that has none, asks for one for the rest.
    fn wake(&mut self) {
        if self.sleeping.iter().all(Option::is_none) {
            return;
        }
        let id = self.id;
        let sleeping = &mut self.sleeping;
        let Some(host) = self.vm.host().as_any().downcast_mut::<ProcessHost<P>>() else {
            return;
        };
        let ticks = host.platform.ticks_us();
        let mut over = [None; SLEEPS];
        host.platform.ipc(|ipc, now| {
            for (entry, over) in sleeping.iter_mut().zip(&mut over) {
                let Some((sleep, timer)) = *entry else {
                    continue;
                };
                // Only its own: the other marks are for who made the timer.
                if timer.is_some_and(|timer| ipc.timers.take(timer) != Ok(true)) {
                    continue;
                }
                *entry = match sleep.left(ticks) {
                    Some(left) => {
                        let timer = ipc.timers.once(id, now, left.div_ceil(1000));
                        Some((sleep, timer.ok()))
                    }
                    None => {
                        *over = Some(sleep.number);
                        None
                    }
                };
            }
        });
        for number in over.into_iter().flatten() {
            self.vm.deliver(number, Value::NONE);
        }
    }

    /// Ends the waits of the modules that can end. `true` when one did.
    fn serve(&mut self) -> bool {
        let Some(host) = self.host() else {
            return false;
        };
        let waits = host.state.waits;
        let peers = &host.state.peers;
        if waits.iter().all(Option::is_none) && !peers.untidy() && !peers.made() {
            return false;
        }
        let waited = waits.map(|wait| wait.filter(|wait| self.vm.waits_for(wait.operation())));
        // What the waits that have ended leave behind.
        let mut ended = [None; WAITS];
        for ((old, new), ended) in waits.iter().zip(&waited).zip(&mut ended) {
            if new.is_none() {
                *ended = *old;
            }
        }
        // Only the frame on top goes on at once, and so takes what it receives
        // before another wait can be given the same.
        let top =
            waited.map(|wait| wait.is_some_and(|wait| self.vm.waits_on_top(wait.operation())));
        // The number of the object of each wait, as it is now.
        let numbers =
            waited.map(|wait| NonZeroU64::new(self.vm.waiting_handle(wait?.operation())?));
        let id = self.id;
        let Some(host) = self.vm.host().as_any().downcast_mut::<ProcessHost<P>>() else {
            return false;
        };
        host.state.waits = waited;
        let mut over = [None; WAITS];
        // A notice goes out without the lock of `Ipc`.
        let screen = &host.state.screen;
        let has_frame = screen.frame.is_some() && !screen.present;
        for (wait, over) in host.state.waits.iter_mut().zip(&mut over) {
            if let Some(Wait::Frame { operation }) = wait
                && has_frame
            {
                *over = Some((*operation, Value::NONE));
                *wait = None;
            }
            if let Some(Wait::Notify {
                operation,
                title,
                text,
            }) = wait
            {
                let shown = host.platform.notify(title.as_str(), text.as_str());
                *over = Some((*operation, Value::bool(shown)));
                *wait = None;
            }
        }
        let state = &mut host.state;
        let wake = host.platform.ipc(|ipc, now| {
            let mut wake = WakeSet::EMPTY;
            // Before a name or a subscription that it came through goes.
            state.peers.commit(ipc, id, now);
            for wait in ended.into_iter().flatten() {
                match wait {
                    Wait::Next { timer, .. } => cancel(ipc, timer.map(|(timer, _)| timer)),
                    Wait::Ipc { ask, timer, .. } => abandon(ipc, id, &ask, timer),
                    Wait::Notify { .. } | Wait::Frame { .. } => {}
                }
            }
            wake = wake.union(state.peers.tidy(ipc, id));
            for (((at, over), top), number) in (0..WAITS).zip(&mut over).zip(top).zip(numbers) {
                let Some(Some(mut wait)) = state.waits.get(at).copied() else {
                    continue;
                };
                let outcome = match &mut wait {
                    // A wait of a closed object ends, and its second part
                    // raises.
                    Wait::Next { timer, .. } if number.is_none() => {
                        cancel(ipc, timer.map(|(timer, _)| timer));
                        Value::int(0)
                    }
                    Wait::Ipc {
                        closed: true,
                        timer,
                        ..
                    } => {
                        cancel(ipc, *timer);
                        Value::int(0)
                    }
                    Wait::Next { timer, watched, .. } if top => {
                        let event = number.and_then(|number| {
                            state.next_event(ipc, id, now, number, watched, timer)
                        });
                        event.and_then(|(kind, what)| {
                            cancel(ipc, timer.map(|(timer, _)| timer));
                            Value::int(i32::from(kind) << 8 | i32::from(what as u8))
                        })
                    }
                    Wait::Ipc { ask, timer, .. } => {
                        let served = state.peers.serve(ipc, id, now, ask, timer, top, &mut wake);
                        served.and_then(|outcome| {
                            cancel(ipc, *timer);
                            match outcome {
                                Outcome::Code(code) => Value::int(code),
                                Outcome::Bool(value) => Some(Value::bool(value)),
                            }
                        })
                    }
                    Wait::Next { .. } | Wait::Notify { .. } | Wait::Frame { .. } => None,
                };
                if let Some(entry) = state.waits.get_mut(at) {
                    *over = outcome.map(|outcome| (wait.operation(), outcome));
                    *entry = outcome.is_none().then_some(wait);
                }
            }
            wake
        });
        if wake != WakeSet::EMPTY {
            host.platform.wake(wake);
        }
        let mut served = false;
        for (operation, value) in over.into_iter().flatten() {
            served |= self.vm.deliver(operation, value);
        }
        served
    }

    fn sleep(&mut self) {
        let mut ended = [None; SLEEPS];
        for (entry, ended) in self.sleeping.iter_mut().zip(&mut ended) {
            if let Some((sleep, timer)) = *entry
                && !self.vm.waits_for(sleep.number)
            {
                *ended = timer;
                *entry = None;
            }
        }
        self.cancel(ended);
        let sleeps = self.host().map(|host| core::mem::take(&mut host.sleeps));
        for sleep in sleeps.into_iter().flatten().flatten() {
            // The program and one call can sleep at once, so one is free.
            let free = self.sleeping.iter_mut().find(|entry| entry.is_none());
            if let Some(free) = free
                && self.vm.waits_for(sleep.number)
            {
                let id = self.id;
                let Some(host) = self.vm.host().as_any().downcast_mut::<ProcessHost<P>>() else {
                    return;
                };
                // The time counts from the call, not from here. A timer for
                // nothing is due at once.
                let ticks = host.platform.ticks_us();
                let left = sleep.left(ticks).unwrap_or(0);
                let timer = host
                    .platform
                    .ipc(|ipc, now| ipc.timers.once(id, now, left.div_ceil(1000)));
                *free = Some((sleep, timer.ok()));
            }
        }
    }

    /// Cancels these timers, under one lock.
    fn cancel(&mut self, timers: [Option<TimerId>; SLEEPS]) {
        if timers.iter().all(Option::is_none) {
            return;
        }
        if let Some(host) = self.host() {
            host.platform.ipc(|ipc, _| {
                for timer in timers.into_iter().flatten() {
                    let _ = ipc.timers.cancel(timer);
                }
            });
        }
    }

    /// Whether the program has a `Frame` and the frame is away.
    pub(crate) fn held_back(&mut self) -> bool {
        self.host().is_some_and(|host| host.state.screen.away())
    }

    #[cfg(test)]
    pub(crate) fn fuel_left(&self) -> u32 {
        self.vm.fuel_left()
    }

    /// What Ctrl-C of the REPL does to a program.
    #[cfg(test)]
    pub(crate) fn keyboard_interrupt(&mut self) {
        let _ = self.vm.raise(object::KEYBOARD_INTERRUPT);
    }

    /// The frame has come to the program.
    pub fn give_frame(&mut self, frame: Pixels<'static>) {
        if let Some(host) = self.host() {
            host.state.screen.frame = Some(frame);
        }
    }

    /// Takes the frame from the program, which runs no slice meanwhile.
    pub fn take_frame(&mut self) -> Option<Pixels<'static>> {
        let screen = &mut self.host()?.state.screen;
        screen.present = false;
        screen.frame.take()
    }

    /// The frame that the program has shown with `present`.
    pub fn presented(&mut self) -> Option<Pixels<'static>> {
        let shows = self.host().is_some_and(|host| host.state.screen.present);
        if shows { self.take_frame() } else { None }
    }

    /// Whether `draw.frame` has been called and nobody asked for the frame
    /// since. The caller then does.
    pub fn wants_frame(&mut self) -> bool {
        self.host().is_some_and(|host| {
            let screen = &mut host.state.screen;
            core::mem::take(&mut screen.wanted) && screen.frame.is_none()
        })
    }

    /// [`Self::wants_frame`] could not be passed on.
    pub fn still_wants_frame(&mut self) {
        if let Some(host) = self.host() {
            host.state.screen.wanted = true;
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
            if self.vm.interrupt_kept(call.function, &[call.argument]) {
                self.calling = true;
                return;
            }
        }
    }
}

#[cfg(test)]
mod tests;
