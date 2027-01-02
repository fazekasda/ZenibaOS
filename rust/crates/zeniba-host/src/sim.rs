//! An app with both of its programs on the computer, as the badge runs them:
//! the supervisor, one [`Ipc`] behind a lock and a [`Runner`] for each
//! process.
//!
//! Time is virtual. It goes on by 1 ms while a process computes and jumps to
//! the next deadline when all wait, so a run is fast and always the same. Each
//! output line starts with the process that wrote it, and lines of `system:`
//! say what the supervisor did.
//!
//! The memory of the processes is never given back: this is for tests and for
//! a tool that ends.

use std::collections::VecDeque;
use std::ffi::OsStr;
use std::num::NonZeroU64;
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, PoisonError};

use zeniba_core::input::AppButton;
use zeniba_core::supervisor::{App, Order, Orders, Place, Starter, State, Supervisor};
use zeniba_core::{
    Ipc, MESSAGE, POOL, ProcessId, RequestValues, Slot, TOPIC_VALUE, TOPICS, Time, TopicValues,
    WakeSet,
};
use zeniba_py::{Answer, Files, Frame, Stat, Value};
use zeniba_pyapi::MODULES;
use zeniba_pyapi::app::{AppFiles, Found, Probe, Probed, ROOT};
use zeniba_pyapi::process::ProcessState;
use zeniba_pyapi::runner::{Platform, ProcessHost, Program, Runner, Turn};

use crate::files::DiskFiles;

/// A run that takes longer in virtual time is given up.
const LIMIT_MS: u64 = 60_000;
/// A notice is refused this long after the last one.
const NOTICE_MS: u64 = 10_000;
/// How long a notice waits for a page to close, as `zeniba-ui`.
const NOTICE_WAIT_MS: u64 = 60_000;
/// Fuel of one slice.
const FUEL: u32 = 1000;
/// What the arenas of the apps may take together, the plan's table of PSRAM.
const APPS_KB: u32 = 4096;
const STACK_VALUES: usize = 1024;
const FRAMES: usize = 128;
/// 1 January 2026, for `time.time`.
const EPOCH_NS: u64 = 1_767_225_600_000_000_000;

const SLOTS: [Slot; 3] = [Slot::Foreground, Slot::Background0, Slot::Background1];

/// What a script does to the processes.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Action {
    Home,
    /// A system page covers the screen of the foreground program.
    Pause,
    /// A button of the badge goes down or up.
    Press(u32),
    Release(u32),
    /// As from the process list.
    StopFront,
    StopBack,
}

/// An [`Action`] at a virtual time in ms.
pub type Step = (u64, Action);

/// A script has one step in a line, such as `500 stop back`, `600 home` or
/// `700 stop front`, `800 pause`,
/// `900 press a` or `950 release down`, in the order of their times. Empty lines
/// and `#` are skipped. The error is the line that is none of these, or goes back in time.
pub fn script(text: &str) -> Result<Vec<Step>, String> {
    let lines = text.lines().map(str::trim);
    let mut last = 0;
    lines
        .filter(|line| !line.is_empty() && !line.starts_with('#'))
        .map(|line| {
            let step = line.split_once(' ').and_then(|(at, what)| {
                let action = match what.trim() {
                    "home" => Action::Home,
                    "pause" => Action::Pause,
                    "stop front" => Action::StopFront,
                    "stop back" => Action::StopBack,
                    what => button(what)?,
                };
                let at = at.parse().ok().filter(|&at| at >= last)?;
                last = at;
                Some((at, action))
            });
            step.ok_or_else(|| line.to_owned())
        })
        .collect()
}

/// `press` or `release` and the name of a button.
fn button(what: &str) -> Option<Action> {
    let (how, name) = what.split_once(' ')?;
    let button = match name {
        "a" => AppButton::A,
        "b" => AppButton::B,
        "c" => AppButton::C,
        "up" => AppButton::Up,
        "down" => AppButton::Down,
        _ => return None,
    } as u32;
    match how {
        "press" => Some(Action::Press(button)),
        "release" => Some(Action::Release(button)),
        _ => None,
    }
}

