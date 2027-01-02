//! The tasks around the processes: the supervisor, the owner of processes on
//! each core and the place of a job. `zeniba_pyapi::owner` has the rules.
//!
//! | Task | Core | Executor |
//! | --- | --- | --- |
//! | [`supervisor`] | 0 | Thread |
//! | [`front`], the foreground process and the REPL | 0 | Thread |
//! | [`back`], the background processes | 1 | Interrupt |
//! | [`job`] | 1 | Thread |
//! | [`drive::drive`](crate::drive::drive), the public volume | 0 | Thread |
//!
//! The boot check starts these tasks, and once with an app in each place. With
//! programs set by hand more has run in the emulator
//! (`zeniba-board/DESIGN.md`). No badge has run this.

use core::cell::RefCell;
use core::fmt::Write as _;
use core::mem::MaybeUninit;
use core::num::NonZeroU64;
use core::sync::atomic::{AtomicBool, AtomicU32, Ordering};

use embassy_futures::select::{Either, Either3, Either5, select, select3, select5};
use embassy_futures::yield_now;
use embassy_sync::blocking_mutex::Mutex;
use embassy_sync::blocking_mutex::raw::CriticalSectionRawMutex;
use embassy_sync::channel::Channel;
use embassy_sync::signal::Signal;
use embassy_time::{Duration, Instant, Timer};
use static_cell::{ConstStaticCell, StaticCell};
use zeniba_board::watchdog::{self, Party};
use zeniba_board::{fault, log};
use zeniba_core::arenas::{Arenas, Region};
use zeniba_core::input::{Action, Micros};
use zeniba_core::supervisor::{
    Answer, App, Cause, Order, Orders, Place, Refused, Starter, Supervisor,
};
use zeniba_core::turns;
use zeniba_core::{
    Ipc, MESSAGE, POOL, ProcessId, RequestValues, Slot, TOPIC_VALUE, TOPICS, Time, TopicValues,
    WakeSet,
};
use zeniba_py::{Files, Frame as PyFrame, Value};
use zeniba_pyapi::MODULES;
use zeniba_pyapi::app::{AppFiles, Found, Remote};
use zeniba_pyapi::owner::{self, Did, FrameOut, Owner, Report, Shared, To};
use zeniba_pyapi::runner::{Platform, ProcessHost, Program, Runner};
use zeniba_pyapi::whole::Whole;
use zeniba_ui::{
    Answer as Pressed, Command, Event, Frame, Input, Rank, Short, Source, SystemNotice, SystemPage,
    home_ends,
};

use crate::display::{COMMANDS, EVENTS, GATES, INPUT};
use crate::drive::{ASKS, FOUND, Looked, REPLIES};

/// Apps to start with the system, for a badge run: where, and the folder under
/// `rust-apps/` on the drive. In the background the program is the one that
/// `app.json` names there. The number of each app is the first place of its
/// folder here, from 1.
#[cfg(not(feature = "test-app"))]
pub const TEST_APPS: &[(Place, &str)] = &[];
#[cfg(feature = "test-app")]
pub const TEST_APPS: &[(Place, &str)] = &[
    (Place::Foreground, "boot-check"),
    (Place::Background, "boot-check"),
];
/// A job for a badge run, or `None`: a step of about 250 µs that says `true`
/// when the job is done. Core 1 gives it the rest of its time.
const TEST_JOB: Option<fn() -> bool> = None;

/// What the arenas of the apps may take together (the memory plan).
const APPS_KB: u32 = 4096;
/// The REPL's arena lies before them.
pub const ARENAS_BYTES: usize = (APPS_KB as usize + 512) * 1024;
/// Values of the stack and frames of one VM.
const STACK: usize = 512;
const FRAMES: usize = 32;
const SLOTS: usize = 4;
/// How long the system waits at most before it beats again.
const BEAT: Duration = Duration::from_millis(250);
const NOTICE_AFTER: Duration = Duration::from_secs(5);
/// Messages that the supervisor keeps for one task that has no room for them.
const OUTBOX: usize = 16;

/// The `Ipc` and the lock that both cores take, for a moment each.
pub type Lock = Mutex<CriticalSectionRawMutex, RefCell<&'static mut Ipc<'static>>>;

fn now() -> Time {
    Time(Instant::now().as_millis())
}

