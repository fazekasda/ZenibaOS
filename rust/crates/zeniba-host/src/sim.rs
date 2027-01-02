//! An app with both of its programs on the computer, with the parts that the
//! badge runs them with: the supervisor, one [`Ipc`] behind a lock and the two
//! [`Owner`]s of the processes.
//!
//! It differs from the badge in these:
//!
//! - The two cores take turns on one clock and never run at once.
//! - Files answer at once.
//! - Buttons come from the start, not from the first picture of the app.
//! - An app that does not respond is paused at once.
//! - Orders and reports are carried out one inside the other, without queues.
//! - The arenas are not placed, so memory never runs short between apps.
//!
//! Time is virtual. It goes on by [`STEP_US`] each time an owner reads its
//! clock and jumps to the next deadline when all wait, so a run is fast and
//! the same on every computer. Each output line starts with the process that
//! wrote it, and lines of `system:` say what the supervisor did.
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
use zeniba_core::supervisor::{App, Cause, Order, Orders, Place, Starter, State, Supervisor};
use zeniba_core::turns;
use zeniba_core::{
    Ipc, MESSAGE, POOL, ProcessId, RequestValues, Slot, TOPIC_VALUE, TOPICS, Time, TopicValues,
    WakeSet,
};
use zeniba_py::{Answer, Files, Frame, Stat, Value};
use zeniba_pyapi::MODULES;
use zeniba_pyapi::app::{AppFiles, Found, Probe, Probed, ROOT};
use zeniba_pyapi::owner::{self, Did, Owner, Report, To};
use zeniba_pyapi::process::ProcessState;
use zeniba_pyapi::runner::{Platform, ProcessHost, Program, Runner};

use crate::files::DiskFiles;

/// A run that takes longer in virtual time is given up.
const LIMIT_MS: u64 = 60_000;
/// A notice is refused this long after the last one.
const NOTICE_MS: u64 = 10_000;
/// How long a notice waits for a page to close, as `zeniba-ui`.
const NOTICE_WAIT_MS: u64 = 60_000;
/// What passes between two readings of the clock of an owner, which takes it
/// for the time of a chunk of fuel.
const STEP_US: u64 = 100;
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

/// What the processes share with the system.
#[derive(Clone)]
struct World {
    ipc: Arc<Mutex<Ipc<'static>>>,
    /// Virtual µs since the start.
    now_us: Arc<AtomicU64>,
    log: Log,
    /// The time of the last notice that was shown.
    noticed: Arc<Mutex<Noticed>>,
    /// What calls of the modules have woken.
    woken: Arc<Mutex<WakeSet>>,
    /// A system page covers the screen, so notices wait.
    covered: Arc<AtomicBool>,
}

impl World {
    fn now_us(&self) -> u64 {
        self.now_us.load(Ordering::Relaxed)
    }

    fn now(&self) -> Time {
        Time(self.now_us() / 1000)
    }

    fn ipc<R>(&self, with: impl FnOnce(&mut Ipc<'static>) -> R) -> R {
        with(&mut self.ipc.lock().unwrap_or_else(PoisonError::into_inner))
    }
}

/// The clock of the owners. Reading it is what lets time pass.
struct Clock(World);

impl owner::Shared for Clock {
    fn clock_us(&mut self) -> u64 {
        self.0.now_us.fetch_add(STEP_US, Ordering::Relaxed) + STEP_US
    }

    fn others_wait(&mut self) -> bool {
        false
    }
}

/// The system of one process.
struct Machine {
    name: &'static str,
    world: World,
    files: AppFiles<Drive>,
    /// The folder of the app.
    app: String,
    /// A line that has no end yet.
    line: Vec<u8>,
}

impl Machine {
    fn end_line(&mut self) {
        let text = String::from_utf8_lossy(&self.line).into_owned();
        self.world.log.line(self.name, &text);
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
        let woken = self.world.woken.lock();
        let mut woken = woken.unwrap_or_else(PoisonError::into_inner);
        *woken = woken.union(wake);
    }

    fn ticks_us(&mut self) -> u64 {
        self.world.now_us()
    }

    fn unix_ns(&mut self) -> u64 {
        EPOCH_NS.saturating_add(self.world.now().0.saturating_mul(1_000_000))
    }