/// The output of all processes, in whole lines.
#[derive(Clone, Default)]
struct Log(Arc<Mutex<String>>);

impl Log {
    fn line(&self, who: &str, text: &str) {
        let mut log = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        for part in [who, ": ", text, "\n"] {
            log.push_str(part);
        }
    }

    fn take(&self) -> String {
        std::mem::take(&mut self.0.lock().unwrap_or_else(PoisonError::into_inner))
    }
}

/// The folder that holds the folder of the app, as the drive.
struct Drive {
    apps: PathBuf,
    files: DiskFiles,
}

impl Drive {
    fn path(&self, path: &[u8]) -> Option<PathBuf> {
        let below = path.strip_prefix(ROOT.as_bytes())?.strip_prefix(b"/")?;
        Some(self.apps.join(OsStr::from_bytes(below)))
    }
}

impl Files for Drive {
    fn stat(&mut self, path: &[u8]) -> Answer<Stat> {
        match self.path(path) {
            Some(path) => self.files.stat(path.as_os_str().as_bytes()),
            None => Answer::Now(Stat::Missing),
        }
    }

    fn read(&mut self, path: &[u8], mark: u32, offset: u32, into: &mut [u8]) -> Answer<usize> {
        let path = self.path(path).unwrap_or_default();
        let path = path.as_os_str().as_bytes();
        self.files.read(path, mark, offset, into)
    }
}

/// What the processes share with their owner.
#[derive(Clone)]
struct Shared {
    ipc: Arc<Mutex<Ipc<'static>>>,
    /// Virtual ms since the start.
    now: Arc<AtomicU64>,
    log: Log,
    /// The time of the last notice that was shown.
    noticed: Arc<Mutex<Noticed>>,
    /// What calls of the modules have woken.
    woken: Arc<Mutex<WakeSet>>,
    /// A system page covers the screen, so notices wait.
    covered: Arc<AtomicBool>,
}

impl Shared {
    fn now(&self) -> Time {
        Time(self.now.load(Ordering::Relaxed))
    }

    fn ipc<R>(&self, with: impl FnOnce(&mut Ipc<'static>) -> R) -> R {
        with(&mut self.ipc.lock().unwrap_or_else(PoisonError::into_inner))
    }
}

/// The system of one process.
struct Machine {
    name: &'static str,
    shared: Shared,
    files: AppFiles<Drive>,
    /// The folder of the app.
    app: String,
    /// A line that has no end yet.
    line: Vec<u8>,
}

impl Machine {
    fn end_line(&mut self) {
        let text = String::from_utf8_lossy(&self.line).into_owned();
        self.shared.log.line(self.name, &text);
        self.line.clear();
    }
}

impl Platform for Machine {
    fn write(&mut self, bytes: &[u8]) {
        for &byte in bytes {
            match byte {
                b'\n' => self.end_line(),
                _ => self.line.push(byte),
            }
        }
    }

    fn close_handle(&mut self, _: u16, _: NonZeroU64) {}

    fn wake(&mut self, wake: WakeSet) {
        let woken = self.shared.woken.lock();
        let mut woken = woken.unwrap_or_else(PoisonError::into_inner);
        *woken = woken.union(wake);
    }

    fn ticks_us(&mut self) -> u64 {
        self.shared.now().0.saturating_mul(1000)
    }

    fn unix_ns(&mut self) -> u64 {
        EPOCH_NS.saturating_add(self.shared.now().0.saturating_mul(1_000_000))
    }

