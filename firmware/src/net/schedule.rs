// SPDX-License-Identifier: Apache-2.0
//! Fair bounded turns and deadlines for the core 0 network driver.
//!
//! This module decides order and budgets only. It calls nothing, reads no clock
//! and does not know what a resource is. The driver owns the resources, runs
//! the work that [`Schedule::next`] names and passes the time in.
//!
//! One pass, as a plain loop:
//!
//! ```text
//! schedule.begin(Ready { cancelled, active, handshake });
//! while let Some(work) = schedule.next() {
//!     match work {
//!         Work::Cancel(index) => release the resource
//!         Work::Deadline(index) => if deadlines[index].check(now, full).is_some() {
//!             end the resource
//!             schedule.end(index);
//!         }
//!         Work::Turn { index, handshake } => one bounded action
//!     }
//! }
//! ```
//!
//! Bounds for a schedule of `N` indices:
//!
//! - A pass names at most `2 * N` pieces of work: for each index either one
//!   cancellation, or one deadline check and at most one turn. At most one turn
//!   carries the handshake permission. With one stream step of [`READ_STEP`]
//!   bytes per turn, a pass moves at most `N * READ_STEP` bytes.
//! - An index that is active in each pass gets one turn in each pass. At most
//!   `2 * (N - 1)` turns of other indices lie between two of its turns.
//! - Such an index goes first at least once in any `N` passes. Two such indices
//!   go first alternately, so their counts never differ by more than one,
//!   whatever the other indices do.
//! - An index that wants the handshake permission in each pass gets it at least
//!   once in any `N` passes, and two such indices get it alternately.
//!
//! The bounds count passes that run until `next` gives `None`. A driver that
//! runs out of time should continue the same pass in its next slice.

use super::abi::{STATUS_INVALID, Status};

/// Most bytes one stream step may move. The V1 service value, to be confirmed
/// by the step time measurements.
pub const READ_STEP: usize = 512;

/// Longest accepted interval in milliseconds, about 24.8 days. Half the clock
/// range, so that before and after a deadline can be told apart.
pub const MAX_INTERVAL_MS: u32 = i32::MAX as u32;

/// The deadline that ended a resource.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Expired {
    /// The whole operation took too long.
    Overall,
    /// Nothing arrived or left for too long.
    Idle,
}

/// The overall and idle deadline of one resource, with the V1 rules.
///
/// Times are wrapping monotonic milliseconds. A deadline counts as passed from
/// its exact time until 2^31 ms later, so an active resource must be checked
/// more often than that. A time slightly before the last start is harmless.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Deadlines {
    started: u32,
    /// Last progress, or the last check that found the consumer's buffer full.
    progress: u32,
    overall_ms: u32,
    idle_ms: u32,
}

impl Deadlines {
    /// Start both deadlines at `now`. As in V1, `0 < idle_ms <= overall_ms`
    /// must hold. Otherwise, or if `overall_ms` is above [`MAX_INTERVAL_MS`],
    /// the result is `STATUS_INVALID`. Nothing is clamped.
    pub const fn new(now: u32, overall_ms: u32, idle_ms: u32) -> Result<Self, Status> {
        if idle_ms == 0 || idle_ms > overall_ms || overall_ms > MAX_INTERVAL_MS {
            return Err(STATUS_INVALID);
        }
        Ok(Self {
            started: now,
            progress: now,
            overall_ms,
            idle_ms,
        })
    }

    /// The network made progress: restart the idle deadline.
    pub const fn progress(&mut self, now: u32) {
        self.progress = now;
    }

