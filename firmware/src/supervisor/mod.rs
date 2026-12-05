// SPDX-License-Identifier: Apache-2.0
//! Device-independent process supervisor.
//!
//! The supervisor owns the foreground and worker slot reservations, instance
//! generations, worker ownership, the latched Home request and the ordering of
//! launch, event and stop messages sent to the C runtime adapter. It does not
//! touch hardware, allocate or call guest code. A board integration drives it
//! by polling [`Supervisor::next_command`] for each slot, handing the command to
//! that slot's dispatcher and feeding the dispatcher's reply back through
//! [`Supervisor::acknowledge`]. The lifecycle contract is described in
//! `docs/supervisor.md`.

pub mod abi;
mod ring;

#[cfg(test)]
mod tests;

use ring::Ring;

/// Events that can wait for one instance while its dispatcher is busy.
pub const EVENT_QUEUE_DEPTH: usize = 8;
/// Lifecycle notices kept for the shell before older ones must be drained.
pub const NOTICE_QUEUE_DEPTH: usize = 8;

/// One of the two process slots. Each slot has its own dispatcher.
#[repr(u8)]
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Slot {
    /// Core 0 dispatcher: the launcher, shell tools and foreground apps.
    Foreground = 0,
    /// Core 1 dispatcher: the optional background worker.
    Worker = 1,
}

impl Slot {
    pub const ALL: [Slot; 2] = [Slot::Foreground, Slot::Worker];

    const fn index(self) -> usize {
        self as usize
    }

    pub const fn from_raw(raw: u8) -> Option<Self> {
        match raw {
            0 => Some(Slot::Foreground),
            1 => Some(Slot::Worker),
            _ => None,
        }
    }
}

/// Identifies one process instance. A slot issues a new generation for every
/// reservation, so an ID never matches the instance that later reuses its slot.
/// Generation 0 is never issued.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct InstanceId {
    pub slot: Slot,
    pub generation: u32,
}

/// Opaque reference to a package entry point, chosen by the loader.
#[repr(transparent)]
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct AppRef(pub u32);

/// An app event. The supervisor queues and orders events without
/// interpreting them. Native completions put their operation ID in `arg`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Event {
    pub kind: u16,
    pub arg: u32,
}

/// Who asks for a lifecycle change.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Requester {
    /// The wearer, the boot sequence or a firmware shell tool.
    System,
    /// A guest instance, identified by the dispatcher that runs its callback.
    Instance(InstanceId),
}

/// Work for a slot's dispatcher. A slot has at most one command outstanding.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Command {
    /// Create the instance's execution context and run its `start` callback.
    Launch { instance: InstanceId, app: AppRef },
    /// Run the instance's `on_event` callback.
    Event { instance: InstanceId, event: Event },
    /// Cancel the instance's timers and transfers, release its roots and
    /// registrations, and detach late native completions.
    Stop { instance: InstanceId },
}

impl Command {
    pub const fn instance(self) -> InstanceId {
        match self {
            Command::Launch { instance, .. }
            | Command::Event { instance, .. }
            | Command::Stop { instance } => instance,
        }
    }
}

/// How a callback returned to the adapter.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Outcome {
    /// The callback returned normally. The instance keeps running.
    Continue,
    /// The guest asked to exit.
    Exit,
    /// The callback raised. The adapter caught the exception and reports a
    /// bounded error code.
    Raised(u32),
}

/// A dispatcher's reply to the command it was given.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Ack {
    Launched {
        instance: InstanceId,
        outcome: Outcome,
    },
    Handled {
        instance: InstanceId,
        outcome: Outcome,
    },
    Stopped {
        instance: InstanceId,
    },
}

impl Ack {
    pub const fn instance(self) -> InstanceId {
        match self {
            Ack::Launched { instance, .. }
            | Ack::Handled { instance, .. }
            | Ack::Stopped { instance } => instance,
        }
    }

    const fn kind(self) -> CommandKind {
        match self {
            Ack::Launched { .. } => CommandKind::Launch,
            Ack::Handled { .. } => CommandKind::Event,
            Ack::Stopped { .. } => CommandKind::Stop,
        }
    }
}

/// Why an instance stopped. The first reason recorded is kept.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum StopReason {
    /// The wearer, OS or shell stopped it.
    Requested,
    /// The worker's owner stopped it.
    StoppedByOwner,
    /// Its owner stopped, so the supervisor stopped the owned worker.
    OwnerStopped,
    /// A new foreground app replaced it.
    Replaced,
    /// The guest exited.
    Exited,
    /// The `start` callback raised.
    StartFailed(u32),
    /// An event callback raised.
    Raised(u32),
}

