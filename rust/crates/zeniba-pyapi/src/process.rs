//! What the modules and the runner of one process share. A module only notes
//! what is asked for; the runner does it with the [`Platform`] before and after
//! the program runs.
//!
//! [`Platform`]: crate::runner::Platform

use core::num::NonZeroU64;

use zeniba_core::{BUTTON_PRESS, BUTTON_RELEASE};
use zeniba_core::{Ipc, ProcessId, Time, TimerId, WakeSet};

use crate::peers::{Ask, Peers, abandon};

/// Waits of the modules of one process at once: the program's and that of one
/// call.
pub(crate) const WAITS: usize = 2;
/// The longest `every` of `zeniba.events` in ms, a little over two hours.
pub(crate) const EVERY_MAX: u32 = (1 << 23) - 1;
/// The longest name of a folder.
const NAME: usize = 51;
/// Bytes of the title and of the text of a notice that are kept.
pub const NOTICE_TEXT: usize = 50;
/// The kind of the event that no poster sends.
pub(crate) const TICK: u16 = 3;
/// A watched object has something.
pub(crate) const READY: u16 = 4;
/// Objects that one `zeniba.events` watches.
pub(crate) const WATCHED: usize = 8;

/// What one place of a `watch` list holds now.
#[cfg_attr(test, derive(Debug))]
#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Watched {
    Nothing,
    /// A handle, with its number unless it is closed.
    Object(Option<NonZeroU64>),
}

/// A text of the program, cut at a whole character.
#[cfg_attr(test, derive(Debug))]
#[derive(Clone, Copy)]
pub(crate) struct Short<const N: usize> {
    bytes: [u8; N],
    len: usize,
}

impl<const N: usize> Short<N> {
    pub(crate) const EMPTY: Self = Self {
        bytes: [0; N],
        len: 0,
    };

    pub(crate) fn new(text: &str) -> Self {
        let mut len = text.len().min(N);
        while !text.is_char_boundary(len) {
            len -= 1;
        }
        let mut short = Self::EMPTY;
        let from = text.as_bytes().get(..len);
        if let (Some(to), Some(from)) = (short.bytes.get_mut(..len), from) {
            to.copy_from_slice(from);
            short.len = len;
        }
        short
    }

    pub(crate) fn as_str(&self) -> &str {
        let bytes = self.bytes.get(..self.len).unwrap_or_default();
        core::str::from_utf8(bytes).unwrap_or_default()
    }
}

/// A wait of a module, which the runner ends.
#[cfg_attr(test, derive(Debug))]
#[derive(Clone, Copy)]
pub(crate) enum Wait {
    /// The next event of the object that the waiting frame keeps. Its number,
    /// and whether it has been closed, are read from it each time.
    Next {
        operation: u32,
        /// Wakes the process for the next tick, and the time in [`Ticks::due`]
        /// that it was set for.
        timer: Option<(TimerId, u32)>,
        /// The numbers of the watched objects, which do not change.
        watched: [Watched; WATCHED],
    },
    Ipc {
        operation: u32,
        ask: Ask,
        /// Wakes the process when the time of the call is over.
        timer: Option<TimerId>,
        /// The object of the call has been closed.
        closed: bool,
    },
    Notify {
        operation: u32,
        title: Short<NOTICE_TEXT>,
        text: Short<NOTICE_TEXT>,
    },
}

impl Wait {
    pub(crate) fn operation(&self) -> u32 {
        match *self {
            Self::Next { operation, .. }
            | Self::Ipc { operation, .. }
            | Self::Notify { operation, .. } => operation,
        }
    }
}

/// What the number of an object of `zeniba.events` holds, so that each keeps
/// its own state and there is no limit to how many there are. Only the second
/// part of `__next__` changes it, so a tick that the program has not taken
/// stays due, and a close makes it 0.
///
/// | Bits | Contents |
/// | --- | --- |
/// | 0 to 31 | When the next tick is due, the low bits of the time in ms |
/// | 32 to 54 | `every` in ms, 0 for no ticks |
/// | 55 | The first tick has not come |
/// | 56 to 63 | The closed watched objects that it has told of |
///
/// Without ticks the first field is 1, so that the number is never that of a
/// closed handle.
#[derive(Clone, Copy)]
pub(crate) struct Ticks {
    pub due: u32,
    pub every: u32,
    pub fresh: bool,
    pub told: u8,
}