fn with_ipc<R>(lock: &Lock, with: impl FnOnce(&mut Ipc<'_>, Time) -> R) -> R {
    lock.lock(|ipc| with(&mut ipc.borrow_mut(), now()))
}

// --- Memory ---

// Apart from the lock and constant, so that it is never on a stack: it is larger
// than half of the stack of core 0.
static IPC: ConstStaticCell<Ipc<'static>> = ConstStaticCell::new(Ipc::empty());
static LOCK: StaticCell<Lock> = StaticCell::new();
static STACKS: ConstStaticCell<[[Value; STACK]; SLOTS]> =
    ConstStaticCell::new([[Value::NULL; STACK]; SLOTS]);
static VM_FRAMES: ConstStaticCell<[[PyFrame; FRAMES]; SLOTS]> =
    ConstStaticCell::new([[PyFrame::EMPTY; FRAMES]; SLOTS]);
// Apart from the hosts: its replies are large, and a host is built on a stack.
static REMOTES: ConstStaticCell<[Remote; SLOTS]> =
    ConstStaticCell::new([const { Remote::new() }; SLOTS]);
static HOSTS: ConstStaticCell<[MaybeUninit<ProcessHost<Badge>>; SLOTS]> =
    ConstStaticCell::new([const { MaybeUninit::uninit() }; SLOTS]);

/// The memory of the processes. One slot's part is used by one runner at a
/// time, which the supervisor's order of `Load` and `Drop` makes sure of.
#[derive(Clone, Copy)]
pub struct Memory {
    arenas: *mut u32,
    stacks: *mut [Value; STACK],
    frames: *mut [PyFrame; FRAMES],
    hosts: *mut MaybeUninit<ProcessHost<Badge>>,
    remotes: *mut Remote,
}

// SAFETY: the pointers are to memory for the processes alone, and each part of
// it is used by the one task that has the runner of its slot.
unsafe impl Send for Memory {}

/// Makes `Ipc` and the memory of the processes from `psram`, which is given up
/// for good. `None` if it is too small or not aligned. Once.
pub fn memory(psram: &'static mut [u8]) -> Option<(&'static Lock, Memory)> {
    let (requests, rest) = psram.split_at_mut_checked(size_of::<RequestValues>())?;
    let (topics, rest) = rest.split_at_mut_checked(size_of::<TopicValues>())?;
    let (pool, rest) = rest.split_at_mut_checked(POOL)?;
    let arenas = rest.get_mut(..ARENAS_BYTES)?;
    let requests = requests.as_chunks_mut::<MESSAGE>().0.try_into().ok()?;
    let topics: &mut [[u8; TOPIC_VALUE]; TOPICS] =
        topics.as_chunks_mut::<TOPIC_VALUE>().0.try_into().ok()?;
    let arenas: &mut [u32] = bytemuck::try_cast_slice_mut(arenas).ok()?;
    let ipc = IPC.take();
    ipc.lend(requests, topics, pool).ok()?;
    let ipc = LOCK.init(Mutex::new(RefCell::new(ipc)));
    let memory = Memory {
        arenas: arenas.as_mut_ptr(),
        stacks: STACKS.take().as_mut_ptr(),
        frames: VM_FRAMES.take().as_mut_ptr(),
        hosts: HOSTS.take().as_mut_ptr(),
        remotes: REMOTES.take().as_mut_ptr(),
    };
    Some((ipc, memory))
}

const fn index(slot: Slot) -> usize {
    match slot {
        Slot::Foreground => 0,
        Slot::Background0 => 1,
        Slot::Background1 => 2,
        Slot::Repl => 3,
    }
}

/// Makes the runner that `Order::Load` asks for, for the app of which `found`
/// says what its folder had.
///
/// # Safety
///
/// No runner of this slot, and none whose arena overlaps `region`, is alive.
/// `region` is a place that [`Arenas`] of [`APPS_KB`] gave.
unsafe fn load(
    memory: Memory,
    ipc: &'static Lock,
    process: ProcessId,
    app: App,
    region: Region,
    found: &Found,
) -> Result<Runner<'static, Badge>, Cause> {
    let number = (app.0 as usize).checked_sub(1).ok_or(Cause::Broken)?;
    let (_, folder) = TEST_APPS.get(number).ok_or(Cause::Broken)?;
    let path = match process.slot() {
        Slot::Foreground => Some(found.entry),
        Slot::Background0 | Slot::Background1 => {
            found.manifest.background.as_ref().map(|file| file.as_str())
        }
        Slot::Repl => None,
    };
    let path = path.ok_or(Cause::Broken)?;
    let at = index(process.slot());
    // SAFETY: `at` is below `SLOTS` and `region` is inside the arenas. Nothing
    // else refers to these parts, as the caller makes sure.
    let (arena, stack, frames, host) = unsafe {
        let words = region.offset_kb as usize * 256;
        let arena =
            core::slice::from_raw_parts_mut(memory.arenas.add(words), region.kb as usize * 256);
        let remote = &mut *memory.remotes.add(at);
        remote.clear();
        let files = AppFiles::new(remote, folder).map_err(|_| Cause::Broken)?;
        let badge = Badge {
            ipc,
            files,
            folder,
            slot: process.slot(),
            output: Whole::new(),
        };
        let host = (*memory.hosts.add(at)).write(ProcessHost::new(badge));
        (
            arena,
            &mut *memory.stacks.add(at),
            &mut *memory.frames.add(at),
            host,
        )
    };
    let program = Program::File(path);
    Runner::new(process, arena, stack, frames, host, &MODULES, program)
}