/// Lifecycle changes for the shell and process manager.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Notice {
    /// The `start` callback returned normally.
    Started(InstanceId),
    /// The dispatcher acknowledged teardown and the slot is free.
    Stopped {
        instance: InstanceId,
        reason: StopReason,
    },
}

/// Home took effect: the foreground is between callbacks and holds further
/// app events until the shell resumes or replaces it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct HomeRequest {
    pub foreground: Option<InstanceId>,
}

/// Result of a foreground launch request.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ForegroundLaunch {
    /// The slot was free and is now reserved for this instance.
    Started(InstanceId),
    /// The current foreground is stopping. The app launches after its
    /// dispatcher acknowledges the stop.
    Queued,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SpawnError {
    /// The worker slot is reserved, including while a worker is stopping.
    Busy,
    /// The requester may not spawn a worker.
    Denied,
    /// The requesting instance is no longer live.
    Stale,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum StopError {
    /// The target instance no longer occupies its slot.
    Stale,
    /// The requester has no stop right over the target.
    Denied,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PostError {
    /// The target generation no longer occupies its slot. The service should
    /// release the operation's resources and drop the event.
    Stale,
    /// The target is tearing down and accepts no new work.
    Stopping,
    /// The target's event queue is full.
    Full,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AckError {
    /// The acknowledged instance does not occupy its slot.
    Stale,
    /// The acknowledgement does not answer the slot's outstanding command.
    Unexpected,
    /// A raw acknowledgement from C failed validation.
    Malformed(abi::AbiError),
}

/// Lifecycle phase reported to the process manager.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase {
    /// Reserved; `start` has not yet returned.
    Starting,
    Running,
    /// Running, but Home holds its events until the shell resumes it.
    Held,
    /// Teardown requested; the slot frees when the dispatcher acknowledges.
    Stopping,
}

/// A snapshot of one slot's occupant.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct InstanceInfo {
    pub id: InstanceId,
    pub app: AppRef,
    /// The foreground instance that spawned this worker, if any.
    pub owner: Option<InstanceId>,
    pub phase: Phase,
    pub queued_events: usize,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum CommandKind {
    Launch,
    Event,
    Stop,
}

#[derive(Clone, Copy, Debug)]
struct Instance {
    id: InstanceId,
    app: AppRef,
    owner: Option<InstanceId>,
    /// The Launch command has been handed to the dispatcher.
    launched: bool,
    /// The `start` callback returned normally.
    started: bool,
    in_flight: Option<CommandKind>,
    stopping: Option<StopReason>,
    held: bool,
    events: Ring<Event, EVENT_QUEUE_DEPTH>,
}

impl Instance {
    fn is_live(&self) -> bool {
        self.stopping.is_none()
    }
}

#[derive(Clone, Copy, Debug)]
struct SlotState {
    /// Last generation issued for this slot.
    generation: u32,
    occupant: Option<Instance>,
    /// Foreground app to launch once the current occupant has stopped.
    queued: Option<AppRef>,
}

impl SlotState {
    const fn new() -> Self {
        Self {
            generation: 0,
            occupant: None,
            queued: None,
        }
    }
}

/// Lifecycle state for the foreground and worker slots.
///
/// All methods run on one core. Each call completes a whole transition, so a
/// reservation is atomic with respect to every other request.
#[derive(Clone, Debug)]
pub struct Supervisor {
    slots: [SlotState; 2],
    home_latched: bool,
    home_ready: Option<HomeRequest>,
    notices: Ring<Notice, NOTICE_QUEUE_DEPTH>,
    notices_dropped: u32,
}

impl Default for Supervisor {
    fn default() -> Self {
        Self::new()
    }
}

impl Supervisor {
    pub const fn new() -> Self {
        Self {
            slots: [SlotState::new(), SlotState::new()],
            home_latched: false,
            home_ready: None,
            notices: Ring::new(),
            notices_dropped: 0,
        }
    }

    /// Launches a foreground app. Only the system may do this. If a
    /// foreground instance exists it is stopped with [`StopReason::Replaced`]
    /// and the new app waits for that stop to complete. A later request
    /// replaces a queued one.
    pub fn launch_foreground(&mut self, app: AppRef) -> ForegroundLaunch {
        let Some(current) = self.occupant(Slot::Foreground).map(|i| i.id) else {
            return ForegroundLaunch::Started(self.reserve(Slot::Foreground, app, None));
        };
        self.slots[Slot::Foreground.index()].queued = Some(app);
        self.request_stop(current, StopReason::Replaced);
        self.settle();
        match self.occupant(Slot::Foreground) {
            Some(next) if next.id != current => ForegroundLaunch::Started(next.id),
            _ => ForegroundLaunch::Queued,
        }
    }

    /// Reserves the worker slot. A system request starts an independent
    /// worker. A request from the live foreground instance makes that instance
    /// the worker's owner. An occupied or stopping slot returns
    /// [`SpawnError::Busy`] and leaves the current worker untouched.
    pub fn spawn_worker(
        &mut self,
        requester: Requester,
        app: AppRef,
    ) -> Result<InstanceId, SpawnError> {
        let owner = match requester {
            Requester::System => None,
            Requester::Instance(id) if id.slot != Slot::Foreground => {
                return Err(SpawnError::Denied);
            }
            Requester::Instance(id) => {
                if !self.is_live(id) {
                    return Err(SpawnError::Stale);
                }
                Some(id)
            }
        };
        if self.occupant(Slot::Worker).is_some() {
            return Err(SpawnError::Busy);
        }
        Ok(self.reserve(Slot::Worker, app, owner))
    }

    /// Requests teardown of `target`. The system may stop any instance. An
    /// instance may stop itself or a worker it owns. Stopping a foreground
    /// instance also stops the worker it owns. Repeating a stop is harmless.
    pub fn stop(&mut self, requester: Requester, target: InstanceId) -> Result<(), StopError> {
        let occupant = self.occupant(target.slot).filter(|i| i.id == target);
        let Some(occupant) = occupant else {
            return Err(StopError::Stale);
        };
        let reason = match requester {
            Requester::System => StopReason::Requested,
            Requester::Instance(id) if !self.is_live(id) => return Err(StopError::Denied),
            Requester::Instance(id) if id == target => StopReason::Exited,
            Requester::Instance(id) if occupant.owner == Some(id) => StopReason::StoppedByOwner,
            Requester::Instance(_) => return Err(StopError::Denied),
        };
        self.request_stop(target, reason);
        self.settle();
        Ok(())
    }

    /// Clears a Home hold so the foreground receives its queued events again.
    /// Returns false when there is no live foreground to resume.
    pub fn resume_foreground(&mut self) -> bool {
        match self.occupant_mut(Slot::Foreground) {
            Some(instance) if instance.is_live() => {
                instance.held = false;
                true
            }
            _ => false,
        }
    }

    /// Latches a Home press. It takes effect when the foreground has no
    /// callback outstanding and precedes any queued foreground event. It is
    /// kept apart from the event queues so saturation cannot discard it.
    pub fn press_home(&mut self) {
        self.home_latched = true;
        self.settle();
    }

    /// Takes the Home request once it has taken effect.
    pub fn take_home(&mut self) -> Option<HomeRequest> {
        self.home_ready.take()
    }

    /// Queues an event for `target`. Events addressed to an older generation
    /// are rejected, so a late completion can never reach a slot's new
    /// occupant.
    pub fn post_event(&mut self, target: InstanceId, event: Event) -> Result<(), PostError> {
        let occupant = self.occupant_mut(target.slot).filter(|i| i.id == target);
        let Some(occupant) = occupant else {
            return Err(PostError::Stale);
        };
        if !occupant.is_live() {
            return Err(PostError::Stopping);
        }
        occupant.events.push(event).map_err(|_| PostError::Full)
    }

    /// Returns the next command for `slot`'s dispatcher, or `None` when the
    /// slot is empty, already has a command outstanding, or has no work.
    pub fn next_command(&mut self, slot: Slot) -> Option<Command> {
        self.settle();
        let home_latched = self.home_latched;
        let instance = self.occupant_mut(slot)?;
        if instance.in_flight.is_some() {
            return None;
        }
        let id = instance.id;
        let (kind, command) = if instance.stopping.is_some() {
            (CommandKind::Stop, Command::Stop { instance: id })
        } else if !instance.launched {
            instance.launched = true;
            let app = instance.app;
            (CommandKind::Launch, Command::Launch { instance: id, app })
        } else if instance.held || (slot == Slot::Foreground && home_latched) {
            return None;
        } else {
            let event = instance.events.pop()?;
            (
                CommandKind::Event,
                Command::Event {
                    instance: id,
                    event,
                },
            )
        };
        instance.in_flight = Some(kind);
        Some(command)
    }

    /// Applies a dispatcher's reply. The reply must name the slot's current
    /// instance and answer its outstanding command.
    pub fn acknowledge(&mut self, ack: Ack) -> Result<(), AckError> {
        let id = ack.instance();
        let occupant = self.occupant_mut(id.slot).filter(|i| i.id == id);
        let Some(instance) = occupant else {
            return Err(AckError::Stale);
        };
        if instance.in_flight != Some(ack.kind()) {
            return Err(AckError::Unexpected);
        }
        instance.in_flight = None;
        match ack {
            Ack::Launched { outcome, .. } => match outcome {
                Outcome::Continue => {
                    instance.started = true;
                    if instance.is_live() {
                        self.notify(Notice::Started(id));
                    }
                }
                Outcome::Exit => self.request_stop(id, StopReason::Exited),
                Outcome::Raised(code) => self.request_stop(id, StopReason::StartFailed(code)),
            },
            Ack::Handled { outcome, .. } => match outcome {
                Outcome::Continue => {}
                Outcome::Exit => self.request_stop(id, StopReason::Exited),
                Outcome::Raised(code) => self.request_stop(id, StopReason::Raised(code)),
            },
            Ack::Stopped { .. } => self.release(id.slot),
        }
        self.settle();
        Ok(())
    }

    /// Decodes and applies a reply from the C adapter.
    pub fn acknowledge_raw(&mut self, raw: abi::RawAck) -> Result<(), AckError> {
        self.acknowledge(raw.decode().map_err(AckError::Malformed)?)
    }

    pub fn take_notice(&mut self) -> Option<Notice> {
        self.notices.pop()
    }

    /// Notices discarded because the shell did not drain the queue.
    pub const fn notices_dropped(&self) -> u32 {
        self.notices_dropped
    }

    /// Describes the occupant of `slot`.
    pub fn instance(&self, slot: Slot) -> Option<InstanceInfo> {
        self.occupant(slot).map(|i| InstanceInfo {
            id: i.id,
            app: i.app,
            owner: i.owner,
            phase: if i.stopping.is_some() {
                Phase::Stopping
            } else if !i.started {
                Phase::Starting
            } else if i.held {
                Phase::Held
            } else {
                Phase::Running
            },
            queued_events: i.events.len(),
        })
    }

    /// True if `id` occupies its slot and is not stopping.
    pub fn is_live(&self, id: InstanceId) -> bool {
        self.occupant(id.slot)
            .is_some_and(|i| i.id == id && i.is_live())
    }

    fn occupant(&self, slot: Slot) -> Option<&Instance> {
        self.slots[slot.index()].occupant.as_ref()
    }

    fn occupant_mut(&mut self, slot: Slot) -> Option<&mut Instance> {
        self.slots[slot.index()].occupant.as_mut()
    }

    fn reserve(&mut self, slot: Slot, app: AppRef, owner: Option<InstanceId>) -> InstanceId {
        let state = &mut self.slots[slot.index()];
        debug_assert!(state.occupant.is_none());
        state.generation = match state.generation.wrapping_add(1) {
            0 => 1,
            next => next,
        };
        let id = InstanceId {
            slot,
            generation: state.generation,
        };
        state.occupant = Some(Instance {
            id,
            app,
            owner,
            launched: false,
            started: false,
            in_flight: None,
            stopping: None,
            held: false,
            events: Ring::new(),
        });
        id
    }

    /// Marks `id` stopping, drops its queued events and stops the worker it
    /// owns. An instance whose Launch never reached a dispatcher is released
    /// at once because the adapter holds no state for it.
    fn request_stop(&mut self, id: InstanceId, reason: StopReason) {
        let Some(instance) = self.occupant_mut(id.slot).filter(|i| i.id == id) else {
            return;
        };
        if instance.stopping.is_some() {
            return;
        }
        instance.stopping = Some(reason);
        instance.events.clear();
        let unlaunched = !instance.launched;

        if id.slot == Slot::Foreground {
            let child = self
                .occupant(Slot::Worker)
                .filter(|w| w.owner == Some(id))
                .map(|w| w.id);
            if let Some(child) = child {
                self.request_stop(child, StopReason::OwnerStopped);
            }
        }
        if unlaunched {
            self.release(id.slot);
        }
    }

    /// Frees `slot` and launches a queued foreground replacement.
    fn release(&mut self, slot: Slot) {
        let state = &mut self.slots[slot.index()];
        let Some(instance) = state.occupant.take() else {
            return;
        };
        let queued = state.queued.take();
        self.notify(Notice::Stopped {
            instance: instance.id,
            reason: instance.stopping.unwrap_or(StopReason::Requested),
        });
        if let Some(app) = queued {
            self.reserve(slot, app, None);
        }
    }

    /// Delivers a latched Home once the foreground has no callback running.
    fn settle(&mut self) {
        if !self.home_latched {
            return;
        }
        let foreground = self.occupant_mut(Slot::Foreground);
        if foreground.as_ref().is_some_and(|i| i.in_flight.is_some()) {
            return;
        }
        let id = foreground.map(|instance| {
            instance.held = true;
            instance.id
        });
        self.home_latched = false;
        self.home_ready = Some(HomeRequest { foreground: id });
    }

    fn notify(&mut self, notice: Notice) {
        if self.notices.push(notice).is_err() {
            self.notices_dropped = self.notices_dropped.saturating_add(1);
        }
    }
}