impl Ticks {
    pub(crate) fn of(number: NonZeroU64) -> Self {
        let bits = number.get();
        Self {
            due: bits as u32,
            every: (bits >> 32) as u32 & EVERY_MAX,
            fresh: bits >> 55 & 1 != 0,
            told: (bits >> 56) as u8,
        }
    }

    pub(crate) fn number(self) -> NonZeroU64 {
        let bits = u64::from(self.told) << 56
            | u64::from(self.fresh) << 55
            | u64::from(self.every & EVERY_MAX) << 32
            | u64::from(self.due);
        // `every` is not 0, or `due` is 1.
        NonZeroU64::new(bits).unwrap_or(NonZeroU64::MIN)
    }

    /// Milliseconds until the next tick, 0 when it is due. `None` without
    /// ticks.
    fn left(self, now: u32) -> Option<u32> {
        let left = self.due.wrapping_sub(now);
        match (self.every, self.fresh) {
            (0, _) => None,
            (_, true) => Some(0),
            // Due at most half the range of the clock ago.
            _ => Some(if left > i32::MAX as u32 { 0 } else { left }),
        }
    }

    /// What the number becomes when the tick is taken at `now`. The first
    /// tick sets the rhythm. Ticks that nobody took are skipped, so the next
    /// one is the next in the rhythm after `now`.
    fn after(self, now: u32) -> Self {
        let due = if self.fresh {
            now.wrapping_add(self.every)
        } else {
            // Due at `now` or before, by less than half the range.
            let late = now.wrapping_sub(self.due);
            let passed = late.checked_div(self.every).unwrap_or(0) + 1;
            self.due.wrapping_add(passed.wrapping_mul(self.every))
        };
        Self {
            due,
            fresh: false,
            ..self
        }
    }
}

/// The state of the modules of one process. A new process gets a new one.
#[cfg_attr(test, derive(Debug))]
pub struct ProcessState {
    /// The number of the function that runs when the process ends.
    pub on_exit: Option<u32>,
    /// The process has called `present` or taken an event.
    pub alive: bool,
    /// It is not a background process.
    pub(crate) foreground: bool,
    pub(crate) name: Short<NAME>,
    pub(crate) waits: [Option<Wait>; WAITS],
    /// The button event that is out of `Ipc` and that the program has not
    /// taken yet.
    pending: Option<(u16, u32)>,
    /// The last event that the program took was no button, so a button goes
    /// first when both are there.
    ticked: bool,
    /// The place of the tick and the watched objects that came last: 0 for
    /// the tick. The one behind it goes first.
    turn: usize,
    pub(crate) peers: Peers,
    /// What the number of the object becomes with the event that is on its
    /// way.
    next_number: Option<NonZeroU64>,
    operations: u32,
    /// The objects of `ipc` that have been made. It is the number of the last
    /// one, which in 64 bits never comes round to one that is open.
    pub(crate) objects: u64,
}

// The state of each slot is static SRAM. Growth past this is to be chosen, not
// met on the badge.
const _: () = assert!(core::mem::size_of::<ProcessState>() <= 6 * 1024);

impl Default for ProcessState {
    fn default() -> Self {
        Self::new()
    }
}

impl ProcessState {
    /// Puts something into every field, for the test of [`Self::reset`].
    #[cfg(test)]
    fn fill_all(&mut self, ids: &crate::testing::Ids) {
        let Self {
            on_exit,
            alive,
            foreground,
            name,
            waits,
            pending,
            ticked,
            turn,
            peers,
            next_number,
            operations,
            objects,
        } = self;
        *on_exit = Some(1);
        *alive = true;
        *foreground = false;
        *name = Short::new("name");
        waits.fill(Some(Wait::Next {
            operation: 1,
            timer: Some((ids.timer, 1)),
            watched: [Watched::Object(None); WATCHED],
        }));
        *pending = Some((1, 1));
        *ticked = false;
        *turn = 1;
        peers.fill_all(ids);
        *next_number = Some(NonZeroU64::MIN);
        *operations = 1;
        *objects = 1;
    }

    /// A `const`, so that the image links the state of each slot into its
    /// place: it is too large to be built on a stack and moved there.
    pub const fn new() -> Self {
        Self {
            on_exit: None,
            alive: false,
            foreground: true,
            name: Short::EMPTY,
            waits: [None; WAITS],
            pending: None,
            ticked: true,
            turn: 0,
            peers: Peers::new(),
            next_number: None,
            operations: 0,
            objects: 0,
        }
    }