/// What a process reaches of the badge.
pub struct Badge {
    ipc: &'static Lock,
    /// The folder of the app. Its calls are carried to [`crate::drive`].
    files: AppFiles<&'static mut Remote>,
    folder: &'static str,
    slot: Slot,
    /// Of what the program writes.
    output: Whole,
}

/// Notices of background processes, for the supervisor to hand to the screen.
/// It has room for one of each slot, and the gates let no more be under way.
static NOTICES: Channel<CriticalSectionRawMutex, (Source, SystemNotice, Micros), 2> =
    Channel::new();

/// The error page of the foreground process that failed last, made by its
/// owner from the facts of the failure. The supervisor shows it if it is that
/// of the process it asks a page for.
static FAILED: Mutex<CriticalSectionRawMutex, RefCell<Option<(ProcessId, SystemPage)>>> =
    Mutex::new(RefCell::new(None));

/// The class that a failure has when no traceback says one.
fn class_of(cause: Cause) -> &'static str {
    match cause {
        Cause::ArenaFull => "MemoryError",
        _ => "Error",
    }
}

/// The page of a failure of which nothing is known but its cause.
fn bare_page(folder: &str, cause: Cause) -> SystemPage {
    SystemPage::error(folder, class_of(cause), "", "", 0)
}

/// Keeps the page of a foreground process that has just failed.
fn keep_page(owner: &mut Owner<'static, Badge, 2>, report: Report) {
    let Report::Finished(id, Err(cause)) = report else {
        return;
    };
    if id.slot() != Slot::Foreground {
        return;
    }
    let Some(runner) = owner.runner(id) else {
        return;
    };
    let Some(folder) = runner.host().map(|host| host.platform.folder) else {
        return;
    };
    let page = match runner.facts() {
        Some(failure) => SystemPage::error(
            folder,
            failure.class.as_str(),
            failure.message.as_str(),
            failure.file.as_str(),
            failure.line,
        ),
        None => bare_page(folder, cause),
    };
    FAILED.lock(|kept| *kept.borrow_mut() = Some((id, page)));
}

impl Platform for Badge {
    fn write(&mut self, bytes: &[u8]) {
        self.output.take(bytes, |text| log!("{}", text));
    }

    fn close_handle(&mut self, _: u16, _: NonZeroU64) {}

    fn ticks_us(&mut self) -> u64 {
        Instant::now().as_micros()
    }

    fn unix_ns(&mut self) -> u64 {
        0
    }

    fn files(&mut self) -> Option<&mut dyn Files> {
        Some(&mut self.files)
    }

    fn ipc<R>(&mut self, with: impl FnOnce(&mut Ipc<'_>, Time) -> R) -> R {
        with_ipc(self.ipc, with)
    }

    fn app_name(&self) -> &str {
        self.folder
    }

    fn notify(&mut self, title: &str, text: &str) -> bool {
        let Some((source, gate)) = source_of(self.slot).zip(GATES.get(gate_of(self.slot))) else {
            return false;
        };
        // The answer to the program is at once, so the limits are asked here.
        let Some(at) = gate.take(Micros(Instant::now().as_micros())) else {
            return false;
        };
        let mut words = Short::<64>::new("");
        let _ = write!(words, "{title}: {text}");
        let notice = SystemNotice::new(self.folder, words.as_str());
        let taken = NOTICES.try_send((source, notice, at)).is_ok();
        if !taken {
            gate.left();
        }
        taken
    }

    fn wake(&mut self, set: WakeSet) {
        wake(set);
    }
}

const fn source_of(slot: Slot) -> Option<Source> {
    match slot {
        Slot::Background0 => Some(Source::Background0),
        Slot::Background1 => Some(Source::Background1),
        Slot::Foreground | Slot::Repl => None,
    }
}

/// The place in [`GATES`] of a background slot.
const fn gate_of(slot: Slot) -> usize {
    match slot {
        Slot::Background1 => 1,
        _ => 0,
    }
}

// --- Between the tasks ---

/// What the supervisor tells an owner.
enum Message {
    Order(Order),
    Load(ProcessId, App, Region, Found),
    /// The frame, for a process that draws.
    Frame(ProcessId, Frame<'static>),
}

const FRONT: usize = 0;
const BACK: usize = 1;

/// The side whose owner has the process of `slot`.
pub const fn side(slot: Slot) -> usize {
    match slot {
        Slot::Foreground | Slot::Repl => FRONT,
        Slot::Background0 | Slot::Background1 => BACK,
    }
}
static ORDERS: [Channel<CriticalSectionRawMutex, Message, 4>; 2] = [const { Channel::new() }; 2];
static REPORTS: Channel<CriticalSectionRawMutex, Report, 4> = Channel::new();
/// What the owner of the foreground says about the frame. The owner never waits
/// for room here: it keeps what does not fit.
static HANDED: Channel<CriticalSectionRawMutex, FrameOut, 2> = Channel::new();
/// The slots whose processes something has happened for, and the signal of
/// that to their owner.
static WOKEN: [AtomicU32; 2] = [const { AtomicU32::new(0) }; 2];
static WAKE: [Signal<CriticalSectionRawMutex, ()>; 2] = [const { Signal::new() }; 2];

fn wake(set: WakeSet) {
    for slot in Slot::ALL {
        if set.contains(slot) {
            let side = side(slot);
            if let (Some(woken), Some(signal)) = (WOKEN.get(side), WAKE.get(side)) {
                woken.fetch_or(1 << index(slot), Ordering::Release);
                signal.signal(());
            }
        }
    }
}

// --- The owners ---

/// A job runs or waits for core 1.
static JOB_WAITS: AtomicBool = AtomicBool::new(false);
/// When core 1's thread executor last ran, in milliseconds.
static THREAD_RAN: AtomicU32 = AtomicU32::new(0);

/// Core 1's thread executor has run.
pub fn thread_ran() {
    THREAD_RAN.store(now().0 as u32, Ordering::Relaxed);
}

struct Task {
    side: usize,
}

impl Shared for Task {
    fn clock_us(&mut self) -> u64 {
        Instant::now().as_micros()
    }