    /// Check both deadlines. The overall deadline wins when both have passed.
    ///
    /// `waits_for_consumer` says that the resource waits for its owner and not
    /// for the network: the buffer is full, or only undelivered data is left.
    /// Such a check restarts the idle deadline instead of testing it. So after
    /// a pause the full idle time runs again, counted from the last check that
    /// saw the pause. The overall deadline is not affected.
    pub const fn check(&mut self, now: u32, waits_for_consumer: bool) -> Option<Expired> {
        if reached(now, self.started, self.overall_ms) {
            return Some(Expired::Overall);
        }
        if waits_for_consumer {
            self.progress = now;
            return None;
        }
        if reached(now, self.progress, self.idle_ms) {
            return Some(Expired::Idle);
        }
        None
    }
}

/// Whether `now` is at or after `start + interval`. The signed difference to
/// the deadline keeps its sign when the clock wraps.
const fn reached(now: u32, start: u32, interval: u32) -> bool {
    now.wrapping_sub(start.wrapping_add(interval)) as i32 >= 0
}

/// What the driver found before a pass. Bit `i` stands for index `i`. Bits at
/// or above the number of indices are ignored.
#[derive(Copy, Clone, Debug, Default, Eq, PartialEq)]
pub struct Ready {
    /// Cancelled, not yet released. Wins over `active` for the same index.
    pub cancelled: u32,
    /// Live, so it needs its deadlines checked and a turn.
    pub active: u32,
    /// Wants to run a TLS handshake step. Ignored if not active.
    pub handshake: u32,
}

/// One piece of work for the driver.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Work {
    /// Release this cancelled resource.
    Cancel(usize),
    /// Check the deadlines of this resource. If it ends, call
    /// [`Schedule::end`].
    Deadline(usize),
    /// Give this resource one bounded action.
    Turn {
        /// The resource index.
        index: usize,
        /// Whether the action may be a TLS handshake step.
        handshake: bool,
    },
}

/// The order of work over `N` resource indices.
pub struct Schedule<const N: usize> {
    // What is left of the current pass, one bit per index.
    cancelled: u32,
    deadlines: u32,
    turns: u32,
    handshake: u32,
    /// Whether the current pass has given its first turn.
    turning: bool,
    /// Index of the latest turn.
    latest: u32,
    /// Index that will get the handshake permission in this pass.
    chosen: Option<u32>,
    // Where the rotations stand. Kept from pass to pass.
    last_first: u32,
    last_chosen: u32,
}

impl<const N: usize> Schedule<N> {
    const LAST: u32 = N as u32 - 1;
    const ALL: u32 = u32::MAX >> (31 - Self::LAST);

    /// A schedule with no pass begun. Both rotations start at index 0. Does not
    /// compile unless `N` is from 1 to 32.
    pub const fn new() -> Self {
        const { assert!(N > 0 && N <= 32) };
        Self {
            cancelled: 0,
            deadlines: 0,
            turns: 0,
            handshake: 0,
            turning: false,
            latest: Self::LAST,
            chosen: None,
            last_first: Self::LAST,
            last_chosen: Self::LAST,
        }
    }

    /// Begin a pass. What is left of an unfinished pass is dropped. Such a pass
    /// still moves the first turn on, if it gave one.
    pub const fn begin(&mut self, ready: Ready) {
        self.cancelled = ready.cancelled & Self::ALL;
        self.deadlines = ready.active & Self::ALL & !self.cancelled;
        self.turns = self.deadlines;
        self.handshake = ready.handshake;
        self.turning = false;
        self.chosen = None;
    }

    /// The next piece of work, or `None` when the pass is over. All
    /// cancellations come first, then all deadline checks, then the turns.
    pub fn next(&mut self) -> Option<Work> {
        if let Some(index) = after(self.cancelled, Self::LAST) {
            self.cancelled &= !bit(index);
            return Some(Work::Cancel(index as usize));
        }
        if let Some(index) = after(self.deadlines, Self::LAST) {
            self.deadlines &= !bit(index);
            return Some(Work::Deadline(index as usize));
        }
        let index = if self.turning {
            after(self.turns, self.latest)?
        } else {
            // Taking the next active index, and not just the next index, keeps
            // an index behind a gap from going first more often than others.
            let first = after(self.turns, self.last_first)?;
            self.turning = true;
            self.last_first = first;
            self.chosen = after(self.turns & self.handshake, self.last_chosen);
            first
        };
        self.turns &= !bit(index);
        self.latest = index;
        let handshake = self.chosen == Some(index);
        if handshake {
            self.last_chosen = index;
            self.chosen = None;
        }
        Some(Work::Turn {
            index: index as usize,
            handshake,
        })
    }