    /// As [`Self::new`], for the next process of the slot, field by field for
    /// the same reason.
    pub(crate) fn reset(&mut self) {
        // Every field is named, so that a new one cannot be forgotten.
        let Self {
            on_exit,
            alive,
            foreground,
            name,
            waits,
            pending,
            ticked,
            turn,
            peers,
            next_number,
            operations,
            objects,
        } = self;
        *on_exit = None;
        *alive = false;
        *foreground = true;
        *name = Short::EMPTY;
        waits.fill(None);
        *pending = None;
        *ticked = true;
        *turn = 0;
        peers.reset();
        *next_number = None;
        *operations = 0;
        *objects = 0;
    }

    /// The number of a new operation that a function waits for.
    pub fn new_operation(&mut self) -> u32 {
        // The numbers of the files of the platform are above.
        self.operations = self.operations.wrapping_add(1) & 0x7FFF_FFFF;
        self.operations
    }

    /// The number of a new object of `ipc`.
    pub(crate) fn new_object(&mut self) -> NonZeroU64 {
        next_object(&mut self.objects)
    }

    /// The place that the next wait takes.
    pub(crate) fn free_wait(&self) -> usize {
        let mut all = self.waits.iter();
        all.position(Option::is_none).unwrap_or_default()
    }

    /// Notes a wait of `ipc`, and gives its operation.
    pub(crate) fn ask(&mut self, ask: Ask) -> u32 {
        let operation = self.new_operation();
        self.wait(Wait::Ipc {
            operation,
            ask,
            timer: None,
            closed: false,
        });
        operation
    }

    /// A handle of `ipc` was closed or collected.
    pub(crate) fn close_peer(&mut self, number: NonZeroU64) {
        self.peers.close(number);
        for wait in self.waits.iter_mut().flatten() {
            if let Wait::Ipc { ask, closed, .. } = wait {
                *closed |= ask.object() == Some(number);
            }
        }
    }

    /// Notes a wait. There is room for the program's and for one of a call,
    /// and the runner takes out those that have ended.
    pub(crate) fn wait(&mut self, wait: Wait) {
        if let Some(free) = self.waits.iter_mut().find(|entry| entry.is_none()) {
            *free = Some(wait);
        }
    }

    /// The number that the object gets when the event is taken, if it gets
    /// another one.
    pub(crate) fn next_number(&self) -> Option<NonZeroU64> {
        self.next_number
    }

    /// The program has the event of this kind.
    pub(crate) fn taken(&mut self, kind: u16) {
        self.ticked = !matches!(kind, BUTTON_PRESS | BUTTON_RELEASE);
        if !self.ticked {
            self.pending = None;
        }
        self.next_number = None;
    }

    /// Cancels the waits, for a process that only runs `on_exit` from now on.
    pub(crate) fn drop_waits(&mut self, ipc: &mut Ipc<'_>, process: ProcessId, wake: &mut WakeSet) {
        for entry in &mut self.waits {
            match entry.take() {
                Some(Wait::Next { timer, .. }) => cancel(ipc, timer.map(|(timer, _)| timer)),
                Some(Wait::Ipc { ask, timer, .. }) => abandon(ipc, process, &ask, timer, wake),
                _ => {}
            }
        }
    }