    fn others_wait(&mut self) -> bool {
        // On core 1 the thread executor below gets nothing while processes are
        // busy, so it also gets its turn when it has not had one for a while.
        let silent = (now().0 as u32).wrapping_sub(THREAD_RAN.load(Ordering::Relaxed));
        self.side == BACK && (JOB_WAITS.load(Ordering::Relaxed) || silent >= 250)
    }
}

/// Runs the processes of one side for ever.
async fn own(ipc: &'static Lock, memory: Memory, side: usize, party: Party) -> ! {
    let mut owner: Owner<'static, Badge, 2> = Owner::new();
    let mut task = Task { side };
    let (Some(orders), Some(woken), Some(signal), Some(replies)) = (
        ORDERS.get(side),
        WOKEN.get(side),
        WAKE.get(side),
        REPLIES.get(side),
    ) else {
        core::future::pending().await
    };
    loop {
        watchdog::beat(party);
        while let Ok(message) = orders.try_receive() {
            let report = match message {
                Message::Order(order) => owner.order(order, &mut task),
                Message::Load(process, app, region, found) => {
                    // SAFETY: the supervisor sends `Load` for a slot only after
                    // the drop of its last process, and places the arena where
                    // no live one lies.
                    match unsafe { load(memory, ipc, process, app, region, &found) } {
                        Ok(runner) => owner
                            .take(runner)
                            .err()
                            .map(|_| Report::Finished(process, Err(Cause::NoArena))),
                        Err(cause) => Some(Report::Finished(process, Err(cause))),
                    }
                }
                Message::Frame(process, frame) => {
                    if let Err(frame) = owner.give_frame(process, frame) {
                        owner.frame_unsent(FrameOut::Free(frame));
                    }
                    None
                }
            };
            if let Some(report) = report {
                REPORTS.send(report).await;
            }
        }
        while let Ok((process, operation, reply)) = replies.try_receive() {
            // A process that has gone meanwhile has no one to tell.
            let expected = owner
                .runner(process)
                .and_then(Runner::host)
                .is_some_and(|host| host.platform.files.drive.reply(operation, reply));
            if expected {
                owner.deliver(process, operation, Value::NONE, now());
            }
        }
        let left = send_asks(&mut owner);
        let kept = pass_frame(&mut owner);
        // The timers and requests of both sides, as either can be due. The other
        // owner may have seen to them already. One that the other core sets while
        // this one sleeps is not missed: its owner rests until it.
        let (set, deadline) = with_ipc(ipc, |ipc, now| {
            let set = ipc.expire(now);
            (set, ipc.next_deadline())
        });
        wake(set);
        let slots = woken.swap(0, Ordering::Acquire);
        for slot in Slot::ALL {
            if slots & (1 << index(slot)) != 0 {
                owner.wake(slot);
            }
        }
        match owner.turn(&mut task, deadline.map(turns::micros)) {
            Did::Ran(report) => {
                if let Some(report) = report {
                    // Before the report: the supervisor asks for the page
                    // because of it.
                    keep_page(&mut owner, report);
                    REPORTS.send(report).await;
                }
                // On core 0 the other tasks run now. On core 1 this changes
                // nothing for the level below, which waits for a rest.
                yield_now().await;
            }
            // A wake-up or an order that has come since the reads above is
            // still pending, and ends the sleep at once.
            Did::Rest { until_us } => {
                let beat = Instant::now() + BEAT;
                let until = until_us.map_or(beat, |at| Instant::from_micros(at).min(beat));
                let asks = async {
                    match left {
                        true => core::future::poll_fn(|cx| ASKS.poll_ready_to_send(cx)).await,
                        false => core::future::pending().await,
                    }
                };
                let handed = async {
                    match kept {
                        true => core::future::poll_fn(|cx| HANDED.poll_ready_to_send(cx)).await,
                        false => core::future::pending().await,
                    }
                };
                let room = async {
                    select(asks, handed).await;
                };
                if let Either5::First(()) = select5(
                    orders.ready_to_receive(),
                    signal.wait(),
                    replies.ready_to_receive(),
                    room,
                    Timer::at(until),
                )
                .await
                {}
            }
        }
    }
}

/// Tells the supervisor what is to be said about the frame. `true` when
/// something is left for want of room.
fn pass_frame(owner: &mut Owner<'static, Badge, 2>) -> bool {
    while let Some(out) = owner.frame_out() {
        if let Err(embassy_sync::channel::TrySendError::Full(out)) = HANDED.try_send(out) {
            owner.frame_unsent(out);
            return true;
        }
    }
    false
}

/// Sends the file requests that the processes have made to the drive. `true`
/// when one may be left for want of room.
fn send_asks(owner: &mut Owner<'static, Badge, 2>) -> bool {
    for runner in owner.runners() {
        let process = runner.id();
        // A call that the program has given up must not take a place, and its
        // reply is for nobody.
        let Some(host) = runner.host() else {
            continue;
        };
        let calls = host.platform.files.drive.operations();
        let given_up = calls.map(|call| call.filter(|&call| !runner.expects(call)));
        let Some(host) = runner.host() else {
            continue;
        };
        let remote = &mut host.platform.files.drive;
        for operation in given_up.into_iter().flatten() {
            remote.forget(operation);
        }
        loop {
            if ASKS.is_full() {
                return true;
            }
            let Some((operation, ask)) = remote.take() else {
                break;
            };
            // The other core can have taken the room.
            if ASKS.try_send((process, operation, ask)).is_err() {
                remote.keep(operation);
                return true;
            }
        }
    }
    false
}

#[embassy_executor::task]
pub async fn front(ipc: &'static Lock, memory: Memory) {
    own(ipc, memory, FRONT, Party::Shell).await
}

#[embassy_executor::task]
pub async fn back(ipc: &'static Lock, memory: Memory) {
    own(ipc, memory, BACK, Party::Background).await
}

/// The place of a library job, on core 1 below the background processes. It
/// says what share of the time the job had.
#[embassy_executor::task]
pub async fn job() {
    let Some(step) = TEST_JOB else {
        return;
    };
    JOB_WAITS.store(true, Ordering::Relaxed);
    let start = Instant::now();
    let mut worked = Duration::from_ticks(0);
    loop {
        let before = Instant::now();
        let done = step();
        worked += before.elapsed();
        thread_ran();
        watchdog::beat(Party::Core1);
        if done {
            break;
        }
        yield_now().await;
    }
    JOB_WAITS.store(false, Ordering::Relaxed);
    // The time of a step counts what interrupted it, so the share reads high.
    log!(
        "job: {} us in steps, interrupted time included, of {} us",
        worked.as_micros(),
        start.elapsed().as_micros()
    );
}

// --- The supervisor ---

/// Messages that wait for room in a channel, oldest first. The supervisor must
/// not wait for one task while another waits for it. None is lost or passes
/// another: a task that takes nothing for `N` messages is stuck, and the restart
/// ends that. It leaves a record, and the restart counts as a failed start.
struct Outbox<T, const N: usize>([Option<T>; N]);

impl<T, const N: usize> Outbox<T, N> {
    const fn new() -> Self {
        Self([const { None }; N])
    }

