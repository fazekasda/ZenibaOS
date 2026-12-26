//! A level counts only when it lasted [`SETTLE_US`]. A level is judged only
//! over a time in which the observations rule out a change.
//!
//! There are two observations. [`Debouncer::edge`] is an interrupt: what the
//! edge latches of a pin held and the level read after they were cleared.
//! [`Debouncer::level`] is a look at a pin with no latch set. Each comes with a
//! time read after the pin.
//!
//! One latch that agrees with the level is one transition, timed at the
//! observation. Anything else means transitions at unknown times: the old level
//! is not judged and the new one counts from this observation. So a glitch is
//! never a press, and a press and its release that both came between two looks
//! are kept, because each had its own interrupt.

use super::{BUTTONS, Button, ButtonEvent, ButtonSet, Edge, Micros};

/// How long a level must last to count.
pub const SETTLE_US: u64 = 2_000;

/// Events that can wait for each button. Even, so that a full queue holds a
/// whole tap to drop.
pub const QUEUE: usize = 8;
const _: () = assert!(QUEUE >= 2 && QUEUE.is_multiple_of(2));

/// What the edge latches of a pin held. The buttons pull the pin low, so a
/// falling edge is [`Edge::Press`].
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Latched {
    One(Edge),
    /// Both latches, or a latch that was set again while the pin was read:
    /// several transitions at unknown times.
    Several,
}

#[derive(Clone, Copy)]
struct Channel {
    /// The level last observed, and since when it has been seen.
    down: bool,
    since: Micros,
    /// The level after the accepted events, and after those handed out.
    stable: bool,
    reported: bool,
    /// Oldest first. Press and release take turns, so their times are enough
    /// together with the edge of the first one.
    queue: [(Edge, Micros); QUEUE],
    waiting: usize,
}

impl Channel {
    fn new(down: bool, at: Micros) -> Self {
        Self {
            down,
            since: at,
            stable: down,
            reported: down,
            queue: [(Edge::Press, Micros(0)); QUEUE],
            waiting: 0,
        }
    }

    /// The recorded level was in place until `until`. Returns whether a tap
    /// was dropped for it.
    fn judge(&mut self, until: Micros) -> bool {
        if self.down == self.stable || until.since(self.since) < SETTLE_US {
            return false;
        }
        self.stable = self.down;
        let edge = if self.down {
            Edge::Press
        } else {
            Edge::Release
        };
        let full = self.waiting == QUEUE;
        if full {
            self.drop_tap();
        }
        if let Some(free) = self.queue.get_mut(self.waiting) {
            *free = (edge, self.since);
            self.waiting += 1;
        }
        full
    }

    /// Drops the oldest press together with the release after it. The rest
    /// still takes turns and keeps its own times.
    fn drop_tap(&mut self) {
        let tap = self
            .queue
            .windows(2)
            .take(self.waiting.saturating_sub(1))
            .position(|pair| matches!(pair, [(Edge::Press, _), (Edge::Release, _)]));
        if let Some(rest) = tap.and_then(|at| self.queue.get_mut(at..self.waiting)) {
            rest.rotate_left(2);
            self.waiting -= 2;
        }
    }

    fn record(&mut self, down: bool, at: Micros) {
        self.down = down;
        self.since = at;
    }

    fn front(&self) -> Option<(Edge, Micros)> {
        self.queue.get(..self.waiting)?.first().copied()
    }

    fn pop(&mut self) {
        if let Some((edge, _)) = self.front()
            && let Some(waiting) = self.queue.get_mut(..self.waiting)
        {
            waiting.rotate_left(1);
            self.waiting -= 1;
            self.reported = edge == Edge::Press;
        }
    }
}

/// The debouncer of all six buttons. The accepted events wait in it until
/// [`Debouncer::next`] takes them. A receiver that is too late loses whole
/// taps, the oldest first, and never a release without its press.
pub struct Debouncer {
    channels: [Channel; BUTTONS],
    lost: u32,
}

impl Debouncer {
    /// Buttons in `held` count as held, without a press event.
    pub fn new(held: ButtonSet, at: Micros) -> Self {
        Self {
            channels: Button::ALL.map(|button| Channel::new(held.contains(button), at)),
            lost: 0,
        }
    }

    /// An interrupt: the latches, then the level read after clearing them, then
    /// the time.
    ///
    /// `unseen_since` is for a latch that was set while interrupts were off, and
    /// is the start of that time. The edge may be much older than `at`, but not
    /// older than that start, so a level recorded by then is only judged up to
    /// there. `None` for an interrupt that came on time.
    pub fn edge(
        &mut self,
        button: Button,
        latched: Latched,
        down: bool,
        at: Micros,
        unseen_since: Option<Micros>,
    ) {
        let Some(channel) = self.channels.get_mut(button as usize) else {
            return;
        };
        let unseen = unseen_since.filter(|&start| channel.since <= start);
        let one = latched == Latched::One(if down { Edge::Press } else { Edge::Release });
        if let Some(start) = unseen
            && channel.judge(start)
        {
            self.lost = self.lost.saturating_add(1);
        }
        if !one {
            channel.record(down, at);
        } else if channel.down != down {
            if unseen.is_none() && channel.judge(at) {
                self.lost = self.lost.saturating_add(1);
            }
            channel.record(down, at);
        }
        // Else `level` saw this transition first and recorded it.
    }

    /// A look at a pin whose latches are clear, and clear still after `at` was
    /// read. A pin with a latch set must not be passed here: a change happened
    /// somewhere in the reading, and [`Debouncer::edge`] takes it.
    pub fn level(&mut self, button: Button, down: bool, at: Micros) {
        let Some(channel) = self.channels.get_mut(button as usize) else {
            return;
        };
        if channel.down != down {
            // No latch told of this change, so its time is unknown.
            channel.record(down, at);
        } else if channel.judge(at) {
            self.lost = self.lost.saturating_add(1);
        }
    }

    /// The oldest waiting event of all buttons.
    #[allow(
        clippy::should_implement_trait,
        reason = "more events can come after `None`"
    )]
    pub fn next(&mut self) -> Option<ButtonEvent> {
        let (button, channel, (edge, at)) = Button::ALL
            .into_iter()
            .zip(&mut self.channels)
            .filter_map(|(button, channel)| {
                let front = channel.front()?;
                Some((button, channel, front))
            })
            .min_by_key(|(_, _, (_, at))| *at)?;
        channel.pop();
        Some(ButtonEvent { button, edge, at })
    }

    /// When a level that waits to be accepted will have lasted long enough.
    /// Then [`Debouncer::level`] is due. `None` while nothing waits.
    pub fn deadline(&self) -> Option<Micros> {
        self.channels
            .iter()
            .filter(|channel| channel.down != channel.stable)
            .map(|channel| channel.since.after(SETTLE_US))
            .min()
    }

    /// The buttons held after the events handed out so far.
    pub fn held(&self) -> ButtonSet {
        Button::ALL
            .into_iter()
            .zip(&self.channels)
            .filter(|(_, channel)| channel.reported)
            .fold(ButtonSet::EMPTY, |set, (button, _)| set.with(button))
    }

    /// Taps dropped because a queue was full.
    pub fn lost(&self) -> u32 {
        self.lost
    }
}

#[cfg(test)]
mod tests;