    fn ipc<R>(&mut self, with: impl FnOnce(&mut Ipc<'_>, Time) -> R) -> R {
        let now = self.shared.now();
        self.shared.ipc(|ipc| with(ipc, now))
    }

    fn files(&mut self) -> Option<&mut dyn Files> {
        Some(&mut self.files)
    }

    fn app_name(&self) -> &str {
        &self.app
    }

    fn notify(&mut self, title: &str, text: &str) -> bool {
        let now = self.shared.now();
        let covered = self.shared.covered.load(Ordering::Relaxed);
        let noticed = self.shared.noticed.lock();
        let mut noticed = noticed.unwrap_or_else(PoisonError::into_inner);
        // As `zeniba-ui`: each background slot has its own time, and one
        // notice of it waits at most.
        let [first, second] = &mut *noticed;
        let last = if self.name == "back" { first } else { second };
        if last.is_some_and(|(then, waits)| {
            let waits = waits && covered && now.0 < then.0 + NOTICE_WAIT_MS;
            waits || now.0 < then.0 + NOTICE_MS
        }) {
            return false;
        }
        *last = Some((now, covered));
        let line = format!("notice from {}: {title}: {text}", self.app);
        self.shared.log.line("system", &line);
        true
    }
}

/// When each background slot last had a notice accepted, and whether it had
/// to wait.
type Noticed = [Option<(Time, bool)>; 2];

/// A process with what its owner keeps of it. It gets slices as `Owner` of
/// `zeniba-pyapi` gives them: one that waits only when something wakes it.
struct Process {
    runner: Runner<'static, Machine>,
    /// It has something to do.
    ready: bool,
    paused: bool,
    /// It writes its traceback or runs `on_exit`, which no pause stops.
    ending: bool,
    /// It has run a Python instruction.
    ran: bool,
}

impl Process {
    fn runs(&self) -> bool {
        self.ready && (!self.paused || self.ending)
    }
}

fn name(slot: Slot) -> &'static str {
    match slot {
        Slot::Foreground => "front",
        _ => "back",
    }
}

fn leak<T: Clone>(value: T, len: usize) -> &'static mut [T] {
    Box::leak(vec![value; len].into_boxed_slice())
}

/// What a run showed.
pub struct Run {
    /// The lines of the processes and of `system:`.
    pub written: String,
    /// What is wrong with the run itself.
    pub error: Option<String>,
}

/// The app of one folder and its processes.
pub struct Sim {
    shared: Shared,
    supervisor: Supervisor,
    /// The error page of a failed program is up.
    error_page: bool,
    processes: Vec<Process>,
    apps: PathBuf,
    folder: String,
    found: Found,
}

impl Sim {
    /// Reads the folder and starts its programs. The error says why it is no
    /// app.
    pub fn new(folder: &Path) -> Result<Self, String> {
        let folder = folder.canonicalize().map_err(|e| e.to_string())?;
        let apps = folder.parent().ok_or("the folder has no parent")?;
        let name = folder.file_name().and_then(OsStr::to_str);
        let name = name.ok_or("the folder has no name")?;
        let mut files = files(apps, name)?;
        let found = match Probe::new().step(&mut files, Time(0)) {
            Probed::Done(found) => found.map_err(|refused| refused.to_string())?,
            Probed::Waits(_) => return Err("the drive did not answer".to_owned()),
        };
        let requests: &mut RequestValues = Box::leak(Box::new([[0; MESSAGE]; 16]));
        let topics: &mut TopicValues = Box::leak(Box::new([[0; TOPIC_VALUE]; TOPICS]));
        let shared = Shared {
            ipc: Arc::new(Mutex::new(Ipc::new(requests, topics, leak(0, POOL)))),
            now: Arc::default(),
            log: Log::default(),
            noticed: Arc::default(),
            woken: Arc::new(Mutex::new(WakeSet::EMPTY)),
            covered: Arc::default(),
        };
        let mut sim = Self {
            shared,
            supervisor: Supervisor::new(APPS_KB),
            error_page: false,
            processes: Vec::new(),
            apps: apps.to_owned(),
            folder: name.to_owned(),
            found,
        };
        sim.start(Place::Foreground)?;
        if found.manifest.background.is_some() {
            sim.start(Place::Background)?;
        }
        Ok(sim)
    }

    fn start(&mut self, place: Place) -> Result<(), String> {
        let now = self.shared.now();
        let kb = self.found.memory_kb(place);
        let supervisor = &mut self.supervisor;
        let orders = self
            .shared
            .ipc(|ipc| supervisor.start(ipc, place, App(1), kb, Starter::Wearer, now));
        let orders = orders.map_err(|refused| format!("refused: {refused:?}"))?;
        self.carry_out(orders);
        Ok(())
    }