    fn push(&mut self, item: T) {
        match self.0.iter_mut().find(|entry| entry.is_none()) {
            Some(free) => *free = Some(item),
            None => {
                log!("system: an outbox is full, restarting");
                fault::stuck("an outbox of the system is full")
            }
        }
    }

    fn waits(&self) -> bool {
        self.0.first().is_some_and(Option::is_some)
    }

    fn send<const C: usize>(&mut self, channel: &Channel<CriticalSectionRawMutex, T, C>) {
        while let Some(item) = self.0.first_mut().and_then(Option::take) {
            if let Err(embassy_sync::channel::TrySendError::Full(item)) = channel.try_send(item) {
                if let Some(first) = self.0.first_mut() {
                    *first = Some(item);
                }
                return;
            }
            self.0.rotate_left(1);
        }
    }
}

/// Completes when the channel of one of the waiting outboxes has room.
async fn room(waits: [bool; 3]) {
    let [front, back, screen] = waits;
    let orders = |waits: bool, side: usize| async move {
        match ORDERS.get(side) {
            Some(channel) if waits => {
                core::future::poll_fn(|cx| channel.poll_ready_to_send(cx)).await
            }
            _ => core::future::pending().await,
        }
    };
    let commands = async {
        if !screen {
            core::future::pending::<()>().await;
        }
        core::future::poll_fn(|cx| COMMANDS.poll_ready_to_send(cx)).await;
    };
    if let Either3::First(()) = select3(orders(front, FRONT), orders(back, BACK), commands).await {}
}

/// The folder of the app with this number.
fn folder_of(app: App) -> &'static str {
    let number = (app.0 as usize).checked_sub(1);
    number
        .and_then(|at| TEST_APPS.get(at))
        .map_or("app", |(_, folder)| folder)
}

/// Whether two names are one folder of the drive, which ignores case. Only
/// that of ASCII letters is ignored here: the drive keeps apart some names that
/// the full rules of Unicode would join, and the names of [`TEST_APPS`] are
/// ASCII.
fn same_folder(one: &str, other: &str) -> bool {
    one.eq_ignore_ascii_case(other)
}

struct System {
    supervisor: Supervisor,
    arenas: Arenas,
    ipc: Option<&'static Lock>,
    front: Outbox<Message, OUTBOX>,
    back: Outbox<Message, OUTBOX>,
    screen: Outbox<Command<'static>, OUTBOX>,
    /// The frame, while no process and no page has it.
    frame: Option<Frame<'static>>,
    foreground: Option<ProcessId>,
    /// The last process that was put in front, also after its end.
    last: Option<ProcessId>,
    /// The process in front that has not been lent the frame yet.
    unshown: Option<ProcessId>,
    /// The process in front that has called `draw.frame`: the frame is its
    /// own whenever the display does not need it.
    draws: Option<ProcessId>,
    /// The process that the display has stopped.
    paused: Option<ProcessId>,
    /// What the folder of each app had, for its starts.
    found: [Option<Found>; TEST_APPS.len()],
}

impl System {
    /// Starts the app of [`TEST_APPS`] whose folder the drive task has read.
    fn start(&mut self, (number, found): Looked) {
        let number = usize::from(number);
        let (Some(lock), Some((place, folder))) = (self.ipc, TEST_APPS.get(number)) else {
            return;
        };
        let found = match found {
            Ok(found) if *place == Place::Background && found.manifest.background.is_none() => {
                log!("system: app {}: app.json names no background", folder);
                return;
            }
            Ok(found) => found,
            Err(refused) => {
                log!("system: app {}: {}", folder, refused);
                return;
            }
        };
        // One number for each folder, so that its failures have one history
        // wherever it runs.
        let number = TEST_APPS
            .iter()
            .position(|(_, other)| same_folder(other, folder))
            .unwrap_or(number);
        if let Some(kept) = self.found.get_mut(number) {
            *kept = Some(found);
        }
        let app = App(number as u32 + 1);
        let kb = found.memory_kb(*place);
        let started = with_ipc(lock, |ipc, now| {
            self.supervisor
                .start(ipc, *place, app, kb, Starter::System, now)
        });
        match started {
            Ok(orders) => self.carry(orders),
            Err(refused) => log!("system: app {} refused: {:?}", folder, refused),
        }
    }