    /// Take a resource that has ended out of the rest of this pass. Call it
    /// whenever one ends, also when the work of another index ended it. An
    /// index reused at once is then served from the next pass on.
    ///
    /// A handshake permission meant for this index is not passed on: the index
    /// that would get it may have had its turn already and would be skipped.
    pub fn end(&mut self, index: usize) {
        if index >= N {
            return;
        }
        let index = index as u32;
        let keep = !bit(index);
        self.cancelled &= keep;
        self.deadlines &= keep;
        self.turns &= keep;
        if self.chosen == Some(index) {
            self.last_chosen = index;
            self.chosen = None;
        }
    }
}

impl<const N: usize> Default for Schedule<N> {
    fn default() -> Self {
        Self::new()
    }
}

/// `index` is below 32: it comes from a bit position or a checked argument.
const fn bit(index: u32) -> u32 {
    1 << index
}

/// The next index in `set` after `last`, going around once and ending with
/// `last` itself. `None` if the set is empty.
const fn after(set: u32, last: u32) -> Option<u32> {
    let above = set & (u32::MAX << last << 1);
    let from = if above != 0 { above } else { set };
    if from == 0 {
        return None;
    }
    Some(from.trailing_zeros())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Deterministic xorshift generator so failures reproduce.
    struct Rng(u32);

    impl Rng {
        fn next(&mut self) -> u32 {
            self.0 ^= self.0 << 13;
            self.0 ^= self.0 >> 17;
            self.0 ^= self.0 << 5;
            self.0
        }
    }

    fn active(active: u32) -> Ready {
        Ready {
            active,
            ..Ready::default()
        }
    }

    /// Run a whole pass and return its work.
    fn pass<const N: usize>(schedule: &mut Schedule<N>, ready: Ready) -> Vec<Work> {
        schedule.begin(ready);
        std::iter::from_fn(|| schedule.next()).collect()
    }

    /// The turns in a pass, as index and handshake permission.
    fn turns(work: &[Work]) -> Vec<(usize, bool)> {
        work.iter()
            .filter_map(|work| match *work {
                Work::Turn { index, handshake } => Some((index, handshake)),
                _ => None,
            })
            .collect()
    }

    fn order<const N: usize>(schedule: &mut Schedule<N>, set: u32) -> Vec<usize> {
        let work = pass(schedule, active(set));
        turns(&work).into_iter().map(|(index, _)| index).collect()
    }

    /// Starting times around the wrap and around the sign change.
    const STARTS: [u32; 6] = [
        0,
        1000,
        u32::MAX - 100,
        u32::MAX,
        i32::MAX as u32 - 100,
        i32::MAX as u32 + 1,
    ];

    #[test]
    fn intervals_out_of_range_are_refused() {
        for (overall, idle) in [
            (0, 0),
            (1, 0),
            (1000, 5000),
            (MAX_INTERVAL_MS + 1, 1),
            (u32::MAX, u32::MAX),
        ] {
            assert_eq!(Deadlines::new(0, overall, idle), Err(STATUS_INVALID));
        }
        assert!(Deadlines::new(0, 1, 1).is_ok());
        assert!(Deadlines::new(0, MAX_INTERVAL_MS, MAX_INTERVAL_MS).is_ok());
    }

    #[test]
    fn idle_expires_exactly_at_its_time() {
        for start in STARTS {
            for idle in [1, 500, MAX_INTERVAL_MS - 1] {
                let fresh = Deadlines::new(start, MAX_INTERVAL_MS, idle).unwrap();
                let at = start.wrapping_add(idle);
                let check = |now: u32| fresh.clone().check(now, false);
                assert_eq!(check(at.wrapping_sub(1)), None);
                assert_eq!(check(at), Some(Expired::Idle));
                assert_eq!(check(at.wrapping_add(1)), expected_after(idle));
            }
        }
        // One after the longest idle here is exactly the overall deadline.
        fn expected_after(idle: u32) -> Option<Expired> {
            Some(if idle == MAX_INTERVAL_MS - 1 {
                Expired::Overall
            } else {
                Expired::Idle
            })
        }
    }

    #[test]
    fn overall_expires_exactly_at_its_time_despite_progress() {
        for start in STARTS {
            for overall in [2, 2000, MAX_INTERVAL_MS] {
                let mut deadlines = Deadlines::new(start, overall, 2).unwrap();
                let at = start.wrapping_add(overall);
                deadlines.progress(at.wrapping_sub(1));
                assert_eq!(deadlines.check(at.wrapping_sub(1), false), None);
                assert_eq!(deadlines.check(at, false), Some(Expired::Overall));
                let late = at.wrapping_add(1);
                assert_eq!(deadlines.check(late, false), Some(Expired::Overall));
            }
        }
    }

    #[test]
    fn overall_wins_when_both_have_passed() {
        let mut same = Deadlines::new(1000, 500, 500).unwrap();
        assert_eq!(same.check(1499, false), None);
        assert_eq!(same.check(1500, false), Some(Expired::Overall));
        let mut late = Deadlines::new(1000, 500, 100).unwrap();
        assert_eq!(late.check(5000, false), Some(Expired::Overall));
    }

    #[test]
    fn clock_wraps_between_start_idle_and_overall() {
        // The wrap comes before the idle deadline.
        let start = u32::MAX - 49;
        let mut deadlines = Deadlines::new(start, 1000, 100).unwrap();
        assert_eq!(deadlines.check(u32::MAX, false), None);
        assert_eq!(deadlines.check(0, false), None);
        assert_eq!(deadlines.check(49, false), None);
        assert_eq!(deadlines.check(50, false), Some(Expired::Idle));
        // Progress on the far side of the wrap, then the overall deadline.
        for now in (0..950).step_by(50) {
            deadlines.progress(now);
            assert_eq!(deadlines.check(now, false), None);
        }
        assert_eq!(deadlines.check(949, false), None);
        assert_eq!(deadlines.check(950, false), Some(Expired::Overall));
    }

    #[test]
    fn time_before_the_start_does_not_expire() {
        // A pass may check with a time read before the last progress.
        for start in STARTS {
            let mut deadlines = Deadlines::new(start, 2000, 1).unwrap();
            assert_eq!(deadlines.check(start.wrapping_sub(5), false), None);
        }
    }

    #[test]
    fn full_ring_restarts_idle_on_resume() {
        for start in STARTS {
            let at = |ms: u32| start.wrapping_add(ms);
            let mut deadlines = Deadlines::new(start, 10_000, 300).unwrap();
            assert_eq!(deadlines.check(at(290), false), None);
            // Full for far longer than the idle limit.
            for ms in (295..=2000).step_by(5) {
                assert_eq!(deadlines.check(at(ms), true), None);
            }
            // The 290 ms before the pause are forgotten, as in V1.
            assert_eq!(deadlines.check(at(2299), false), None);
            assert_eq!(deadlines.check(at(2300), false), Some(Expired::Idle));
        }
    }

    #[test]
    fn full_ring_at_the_idle_time_does_not_expire() {
        let mut deadlines = Deadlines::new(0, 10_000, 300).unwrap();
        assert_eq!(deadlines.check(300, true), None);
        assert_eq!(deadlines.check(301, false), None);
    }

    // The V1 cases, polled every 10 ms from 1000 ms as in test_service.py.
    // Each returns the result and the time of the poll that ended it.
    fn poll_v1(
        overall: u32,
        idle: u32,
        mut full: impl FnMut(u32) -> bool,
        mut arrives: impl FnMut(u32) -> bool,
    ) -> (Expired, u32) {
        let mut deadlines = Deadlines::new(1000, overall, idle).unwrap();
        for now in (1000..100_000).step_by(10) {
            if let Some(expired) = deadlines.check(now, full(now)) {
                return (expired, now);
            }
            if arrives(now) {
                deadlines.progress(now);
            }
        }
        panic!("no deadline");
    }

    #[test]
    fn v1_test_deadlines() {
        // Nothing arrives.
        let end = poll_v1(10_000, 500, |_| false, |_| false);
        assert_eq!(end, (Expired::Idle, 1500));
        // A trickle that never goes idle.
        let end = poll_v1(2000, 500, |_| false, |now| now % 20 == 0);
        assert_eq!(end, (Expired::Overall, 3000));
    }

    #[test]
    fn v1_test_full_buffer_is_not_idle() {
        let end = poll_v1(3000, 300, |now| now > 1000, |now| now == 1000);
        assert_eq!(end, (Expired::Overall, 4000));
    }

    #[test]
    fn v1_test_send_pressure_keeps_deadlines_and_peer() {
        let end = poll_v1(5000, 400, |_| false, |now| now == 1000);
        assert_eq!(end, (Expired::Idle, 1400));
    }

    #[test]
    fn v1_test_send_pressure_overall_deadline() {
        // Pressure lifts now and then, just before the idle deadline.
        let end = poll_v1(1000, 300, |_| false, |now| now % 290 == 0);
        assert_eq!(end, (Expired::Overall, 2000));
    }

    #[test]
    fn v1_case_idle_deadline() {
        // One chunk, then a 4 s pause against a 1 s idle deadline.
        let end = poll_v1(60_000, 1000, |_| false, |now| now == 1200);
        assert_eq!(end, (Expired::Idle, 2200));
    }

    #[test]
    fn cancelled_then_deadlines_then_turns() {
        let mut schedule = Schedule::<4>::new();
        let work = pass(
            &mut schedule,
            Ready {
                cancelled: 0b1010,
                active: 0b0111,
                handshake: 0b1111,
            },
        );
        // Index 1 is also active, but a cancelled index gets nothing else.
        assert_eq!(
            work,
            [
                Work::Cancel(1),
                Work::Cancel(3),
                Work::Deadline(0),
                Work::Deadline(2),
                Work::Turn {
                    index: 0,
                    handshake: true
                },
                Work::Turn {
                    index: 2,
                    handshake: false
                },
            ]
        );
        assert_eq!(schedule.next(), None);
    }

    #[test]
    fn nothing_ready_is_no_work() {
        let mut schedule = Schedule::<3>::new();
        assert_eq!(schedule.next(), None);
        assert_eq!(pass(&mut schedule, Ready::default()), []);
        // Bits outside the table are ignored.
        let outside = Ready {
            cancelled: !0b111,
            active: !0b111,
            handshake: !0,
        };
        assert_eq!(pass(&mut schedule, outside), []);
    }

    #[test]
    fn smallest_and_largest_table() {
        let mut one = Schedule::<1>::new();
        let mut all = Schedule::<32>::new();
        for pass in 0..70 {
            assert_eq!(order(&mut one, !0), [0]);
            let expected: Vec<usize> = (0..32).map(|index| (pass + index) % 32).collect();
            assert_eq!(order(&mut all, !0), expected);
        }
    }

    #[test]
    fn ended_index_gets_no_turn() {
        let mut schedule = Schedule::<4>::new();
        schedule.begin(active(0b1111));
        for index in 0..4 {
            assert_eq!(schedule.next(), Some(Work::Deadline(index)));
            if index == 0 {
                schedule.end(0);
            }
        }
        // The first turn goes to an index that still has one.
        let first = schedule.next();
        assert_eq!(
            first,
            Some(Work::Turn {
                index: 1,
                handshake: false
            })
        );
        // The turn of one index ends another.
        schedule.end(2);
        schedule.end(4);
        schedule.end(usize::MAX);
        let rest: Vec<Work> = std::iter::from_fn(|| schedule.next()).collect();
        assert_eq!(turns(&rest), [(3, false)]);
        assert_eq!(order(&mut schedule, 0b1111), [2, 3, 0, 1]);
    }

    #[test]
    fn ended_index_is_not_cancelled_or_checked() {
        let mut schedule = Schedule::<3>::new();
        schedule.begin(Ready {
            cancelled: 0b011,
            active: 0b100,
            handshake: 0,
        });
        assert_eq!(schedule.next(), Some(Work::Cancel(0)));
        schedule.end(1);
        schedule.end(2);
        assert_eq!(schedule.next(), None);
    }

    #[test]
    fn fixed_set_gets_equal_turns_and_equal_first_turns() {
        for set in 1u32..1 << 5 {
            let mut schedule = Schedule::<5>::new();
            let members = set.count_ones();
            let mut first = [0; 5];
            let mut total = [0; 5];
            for _ in 0..members * 20 {
                let order = order(&mut schedule, set);
                first[order[0]] += 1;
                for index in order {
                    total[index] += 1;
                }
            }
            for index in 0..5 {
                let is_member = set & 1 << index != 0;
                assert_eq!(first[index], if is_member { 20 } else { 0 });
                assert_eq!(total[index], if is_member { members * 20 } else { 0 });
            }
        }
    }

    #[test]
    fn busy_index_gets_no_more_turns_than_the_others() {
        // Index 0 always has more data. The others move one byte per turn.
        let mut schedule = Schedule::<3>::new();
        let mut moved = [0; 3];
        for _ in 0..300 {
            for index in order(&mut schedule, 0b111) {
                moved[index] += if index == 0 { READ_STEP } else { 1 };
            }
        }
        assert_eq!(moved, [300 * READ_STEP, 300, 300]);
    }

    #[test]
    fn handshake_permission_rotates_among_those_that_want_it() {
        let mut schedule = Schedule::<4>::new();
        let ready = Ready {
            active: 0b1111,
            handshake: 0b1011,
            cancelled: 0,
        };
        let given: Vec<Vec<usize>> = (0..6)
            .map(|_| {
                let work = pass(&mut schedule, ready);
                let permitted = turns(&work).into_iter().filter(|turn| turn.1);
                permitted.map(|(index, _)| index).collect()
            })
            .collect();
        assert_eq!(given, [[0], [1], [3], [0], [1], [3]]);
    }

    #[test]
    fn handshake_permission_of_an_ended_index_is_not_passed_on() {
        let mut schedule = Schedule::<3>::new();
        let ready = Ready {
            active: 0b111,
            handshake: 0b110,
            cancelled: 0,
        };
        schedule.begin(ready);
        for _ in 0..3 {
            schedule.next();
        }
        // Index 0 goes first and its turn ends index 1, which was chosen.
        assert_eq!(
            schedule.next(),
            Some(Work::Turn {
                index: 0,
                handshake: false
            })
        );
        schedule.end(1);
        let rest: Vec<Work> = std::iter::from_fn(|| schedule.next()).collect();
        assert_eq!(turns(&rest), [(2, false)]);
        // Index 2 is next, also though index 1 is back.
        assert_eq!(
            turns(&pass(&mut schedule, ready)),
            [(1, false), (2, true), (0, false)]
        );
    }

    #[test]
    fn unfinished_pass_still_rotates_and_keeps_the_permission() {
        let mut schedule = Schedule::<3>::new();
        let ready = Ready {
            active: 0b111,
            handshake: 0b100,
            cancelled: 0,
        };
        for expected in [(0, false), (1, false), (2, true), (0, false)] {
            schedule.begin(ready);
            let work = std::iter::from_fn(|| schedule.next());
            let first: Vec<Work> = work.skip(3).take(1).collect();
            assert_eq!(turns(&first), [expected]);
        }
    }

    /// Indices 1 and 4 stay active and want the handshake throughout. All
    /// others join, leave, get cancelled, expire and are ended at random.
    #[test]
    fn random_joins_and_leaves_keep_the_bounds() {
        const N: usize = 7;
        const STAY: u32 = 1 << 1 | 1 << 4;
        let mut rng = Rng(0x5a45_4e49);
        let mut schedule = Schedule::<N>::new();
        let mut first = [0i32; N];
        let mut permitted = [0i32; N];
        let mut since_first = [0; N];
        let mut since_permitted = [0; N];
        let mut turns_since = [0; N];
        for _ in 0..20_000 {
            let ready = Ready {
                cancelled: rng.next() & rng.next() & !STAY,
                active: rng.next() | STAY,
                handshake: rng.next() | STAY,
            };
            let table = (1 << N) - 1;
            let cancelled = ready.cancelled & table;
            let live = ready.active & table & !cancelled;
            let mut ended = 0u32;
            let (mut seen_cancel, mut seen_deadline, mut seen_turn) = (0u32, 0u32, 0u32);
            let mut grants = 0;
            let mut count = 0;
            for index in 0..N {
                since_first[index] += 1;
                since_permitted[index] += 1;
            }
            schedule.begin(ready);
            while let Some(work) = schedule.next() {
                count += 1;
                let index = match work {
                    Work::Cancel(index) => {
                        assert_eq!((seen_deadline, seen_turn), (0, 0));
                        assert_eq!(seen_cancel & 1 << index, 0);
                        seen_cancel |= 1 << index;
                        index
                    }
                    Work::Deadline(index) => {
                        assert_eq!(seen_turn, 0);
                        assert_eq!(seen_deadline & 1 << index, 0);
                        seen_deadline |= 1 << index;
                        index
                    }
                    Work::Turn { index, handshake } => {
                        if seen_turn == 0 {
                            first[index] += 1;
                            since_first[index] = 0;
                        }
                        assert_eq!(seen_turn & 1 << index, 0);
                        seen_turn |= 1 << index;
                        for (other, turns) in turns_since.iter_mut().enumerate() {
                            *turns = if other == index { 0 } else { *turns + 1 };
                        }
                        if handshake {
                            assert_ne!(ready.handshake & 1 << index, 0);
                            grants += 1;
                            permitted[index] += 1;
                            since_permitted[index] = 0;
                        }
                        index
                    }
                };
                assert_eq!(ended & 1 << index, 0);
                if rng.next() % 8 == 0 {
                    let gone = rng.next() as usize % N;
                    if STAY & 1 << gone == 0 {
                        ended |= 1 << gone;
                        schedule.end(gone);
                    }
                }
                for index in [1, 4] {
                    assert!(turns_since[index] <= 2 * (N - 1));
                }
            }
            assert!(count <= 2 * N);
            assert!(grants <= 1);
            // Only an ended index may miss its work.
            assert_eq!((seen_cancel | ended) & cancelled, cancelled);
            assert_eq!((seen_deadline | ended) & live, live);
            assert_eq!((seen_turn | ended) & live, live);
            assert_eq!(seen_turn & !live, 0);
            assert_eq!(seen_turn & STAY, STAY);
            for index in [1, 4] {
                assert!(since_first[index] < N);
                assert!(since_permitted[index] < N);
            }
            assert!((first[1] - first[4]).abs() <= 1);
            assert!((permitted[1] - permitted[4]).abs() <= 1);
        }
        assert!(first[1] > 20_000 / N as i32);
    }
}