    /// Runs until no process is left or nothing can happen any more.
    pub fn run(mut self, script: &[Step]) -> Run {
        let mut script: VecDeque<Step> = script.iter().copied().collect();
        // The error page stays after the last process, until HOME.
        while self.any_live() || (self.error_page && !script.is_empty()) {
            let now = self.shared.now();
            while script.front().is_some_and(|step| step.0 <= now.0) {
                if let Some((_, action)) = script.pop_front() {
                    self.act(action);
                }
            }
            let woken = self.shared.ipc(|ipc| ipc.expire(now));
            self.wake(woken);
            let orders = self.supervisor.expire(now);
            self.carry_out(orders);
            let front = self.live(Slot::Foreground);
            let paused = front.is_some_and(|id| self.find(id).is_some_and(|p| p.paused));
            let covered = paused || self.error_page;
            // What waited under a page goes up when it closes.
            if !covered && self.shared.covered.load(Ordering::Relaxed) {
                let noticed = self.shared.noticed.lock();
                let mut noticed = noticed.unwrap_or_else(PoisonError::into_inner);
                for (_, waits) in noticed.iter_mut().flatten() {
                    *waits = false;
                }
            }
            self.shared.covered.store(covered, Ordering::Relaxed);
            for slot in SLOTS {
                self.slice(slot);
            }
            let runnable = self.processes.iter().any(Process::runs);
            if !self.any_live() && !self.error_page {
                break;
            }
            // The next time at which something happens without a process.
            let deadlines = [
                self.shared.ipc(|ipc| ipc.next_deadline()),
                self.supervisor.next_deadline(),
                script.front().map(|step| Time(step.0)),
            ];
            let loads = self.processes.iter().map(|p| p.runner.load_deadline());
            let next = deadlines.into_iter().chain(loads).flatten().min();
            let next = match (runnable, next) {
                (true, _) => now.0 + 1,
                (false, Some(next)) => next.0.max(now.0 + 1),
                (false, None) => {
                    if self.any_live() {
                        let text = "nothing can happen any more";
                        self.shared.log.line("system", text);
                    }
                    break;
                }
            };
            if next > LIMIT_MS {
                self.shared
                    .log
                    .line("system", "given up, it takes too long");
                break;
            }
            self.shared.now.store(next, Ordering::Relaxed);
        }
        // A run that is given up leaves processes.
        for process in std::mem::take(&mut self.processes) {
            self.last_words(process);
        }
        let error = script
            .front()
            .map(|(at, _)| format!("the step at {at} ms comes after the end of the run"));
        Run {
            written: self.shared.log.take(),
            error,
        }
    }

    /// What is left to say of a process that goes.
    fn last_words(&self, mut process: Process) {
        let slot = process.runner.id().slot();
        if let Some(host) = process.runner.host()
            && !host.platform.line.is_empty()
        {
            host.platform.end_line();
        }
        if !process.ran {
            let text = format!("{} ran no instruction", name(slot));
            self.shared.log.line("system", &text);
        }
    }

    /// The processes that `set` names get a slice again.
    fn wake(&mut self, set: WakeSet) {
        for process in &mut self.processes {
            process.ready |= set.contains(process.runner.id().slot());
        }
    }

    fn any_live(&self) -> bool {
        SLOTS.iter().any(|&slot| self.live(slot).is_some())
    }

    fn live(&self, slot: Slot) -> Option<ProcessId> {
        let info = self.supervisor.info(slot);
        info.process
            .filter(|_| info.state != State::Empty)
            .map(|process| process.0)
    }

    fn act(&mut self, action: Action) {
        let now = self.shared.now();
        let slots: &[Slot] = match action {
            Action::Home
            | Action::Pause
            | Action::Press(_)
            | Action::Release(_)
            | Action::StopFront => &[Slot::Foreground],
            Action::StopBack => &[Slot::Background0, Slot::Background1],
        };
        // HOME also closes the error page of a program that has gone.
        let closes = action == Action::Home && self.error_page;
        if !closes && !slots.iter().any(|&slot| self.live(slot).is_some()) {
            let text = format!("no program for {action:?} at {} ms", now.0);
            self.shared.log.line("system", &text);
            return;
        }
        if action == Action::Home {
            let orders = self.supervisor.home(now);
            return self.carry_out(orders);
        }
        match action {
            Action::Press(button) => return self.button(button, true),
            Action::Release(button) => return self.button(button, false),
            _ => {}
        }
        for &slot in slots {
            if let Some(id) = self.live(slot) {
                let orders = match action {
                    Action::Pause => self.supervisor.pause(id),
                    _ => self.supervisor.stop(id, now),
                };
                self.carry_out(orders.unwrap_or_default());
            }
        }
    }