    fn carry(&mut self, orders: Orders) {
        for order in orders.iter() {
            match order {
                Order::Load {
                    process,
                    app,
                    arena_kb,
                } => {
                    let number = (app.0 as usize).wrapping_sub(1);
                    let Some(found) = self.found.get(number).copied().flatten() else {
                        self.tell(Report::Finished(process, Err(Cause::Broken)));
                        continue;
                    };
                    match self.arenas.place(process.slot(), arena_kb) {
                        Ok(region) => {
                            if process.slot() == Slot::Foreground {
                                self.foreground = Some(process);
                                self.last = Some(process);
                                self.screen.push(Command::Start(process));
                                // No input reaches an app before a picture
                                // of it is on the panel.
                                self.unshown = Some(process);
                                self.lend(process);
                            }
                            self.send(order, Message::Load(process, app, region, found));
                        }
                        Err(unplaced) => {
                            log!("system: no place for an arena: {:?}", unplaced);
                            self.tell(Report::Finished(process, Err(Cause::NoArena)));
                        }
                    }
                }
                Order::Drop(id) => {
                    self.draws.take_if(|of| *of == id);
                    self.paused.take_if(|of| *of == id);
                    if self.foreground == Some(id) {
                        self.screen.push(Command::End(id));
                        self.foreground = None;
                    }
                    self.send(order, Message::Order(order));
                }
                Order::Pause(_) | Order::Resume(_) | Order::Exit(..) => {
                    self.send(order, Message::Order(order));
                }
                Order::ShowError {
                    serial,
                    process,
                    app,
                    cause,
                } => {
                    // A process that never ran has no traceback.
                    let kept = FAILED.lock(|kept| {
                        kept.borrow_mut()
                            .take_if(|(of, _)| *of == process)
                            .map(|(_, page)| page)
                    });
                    let page = kept.unwrap_or_else(|| bare_page(folder_of(app), cause));
                    log!("system: error page of {}", folder_of(app));
                    self.screen.push(Command::Show(page, serial));
                }
                Order::ShowNotResponding { serial, app, .. } => {
                    let page = SystemPage::not_responding(folder_of(app));
                    self.screen.push(Command::Show(page, serial));
                }
                Order::WithdrawError => self.screen.push(Command::Withdraw(Rank::Error)),
                Order::WithdrawNotResponding => {
                    self.screen.push(Command::Withdraw(Rank::NotResponding));
                }
                Order::NoticeFailed { .. } => self.notice("An app in the background failed."),
                Order::NoticeGivenUp { .. } => self.notice("An app is not started any more."),
            }
        }
    }