    /// The next event for the object with this number, if there is one: the
    /// kind and the button or the place in the `watch` list. Buttons take
    /// turns with the rest, where the tick and the watched objects take
    /// turns. It is there until [`Self::taken`], so a wait that ends
    /// otherwise loses nothing. Without an event, `timer` is set for the next
    /// tick.
    pub(crate) fn next_event(
        &mut self,
        ipc: &mut Ipc<'_>,
        process: ProcessId,
        now: Time,
        number: NonZeroU64,
        watched: &[Watched],
        timer: &mut Option<(TimerId, u32)>,
    ) -> Option<(u16, u32)> {
        while self.pending.is_none() {
            let Ok(Some(event)) = ipc.events.take(process) else {
                break;
            };
            // Other kinds are for modules that are not there yet.
            if matches!(event.kind, BUTTON_PRESS | BUTTON_RELEASE) {
                self.pending = Some((event.kind, event.arg));
            }
        }
        self.next_number = None;
        let ticks = Ticks::of(number);
        let clock = now.0 as u32;
        let mut left = ticks.left(clock);
        // As `ticks`, or due whatever the clock says.
        let mut now_ticks = ticks;
        if let Some((id, due)) = *timer {
            // A fired timer is never kept, and the tick that it was set for
            // is due: after 24 days the clock takes that as far ahead. One
            // set for another time is stale, as another wait of the object
            // has taken its tick.
            let fired = ipc.timers.take(id) == Ok(true);
            let stale = left.is_none() || due != ticks.due;
            if stale && !fired {
                let _ = ipc.timers.cancel(id);
            }
            if stale || fired {
                *timer = None;
            }
            if fired && !stale {
                left = Some(0);
                // Should a button go first, the object keeps that its tick is
                // due: the timer no longer says so.
                now_ticks.fresh = true;
                self.next_number = Some(now_ticks.number());
            }
        }
        if (self.pending.is_none() || !self.ticked)
            && let Some(place) = self.other(ipc, process, now, now_ticks, watched)
        {
            self.turn = place;
            return Some(match place.checked_sub(1) {
                None => {
                    self.next_number = Some(ticks.after(clock).number());
                    (TICK, 0)
                }
                Some(at) => (READY, at as u32),
            });
        }
        if self.pending.is_none()
            && timer.is_none()
            && let Some(left) = left
        {
            let set = ipc.timers.once(process, now, u64::from(left));
            *timer = set.ok().map(|timer| (timer, ticks.due));
        }
        self.pending
    }

    /// The first place behind the last one that has something: 0 for the
    /// tick, else one more than the place in the list.
    fn other(
        &mut self,
        ipc: &Ipc<'_>,
        process: ProcessId,
        now: Time,
        ticks: Ticks,
        watched: &[Watched],
    ) -> Option<usize> {
        let places = watched.len() + 1;
        for step in 1..=places {
            let place = (self.turn + step) % places;
            let Some(at) = place.checked_sub(1) else {
                if ticks.left(now.0 as u32) == Some(0) {
                    return Some(place);
                }
                continue;
            };
            let object = match watched.get(at) {
                Some(Watched::Object(object)) => *object,
                _ => continue,
            };
            match object.and_then(|object| self.peers.ready(ipc, process, now, object)) {
                Some(true) => return Some(place),
                Some(false) => {}
                // What is over is told once.
                None if ticks.told & 1 << at == 0 => {
                    let told = ticks.told | 1 << at;
                    self.next_number = Some(Ticks { told, ..ticks }.number());
                    return Some(place);
                }
                None => {}
            }
        }
        None
    }
}

/// The number of the next object of `ipc` after the last one in `last`.
pub(crate) fn next_object(last: &mut u64) -> NonZeroU64 {
    // A million a second would take 500,000 years.
    *last = last.saturating_add(1);
    NonZeroU64::new(*last).unwrap_or(NonZeroU64::MIN)
}

/// The number of a new object of `zeniba.events` with a tick every `every`
/// ms, 0 for none.
pub(crate) fn new_events(every: u32) -> NonZeroU64 {
    let ticks = Ticks {
        due: u32::from(every == 0),
        every,
        fresh: every > 0,
        told: 0,
    };
    ticks.number()
}

pub(crate) fn cancel(ipc: &mut Ipc<'_>, timer: Option<TimerId>) {
    if let Some(timer) = timer {
        let _ = ipc.timers.cancel(timer);
    }
}

#[cfg(test)]
mod tests {
    extern crate std;

    use std::boxed::Box;

    use super::*;
    use crate::testing::Ids;

    /// A number of 32 bits would come round to an end that is still open.
    #[test]
    fn the_numbers_of_objects_do_not_come_round_after_32_bits() {
        let mut last = u64::from(u32::MAX) - 1;
        let numbers = [
            next_object(&mut last),
            next_object(&mut last),
            next_object(&mut last),
        ];
        let first = u64::from(u32::MAX);
        assert_eq!(numbers.map(NonZeroU64::get), [first, first + 1, first + 2]);
    }

    /// The state of a slot is reset where it lies, and the next process finds
    /// nothing of the last one.
    #[test]
    fn nothing_is_left_of_a_full_state_that_is_reset() {
        let new = std::format!("{:?}", ProcessState::new());
        let mut state = Box::new(ProcessState::new());
        state.fill_all(&Ids::new());
        assert_ne!(std::format!("{state:?}"), new);
        state.reset();
        assert_eq!(std::format!("{state:?}"), new);
    }
}