    fn ipc<R>(&mut self, with: impl FnOnce(&mut Ipc<'_>, Time) -> R) -> R {
        let now = self.world.now();
        self.world.ipc(|ipc| with(ipc, now))
    }

    fn files(&mut self) -> Option<&mut dyn Files> {
        Some(&mut self.files)
    }

    fn app_name(&self) -> &str {
        &self.app
    }

    fn notify(&mut self, title: &str, text: &str) -> bool {
        let now = self.world.now();
        let covered = self.world.covered.load(Ordering::Relaxed);
        let noticed = self.world.noticed.lock();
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
        self.world.log.line("system", &line);
        true
    }
}

/// When each background slot last had a notice accepted, and whether it had
/// to wait.
type Noticed = [Option<(Time, bool)>; 2];

/// What the system does with the screen. `draw` adds the frame that it keeps
/// for the foreground app, and the id of the process that draws.
#[derive(Default)]
struct Screen {
    /// The error page of a failed program is up.
    error_page: bool,
    /// The process that a system page covers.
    paused: Option<ProcessId>,
}

impl Screen {
    fn covers(&self, id: ProcessId) -> bool {
        self.paused == Some(id)
    }
}

/// The processes of one core.
type Core = Owner<'static, Machine, 2>;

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
    world: World,
    supervisor: Supervisor,
    screen: Screen,
    /// The owner of the foreground program, and that of the background ones.
    front: Core,
    back: Core,
    apps: PathBuf,
    /// The folder of each app and what it had. The number of an app is its
    /// place here, from 1.
    read: Vec<(String, Found)>,
}

impl Sim {
    /// Reads the folder and starts its programs. The error says why it is no
    /// app.
    pub fn new(folder: &Path) -> Result<Self, String> {
        let folder = folder.canonicalize().map_err(|e| e.to_string())?;
        let apps = folder.parent().ok_or("the folder has no parent")?;
        let name = folder.file_name().and_then(OsStr::to_str);
        let name = name.ok_or("the folder has no name")?;
        let found = probe(apps, name)?;
        let requests: &mut RequestValues = Box::leak(Box::new([[0; MESSAGE]; 16]));
        let topics: &mut TopicValues = Box::leak(Box::new([[0; TOPIC_VALUE]; TOPICS]));
        let world = World {
            ipc: Arc::new(Mutex::new(Ipc::new(requests, topics, leak(0, POOL)))),
            now_us: Arc::default(),
            log: Log::default(),
            noticed: Arc::default(),
            woken: Arc::new(Mutex::new(WakeSet::EMPTY)),
            covered: Arc::default(),
        };
        let mut sim = Self {
            world,
            supervisor: Supervisor::new(APPS_KB),
            screen: Screen::default(),
            front: Owner::new(),
            back: Owner::new(),
            apps: apps.to_owned(),
            read: vec![(name.to_owned(), found)],
        };
        sim.start(Place::Foreground, 1)?;
        if found.manifest.background.is_some() {
            sim.start(Place::Background, 1)?;
        }
        Ok(sim)
    }

    /// Starts the background program of a second app too, whose folder lies
    /// beside that of the first.
    pub fn behind(mut self, name: &str) -> Result<Self, String> {
        let found = probe(&self.apps, name)?;
        if found.manifest.background.is_none() {
            return Err("app.json names no background".to_owned());
        }
        self.read.push((name.to_owned(), found));
        let number = self.read.len() as u32;
        self.start(Place::Background, number)?;
        Ok(self)
    }

    fn start(&mut self, place: Place, number: u32) -> Result<(), String> {
        let now = self.world.now();
        let found = self.read.get(number as usize - 1).ok_or("no such app")?;
        let kb = found.1.memory_kb(place);
        let supervisor = &mut self.supervisor;
        let orders = self
            .world
            .ipc(|ipc| supervisor.start(ipc, place, App(number), kb, Starter::Wearer, now));
        let orders = orders.map_err(|refused| format!("refused: {refused:?}"))?;
        self.carry_out(orders);
        Ok(())
    }