    fn send(&mut self, order: Order, message: Message) {
        match owner::to(order) {
            To::Front => self.front.push(message),
            To::Back => self.back.push(message),
            To::Screen => {}
        }
    }

    fn notice(&mut self, words: &str) {
        let notice = SystemNotice::new("System", words);
        let at = Micros(Instant::now().as_micros());
        self.screen
            .push(Command::Notify(Source::System, notice, at));
    }

    fn tell(&mut self, report: Report) {
        let Some(lock) = self.ipc else {
            return;
        };
        if let Report::Dropped(id) = report {
            // Its runner is gone, so its arena is free.
            self.arenas.release(id.slot());
        }
        let (orders, closed) = with_ipc(lock, |ipc, now| {
            owner::report(&mut self.supervisor, ipc, report, now)
        });
        // Nothing here holds what a result of an operation refers to.
        if let Some(closed) = closed {
            wake(closed.wake);
        }
        self.carry(orders);
    }

    fn lend(&mut self, id: ProcessId) {
        if let Some(mut frame) = self.frame.take() {
            if self.unshown.take_if(|unshown| *unshown == id).is_some() {
                frame.reset();
            }
            self.screen.push(Command::Lend(id, frame));
        }
    }

    /// Lends a frame that has come back to the app in front, if it has had
    /// none yet.
    fn lend_unshown(&mut self) {
        if let Some(id) = self.unshown
            && self.foreground == Some(id)
        {
            self.lend(id);
        }
    }

    /// Puts a frame that has come back where it is wanted: to the display for
    /// the first picture of a new app or for a page, else to the process that
    /// draws.
    fn place(&mut self) {
        self.lend_unshown();
        let Some(id) = self.foreground else {
            return;
        };
        if self.paused == Some(id) {
            self.lend(id);
        } else if self.draws == Some(id)
            && let Some(frame) = self.frame.take()
        {
            self.front.push(Message::Frame(id, frame));
        }
    }

    fn handed(&mut self, out: FrameOut) {
        match out {
            FrameOut::Want(id) => {
                if self.foreground == Some(id) {
                    self.draws = Some(id);
                }
            }
            // The display hands it back if `id` is not in front any more.
            FrameOut::Lend(id, frame) => self.screen.push(Command::Lend(id, frame)),
            FrameOut::Free(frame) => self.frame = Some(frame),
        }
        self.place();
    }

    /// An input of the buttons. One for a process that is gone or no longer in
    /// front is dropped.
    fn input(&mut self, input: Input) {
        // The boot check reads these lines.
        match input {
            Input::App(process, button, action) => {
                log!("input: App({:?}, {:?})", button, action);
                let down = match action {
                    Action::Press => true,
                    Action::Release => false,
                    Action::Repeat => return,
                };
                let Some(lock) = self.ipc else {
                    return;
                };
                if self.foreground != Some(process) {
                    return;
                }
                // A full queue loses the press, and with it the release.
                let woken = with_ipc(lock, |ipc, _| {
                    ipc.events.button(process, button as u32, down)
                });
                if let Ok(woken) = woken {
                    wake(woken);
                }
            }
            Input::Home(process, action) => {
                log!("input: Home({:?})", action);
                if action == Action::Press && home_ends(process, self.foreground, self.last) {
                    let orders = self.supervisor.home(now());
                    self.carry(orders);
                }
            }
            // These come as events.
            Input::Answer(..) => {}
        }
    }

