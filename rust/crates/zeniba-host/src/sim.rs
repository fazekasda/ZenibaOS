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
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, PoisonError};

use zeniba_core::supervisor::{App, Order, Orders, Place, Starter, State, Supervisor};
use zeniba_core::{
    Ipc, MESSAGE, POOL, ProcessId, RequestValues, Slot, TOPIC_VALUE, TOPICS, Time, TopicValues,
};
use zeniba_py::{Answer, Files, Frame, Stat, Value};
use zeniba_pyapi::MODULES;
use zeniba_pyapi::app::{AppFiles, Found, Probe, Probed, ROOT};
use zeniba_pyapi::runner::{Platform, ProcessHost, Program, Runner, Turn};

use crate::files::DiskFiles;

/// A run that takes longer in virtual time is given up.
const LIMIT_MS: u64 = 60_000;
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
    /// As from the process list.
    StopFront,
    StopBack,
}

/// An [`Action`] at a virtual time in ms.
pub type Step = (u64, Action);

/// A script has one step in a line, such as `500 stop back`, `600 home` or
/// `700 stop front`, in the order of their times. Empty lines and `#` are
/// skipped. The error is the line that is none of these, or goes back in time.
pub fn script(text: &str) -> Result<Vec<Step>, String> {
    let lines = text.lines().map(str::trim);
    let mut last = 0;
    lines
        .filter(|line| !line.is_empty() && !line.starts_with('#'))
        .map(|line| {
            let step = line.split_once(' ').and_then(|(at, what)| {
                let action = match what.trim() {
                    "home" => Action::Home,
                    "stop front" => Action::StopFront,
                    "stop back" => Action::StopBack,
                    _ => return None,
                };
                let at = at.parse().ok().filter(|&at| at >= last)?;
                last = at;
                Some((at, action))
            });
            step.ok_or_else(|| line.to_owned())
        })
        .collect()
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
}

struct Process {
    runner: Runner<'static, Machine>,
    paused: bool,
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

/// The app of one folder and its processes.
pub struct Sim {
    shared: Shared,
    supervisor: Supervisor,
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
        };
        let mut sim = Self {
            shared,
            supervisor: Supervisor::new(APPS_KB),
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

    /// Runs until no process is left or nothing can happen any more, and says
    /// what was written. The error has that too, and says that the script
    /// still had a step.
    pub fn run(mut self, script: &[Step]) -> Result<String, String> {
        let mut script: VecDeque<Step> = script.iter().copied().collect();
        while self.any_live() {
            let now = self.shared.now();
            while script.front().is_some_and(|step| step.0 <= now.0) {
                if let Some((_, action)) = script.pop_front() {
                    self.act(action);
                }
            }
            let _ = self.shared.ipc(|ipc| ipc.expire(now));
            let orders = self.supervisor.expire(now);
            self.carry_out(orders);
            let mut ran = false;
            for slot in SLOTS {
                ran |= self.slice(slot);
            }
            // The next time at which something happens without a process.
            let deadlines = [
                self.shared.ipc(|ipc| ipc.next_deadline()),
                self.supervisor.next_deadline(),
                script.front().map(|step| Time(step.0)),
            ];
            let loads = self.processes.iter().map(|p| p.runner.load_deadline());
            let next = deadlines.into_iter().chain(loads).flatten().min();
            let next = match (ran, next) {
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
        // A run that is given up leaves processes, with what they began to
        // write.
        for process in &mut self.processes {
            if let Some(host) = process.runner.host()
                && !host.platform.line.is_empty()
            {
                host.platform.end_line();
            }
        }
        let written = self.shared.log.take();
        match script.front() {
            None => Ok(written),
            Some((at, _)) => Err(format!(
                "{written}the step at {at} ms comes after the end of the run\n"
            )),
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
            Action::Home => {
                let orders = self.supervisor.home(now);
                return self.carry_out(orders);
            }
            Action::StopFront => &[Slot::Foreground],
            Action::StopBack => &[Slot::Background0, Slot::Background1],
        };
        for &slot in slots {
            if let Some(id) = self.live(slot) {
                let orders = self.supervisor.stop(id, now);
                self.carry_out(orders.unwrap_or_default());
            }
        }
    }

    fn find(&mut self, id: ProcessId) -> Option<&mut Process> {
        self.processes.iter_mut().find(|p| p.runner.id() == id)
    }

    /// One slice of the process in `slot`. `true` when it has done something,
    /// so that it may have more to do at once.
    fn slice(&mut self, slot: Slot) -> bool {
        let Some(id) = self.live(slot) else {
            return false;
        };
        let Some(process) = self.find(id).filter(|process| !process.paused) else {
            return false;
        };
        let turn = process.runner.slice(FUEL);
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
        // A program that ran and then waits may have left news for another.
        turn != Turn::Waits || self.find(id).is_some_and(|p| p.runner.ran())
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
                Order::Exit(id) => {
                    let exits = self.find(id).is_some_and(|process| {
                        process.paused = false;
                        process.runner.exit()
                    });
                    if !exits {
                        let orders = self.supervisor.exited(id);
                        self.carry_out(orders.unwrap_or_default());
                    }
                }
                Order::Drop(id) => self.drop_process(id),
                Order::ShowError { cause, .. } => {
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
                Order::WithdrawError | Order::WithdrawNotResponding => {}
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
                line: Vec::new(),
            };
            Runner::new(
                id,
                leak(0, arena_kb as usize * 256),
                leak(Value::NULL, STACK_VALUES),
                leak(Frame::EMPTY, FRAMES),
                Box::leak(Box::new(ProcessHost::new(machine))),
                &MODULES,
                Program::File(file),
            )
            .ok()
        });
        match runner {
            Some(runner) => self.processes.push(Process {
                runner,
                paused: false,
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
            let mut process = self.processes.swap_remove(at);
            if let Some(host) = process.runner.host()
                && !host.platform.line.is_empty()
            {
                host.platform.end_line();
            }
        }
        let supervisor = &mut self.supervisor;
        let dropped = self.shared.ipc(|ipc| supervisor.dropped(ipc, id));
        let Ok((_, orders)) = dropped else {
            return;
        };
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
        let folder = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/apps/dies");
        let run = Sim::new(&folder).and_then(|sim| sim.run(&[(50_000, Action::Home)]));
        let error = run.err().unwrap_or_default();
        let end = "the step at 50000 ms comes after the end of the run\n";
        assert!(error.ends_with(end), "{error}");
    }

    #[test]
    fn a_script_has_a_step_in_a_line() {
        let text = "# as a wearer\n\n5 home\n10 stop front\n 20  stop back\n";
        let steps = [
            (5, Action::Home),
            (10, Action::StopFront),
            (20, Action::StopBack),
        ];
        assert_eq!(script(text), Ok(steps.to_vec()));
        for bad in ["home", "x home", "5 sleep", "5"] {
            assert_eq!(script(bad), Err(bad.to_owned()));
        }
        assert_eq!(script("9 home\n5 home"), Err("5 home".to_owned()));
    }
}