    /// A button of the badge, for the foreground program. The one that a
    /// system page covers hears no press.
    fn button(&mut self, button: u32, down: bool) {
        let Some(id) = self.live(Slot::Foreground) else {
            return;
        };
        if down && self.find(id).is_some_and(|process| process.paused) {
            return;
        }
        // A press without room for it is dropped, and its release with it.
        let woken = self.shared.ipc(|ipc| ipc.events.button(id, button, down));
        self.wake(woken.unwrap_or(WakeSet::EMPTY));
    }

    fn find(&mut self, id: ProcessId) -> Option<&mut Process> {
        self.processes.iter_mut().find(|p| p.runner.id() == id)
    }

    /// One slice of the process in `slot`, if it has something to do.
    fn slice(&mut self, slot: Slot) {
        let Some(id) = self.live(slot) else {
            return;
        };
        let now = self.shared.now();
        let Some(process) = self.find(id) else {
            return;
        };
        // A load that the drive does not answer has to be given up.
        let given_up = process.runner.load_deadline();
        process.ready |= given_up.is_some_and(|end| now >= end);
        if !process.runs() {
            return;
        }
        let turn = process.runner.slice(FUEL);
        process.ran |= process.runner.ran();
        let woken = self.shared.woken.lock();
        let woken = core::mem::replace(
            &mut *woken.unwrap_or_else(PoisonError::into_inner),
            WakeSet::EMPTY,
        );
        self.wake(woken);
        let Some(process) = self.find(id) else {
            return;
        };
        match turn {
            Turn::Failing(_) => process.ending = true,
            // An `on_exit` that waits is still ending.
            Turn::Waits => process.ready = false,
            Turn::Finished(_) | Turn::Exited => {
                process.ready = false;
                process.ending = false;
            }
            Turn::Loaded | Turn::Ran(_) => {}
        }
        let now = self.shared.now();
        let supervisor = &mut self.supervisor;
        let orders = match turn {
            Turn::Loaded => supervisor.loaded(id),
            Turn::Failing(cause) => supervisor.failing(id, cause, now),
            Turn::Ran(slice) => supervisor.slice(id, slice, now),
            Turn::Waits => supervisor.slice(id, zeniba_core::supervisor::Slice::Alive, now),
            Turn::Finished(outcome) => supervisor.finished(id, outcome, now),
            Turn::Exited => supervisor.exited(id),
        };
        // `Stale` for a process that an order of this round has ended.
        self.carry_out(orders.unwrap_or_default());
    }

    fn carry_out(&mut self, orders: Orders) {
        for order in orders.iter() {
            match order {
                Order::Load {
                    process, arena_kb, ..
                } => self.load(process, arena_kb),
                Order::Pause(id) | Order::Resume(id) => {
                    if let Some(process) = self.find(id) {
                        process.paused = matches!(order, Order::Pause(_));
                    }
                }
                Order::Exit(id, until) => {
                    let late = self.shared.now() >= until;
                    let exits = self.find(id).is_some_and(|process| {
                        let exits = !late && process.runner.exit();
                        process.ready = exits;
                        process.ending = exits;
                        exits
                    });
                    if !exits {
                        let orders = self.supervisor.exited(id);
                        self.carry_out(orders.unwrap_or_default());
                    }
                }
                Order::Drop(id) => self.drop_process(id),
                Order::ShowError { cause, .. } => {
                    self.error_page = true;
                    let text = format!("error page: {cause:?}");
                    self.shared.log.line("system", &text);
                }
                Order::NoticeFailed { cause, .. } => {
                    let text = format!("notice: background failed: {cause:?}");
                    self.shared.log.line("system", &text);
                }
                // The page covers the screen, and no wearer answers it.
                Order::ShowNotResponding { process, .. } => {
                    let text = format!("not responding: {}", name(process.slot()));
                    self.shared.log.line("system", &text);
                    let orders = self.supervisor.pause(process);
                    self.carry_out(orders.unwrap_or_default());
                }
                Order::NoticeGivenUp { .. } => {
                    let text = "notice: the app is not started any more";
                    self.shared.log.line("system", text);
                }
                Order::WithdrawError => {
                    self.error_page = false;
                    self.shared.log.line("system", "error page closed");
                }
                Order::WithdrawNotResponding => {}
            }
        }
    }