    /// Runs until no process is left or nothing can happen any more.
    pub fn run(mut self, script: &[Step]) -> Run {
        let mut script: VecDeque<Step> = script.iter().copied().collect();
        // The error page stays after the last process, until HOME.
        while self.any_live() || (self.screen.error_page && !script.is_empty()) {
            let now = self.world.now();
            while script.front().is_some_and(|step| step.0 <= now.0) {
                if let Some((_, action)) = script.pop_front() {
                    self.act(action);
                }
            }
            let orders = self.supervisor.expire(now);
            self.carry_out(orders);
            let front = self.live(Slot::Foreground);
            let paused = front.is_some_and(|id| self.screen.covers(id));
            let covered = paused || self.screen.error_page;
            // What waited under a page goes up when it closes.
            if !covered && self.world.covered.load(Ordering::Relaxed) {
                let noticed = self.world.noticed.lock();
                let mut noticed = noticed.unwrap_or_else(PoisonError::into_inner);
                for (_, waits) in noticed.iter_mut().flatten() {
                    *waits = false;
                }
            }
            self.world.covered.store(covered, Ordering::Relaxed);
            // The next time at which something happens without a process.
            let deadlines = [
                self.world.ipc(|ipc| ipc.next_deadline()),
                self.supervisor.next_deadline(),
                script.front().map(|step| Time(step.0)),
            ];
            let wake_us = deadlines.into_iter().flatten().min().map(turns::micros);
            let (front, first) = self.turn(Slot::Foreground, wake_us);
            let (back, second) = self.turn(Slot::Background0, wake_us);
            if !self.any_live() && !self.screen.error_page {
                break;
            }
            if !front && !back {
                // Both rest, until the earlier of their times.
                let next = [wake_us, first, second].into_iter().flatten().min();
                let Some(next) = next else {
                    if self.any_live() {
                        let text = "nothing can happen any more";
                        self.world.log.line("system", text);
                    }
                    break;
                };
                self.world.now_us.fetch_max(next, Ordering::Relaxed);
            }
            if self.world.now().0 > LIMIT_MS {
                self.world.log.line("system", "given up, it takes too long");
                break;
            }
        }
        // A run that is given up leaves processes.
        for slot in SLOTS {
            if let Some(id) = self.live(slot) {
                self.last_words(id);
            }
        }
        let error = script
            .front()
            .map(|(at, _)| format!("the step at {at} ms comes after the end of the run"));
        Run {
            written: self.world.log.take(),
            error,
        }
    }

    /// What is left to say of a process that goes.
    fn last_words(&mut self, id: ProcessId) {
        let owner = self.owner(id.slot());
        let ran = owner.has_run(id);
        let Some(runner) = owner.runner(id) else {
            return;
        };
        if let Some(host) = runner.host()
            && !host.platform.line.is_empty()
        {
            host.platform.end_line();
        }
        if !ran {
            let text = format!("{} ran no instruction", name(id.slot()));
            self.world.log.line("system", &text);
        }
    }

    fn owner(&mut self, slot: Slot) -> &mut Core {
        match slot {
            Slot::Foreground => &mut self.front,
            _ => &mut self.back,
        }
    }