    fn event(&mut self, event: Event<'static>) {
        match event {
            Event::Pause(id) => {
                let orders = self.supervisor.pause(id).unwrap_or_default();
                self.carry(orders);
                // One that does not have the frame lends nothing, so it goes
                // from here at once. The owner takes it from one that has it.
                self.paused = Some(id);
                self.lend(id);
            }
            Event::Resume(id, frame) => {
                self.frame = Some(frame);
                self.paused = None;
                // Before the order to go on, on the same queue.
                self.place();
                let orders = self.supervisor.resume(id, now()).unwrap_or_default();
                self.carry(orders);
                self.lend_unshown();
            }
            Event::Returned(frame) => {
                self.frame = Some(frame);
                self.place();
            }
            Event::Notified(source, result) => {
                log!("notice of {:?}: {:?}", source, result);
                // A refused one will not be seen to leave the waiting ones.
                let slot = [Slot::Background0, Slot::Background1]
                    .into_iter()
                    .find(|&slot| source_of(slot) == Some(source));
                if result.is_err()
                    && let Some(gate) = slot.and_then(|slot| GATES.get(gate_of(slot)))
                {
                    gate.left();
                }
            }
            Event::Answered(rank, serial, pressed) => {
                log!("page {:?} answered: {:?}", rank, pressed);
                if rank != Rank::Fault {
                    self.answer(serial, pressed);
                }
            }
            Event::ShowRefused(rank) => log!("page {:?} refused", rank),
            Event::StartRefused(id) => log!("start of {:?} refused", id),
        }
    }

    /// The wearer answered the page with this serial. An old one does nothing.
    fn answer(&mut self, serial: u32, pressed: Pressed) {
        let answer = match pressed {
            Pressed::Restart => Answer::Restart,
            Pressed::Close => Answer::Close,
            Pressed::Wait => Answer::Wait,
            Pressed::Stop => Answer::Stop,
            Pressed::Continue => return,
        };
        let Some(lock) = self.ipc else {
            return;
        };
        let answered = with_ipc(lock, |ipc, now| {
            self.supervisor.answer(ipc, serial, answer, now)
        });
        match answered {
            Ok(orders) => self.carry(orders),
            Err(refused) => {
                log!("system: answer refused: {:?}", refused);
                // The page is closed already, so the reason needs a notice.
                match refused {
                    Refused::Memory { .. } => self.notice("Not restarted: not enough memory."),
                    Refused::Busy | Refused::Failures | Refused::Invalid => {
                        self.notice("The app was not restarted.");
                    }
                    Refused::Stale => {}
                }
            }
        }
    }
}

/// The owner of the supervisor. It starts the apps that the drive task reports,
/// takes the reports of the owners and talks to the display.
#[embassy_executor::task]
pub async fn supervisor(ipc: Option<&'static Lock>, frame: Option<Frame<'static>>) {
    let mut system = System {
        supervisor: Supervisor::new(APPS_KB),
        arenas: Arenas::new(APPS_KB),
        ipc,
        front: Outbox::new(),
        back: Outbox::new(),
        screen: Outbox::new(),
        frame,
        foreground: None,
        last: None,
        unshown: None,
        draws: None,
        paused: None,
        found: [None; TEST_APPS.len()],
    };
    let mut notice = Some(Instant::now() + NOTICE_AFTER);
    loop {
        if let Some(channel) = ORDERS.get(FRONT) {
            system.front.send(channel);
        }
        if let Some(channel) = ORDERS.get(BACK) {
            system.back.send(channel);
        }
        system.screen.send(&COMMANDS);
        let waits = [
            system.front.waits(),
            system.back.waits(),
            system.screen.waits(),
        ];
        let deadline = system
            .supervisor
            .next_deadline()
            .map(|at| Instant::from_millis(at.0));
        let due = async {
            match [deadline, notice].into_iter().flatten().min() {
                Some(at) => Timer::at(at).await,
                None => core::future::pending().await,
            }
        };
        let tasks = select5(
            REPORTS.receive(),
            EVENTS.receive(),
            INPUT.receive(),
            due,
            room(waits),
        );
        let others = select3(FOUND.receive(), NOTICES.receive(), HANDED.receive());
        match select(tasks, others).await {
            Either::First(Either5::First(report)) => system.tell(report),
            Either::First(Either5::Second(event)) => system.event(event),
            Either::First(Either5::Third(input)) => system.input(input),
            Either::First(Either5::Fourth(())) => {
                if notice.is_some_and(|at| at <= Instant::now()) {
                    notice = None;
                    system.notice("This is a test notice.");
                }
            }
            Either::First(Either5::Fifth(())) => {}
            Either::Second(Either3::First(found)) => system.start(found),
            Either::Second(Either3::Second((source, notice, at))) => {
                system.screen.push(Command::Notify(source, notice, at));
            }
            Either::Second(Either3::Third(out)) => system.handed(out),
        }
        // After every wake: reports that keep coming must not hold off a
        // deadline. Nothing else ends a process that an owner has stopped.
        let orders = system.supervisor.expire(now());
        system.carry(orders);
    }
}