    fn load(&mut self, id: ProcessId, arena_kb: u32) {
        let background = self.found.manifest.background;
        let file = match (id.slot(), &background) {
            (Slot::Foreground, _) | (_, None) => self.found.entry,
            (_, Some(file)) => file.as_str(),
        };
        let runner = files(&self.apps, &self.folder).ok().and_then(|files| {
            let machine = Machine {
                name: name(id.slot()),
                shared: self.shared.clone(),
                files,
                app: self.folder.clone(),
                line: Vec::new(),
            };
            Runner::new(
                id,
                leak(0, arena_kb as usize * 256),
                leak(Value::NULL, STACK_VALUES),
                leak(Frame::EMPTY, FRAMES),
                Box::leak(Box::new(ProcessHost::new(
                    machine,
                    Box::leak(Box::new(ProcessState::new())),
                ))),
                &MODULES,
                Program::File(file),
            )
            .ok()
        });
        match runner {
            Some(runner) => self.processes.push(Process {
                runner,
                ready: true,
                paused: false,
                ending: false,
                ran: false,
            }),
            None => {
                let cause = zeniba_core::supervisor::Cause::NoArena;
                let orders = self.supervisor.finished(id, Err(cause), self.shared.now());
                self.carry_out(orders.unwrap_or_default());
            }
        }
    }

    fn drop_process(&mut self, id: ProcessId) {
        if let Some(at) = self.processes.iter().position(|p| p.runner.id() == id) {
            let process = self.processes.swap_remove(at);
            self.last_words(process);
        }
        let supervisor = &mut self.supervisor;
        let dropped = self.shared.ipc(|ipc| supervisor.dropped(ipc, id));
        let Ok((closed, orders)) = dropped else {
            return;
        };
        self.wake(closed.wake);
        if let Some(end) = self.supervisor.info(id.slot()).last {
            let text = format!("{} ended: {end:?}", name(id.slot()));
            self.shared.log.line("system", &text);
        }
        self.carry_out(orders);
    }
}

fn files(apps: &Path, folder: &str) -> Result<AppFiles<Drive>, String> {
    let drive = Drive {
        apps: apps.to_owned(),
        files: DiskFiles,
    };
    AppFiles::new(drive, folder).map_err(|refused| refused.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_step_after_the_end_of_the_run_is_an_error() {
        let folder = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/apps/notices");
        let run = Sim::new(&folder).map(|sim| sim.run(&[(50_000, Action::Home)]));
        let error = run.ok().and_then(|run| run.error);
        let end = "the step at 50000 ms comes after the end of the run";
        assert_eq!(error.as_deref(), Some(end));
    }

    #[test]
    fn a_script_has_a_step_in_a_line() {
        let text = "# as a wearer\n\n5 home\n10 stop front\n 20  stop back\n";
        let steps = [
            (5, Action::Home),
            (10, Action::StopFront),
            (20, Action::StopBack),
        ];
        let pressed = [(1, Action::Press(4)), (2, Action::Release(0))];
        assert_eq!(script("1 press a\n2 release down"), Ok(pressed.to_vec()));
        assert_eq!(script(text), Ok(steps.to_vec()));
        for bad in ["home", "x home", "5 sleep", "5", "5 press x"] {
            assert_eq!(script(bad), Err(bad.to_owned()));
        }
        assert_eq!(script("9 home\n5 home"), Err("5 home".to_owned()));
    }
}