    /// The processes that `set` names get a slice again.
    fn wake(&mut self, set: WakeSet) {
        for slot in SLOTS {
            if set.contains(slot) {
                self.owner(slot).wake(slot);
            }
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
        let now = self.world.now();
        let slots: &[Slot] = match action {
            Action::Home
            | Action::Pause
            | Action::Press(_)
            | Action::Release(_)
            | Action::StopFront => &[Slot::Foreground],
            Action::StopBack => &[Slot::Background0, Slot::Background1],
        };
        // HOME also closes the error page of a program that has gone.
        let closes = action == Action::Home && self.screen.error_page;
        if !closes && !slots.iter().any(|&slot| self.live(slot).is_some()) {
            let text = format!("no program for {action:?} at {} ms", now.0);
            self.world.log.line("system", &text);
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
        if down && self.screen.covers(id) {
            return;
        }
        // A press without room for it is dropped, and its release with it.
        let woken = self.world.ipc(|ipc| ipc.events.button(id, button, down));
        self.wake(woken.unwrap_or(WakeSet::EMPTY));
    }

    /// Gives the owners what calls of the modules have woken.
    fn pass_wakes(&mut self) {
        let woken = self.world.woken.lock();
        let woken = core::mem::replace(
            &mut *woken.unwrap_or_else(PoisonError::into_inner),
            WakeSet::EMPTY,
        );
        self.wake(woken);
    }

    /// A turn of the owner of `slot`: `false` with its time when it rests.
    fn turn(&mut self, slot: Slot, wake_us: Option<u64>) -> (bool, Option<u64>) {
        // Each owner of the badge does this before its turn.
        let now = self.world.now();
        let woken = self.world.ipc(|ipc| ipc.expire(now));
        self.wake(woken);
        // Also what a report or an order has woken since the last turn.
        self.pass_wakes();
        let mut clock = Clock(self.world.clone());
        let did = self.owner(slot).turn(&mut clock, wake_us);
        self.pass_wakes();
        match did {
            Did::Ran(said) => {
                if let Some(said) = said {
                    self.report(said);
                }
                (true, None)
            }
            Did::Rest { until_us } => (false, until_us),
        }
    }

    fn report(&mut self, said: Report) {
        let now = self.world.now();
        let supervisor = &mut self.supervisor;
        let (orders, closed) = self
            .world
            .ipc(|ipc| owner::report(supervisor, ipc, said, now));
        if let Some(closed) = closed {
            self.wake(closed.wake);
        }
        if let Report::Dropped(id) = said
            && let Some(end) = self.supervisor.info(id.slot()).last
        {
            let text = format!("{} ended: {end:?}", name(id.slot()));
            self.world.log.line("system", &text);
        }
        self.carry_out(orders);
    }

    fn carry_out(&mut self, orders: Orders) {
        for order in orders.iter() {
            let core = match owner::to(order) {
                To::Screen => {
                    self.show(order);
                    continue;
                }
                To::Front => Slot::Foreground,
                To::Back => Slot::Background0,
            };
            match order {
                Order::Load {
                    process,
                    app,
                    arena_kb,
                } => {
                    self.load(process, app, arena_kb);
                    continue;
                }
                Order::Pause(id) => self.screen.paused = Some(id),
                Order::Resume(id) if self.screen.covers(id) => self.screen.paused = None,
                Order::Drop(id) => self.last_words(id),
                _ => {}
            }
            let mut clock = Clock(self.world.clone());
            if let Some(said) = self.owner(core).order(order, &mut clock) {
                self.report(said);
            }
        }
    }

    /// An order about the screen.
    fn show(&mut self, order: Order) {
        match order {
            Order::ShowError { cause, .. } => {
                self.screen.error_page = true;
                let text = format!("error page: {cause:?}");
                self.world.log.line("system", &text);
            }
            Order::NoticeFailed { cause, .. } => {
                let text = format!("notice: background failed: {cause:?}");
                self.world.log.line("system", &text);
            }
            // The page covers the screen, and no wearer answers it.
            Order::ShowNotResponding { process, .. } => {
                let text = format!("not responding: {}", name(process.slot()));
                self.world.log.line("system", &text);
                let orders = self.supervisor.pause(process);
                self.carry_out(orders.unwrap_or_default());
            }
            Order::NoticeGivenUp { .. } => {
                let text = "notice: the app is not started any more";
                self.world.log.line("system", text);
            }
            Order::WithdrawError => {
                self.screen.error_page = false;
                self.world.log.line("system", "error page closed");
            }
            _ => {}
        }
    }

    fn load(&mut self, id: ProcessId, app: App, arena_kb: u32) {
        let number = (app.0 as usize).wrapping_sub(1);
        let Some((folder, found)) = self.read.get(number).cloned() else {
            self.report(Report::Finished(id, Err(Cause::Broken)));
            return;
        };
        let file = match (id.slot(), &found.manifest.background) {
            (Slot::Foreground, _) | (_, None) => found.entry,
            (_, Some(file)) => file.as_str(),
        };
        let runner = files(&self.apps, &folder).ok().and_then(|files| {
            let machine = Machine {
                name: name(id.slot()),
                world: self.world.clone(),
                files,
                app: folder.clone(),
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
        // The supervisor gives a core no more processes than it holds.
        let taken = runner.is_some_and(|runner| self.owner(id.slot()).take(runner).is_ok());
        if !taken {
            self.report(Report::Finished(id, Err(Cause::NoArena)));
        }
    }
}

/// What the folder of an app has.
fn probe(apps: &Path, folder: &str) -> Result<Found, String> {
    let mut files = files(apps, folder)?;
    match Probe::new().step(&mut files, Time(0)) {
        Probed::Done(found) => found.map_err(|refused| refused.to_string()),
        Probed::Waits(_) => Err("the drive did not answer".to_owned()),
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

    /// The clock is that of the simulator alone.
    #[test]
    fn a_run_is_the_same_every_time() {
        let folder = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/apps/busy-front");
        let run = || Sim::new(&folder).map(|sim| sim.run(&[]).written);
        let first = run();
        assert!(first.as_ref().is_ok_and(|written| !written.is_empty()));
        assert_eq!(run(), first);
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
