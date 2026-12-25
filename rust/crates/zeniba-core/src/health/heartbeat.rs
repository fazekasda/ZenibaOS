//! Who must show a sign of life, and how often.
//!
//! The watchdog is fed only while [`Heartbeats::silent`] finds nobody.

use crate::Time;

#[derive(Clone, Copy)]
struct Party {
    /// Longest time between two beats.
    limit_ms: u64,
    last: Time,
    paused: bool,
}

/// The parties of a set whose longest silence has passed, one bit each.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Silent(u32);

impl Silent {
    pub const fn is_empty(self) -> bool {
        self.0 == 0
    }

    pub const fn contains(self, party: usize) -> bool {
        party < 32 && self.0 & (1 << party) != 0
    }
}

/// A fixed table of `N` parties, at most 32, named by their place in it.
///
/// A call for a place outside the table does nothing.
#[derive(Clone, Copy)]
pub struct Heartbeats<const N: usize> {
    parties: [Party; N],
}

impl<const N: usize> Heartbeats<N> {
    const FITS: () = assert!(N <= 32);

    /// `limits_ms` is each party's longest silence. Every party counts from
    /// time 0, so call [`Heartbeats::start`] when watching begins.
    pub const fn new(limits_ms: [u64; N]) -> Self {
        let () = Self::FITS;
        let mut parties = [Party {
            limit_ms: 0,
            last: Time(0),
            paused: false,
        }; N];
        let mut i = 0;
        while i < N {
            // Both arrays have `N` places.
            #[allow(clippy::indexing_slicing, reason = "i < N, and no iterators in const")]
            {
                parties[i].limit_ms = limits_ms[i];
            }
            i += 1;
        }
        Self { parties }
    }

    /// Counts every party's silence from `now`.
    pub fn start(&mut self, now: Time) {
        for party in &mut self.parties {
            party.last = now;
        }
    }

    pub fn beat(&mut self, party: usize, now: Time) {
        if let Some(party) = self.parties.get_mut(party) {
            party.last = now;
        }
    }

    /// For a wait that has no limit. The party is not watched until
    /// [`Heartbeats::resume`].
    pub fn pause(&mut self, party: usize) {
        if let Some(party) = self.parties.get_mut(party) {
            party.paused = true;
        }
    }

    /// Watches the party again, counting from `now`.
    pub fn resume(&mut self, party: usize, now: Time) {
        if let Some(party) = self.parties.get_mut(party) {
            party.paused = false;
            party.last = now;
        }
    }

    pub fn silent(&self, now: Time) -> Silent {
        let mut silent = 0;
        for (bit, party) in (0..32).zip(&self.parties) {
            if !party.paused && now.0.saturating_sub(party.last.0) > party.limit_ms {
                silent |= 1 << bit;
            }
        }
        Silent(silent)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pair() -> Heartbeats<2> {
        let mut beats = Heartbeats::new([10, 100]);
        beats.start(Time(1000));
        beats
    }

    #[test]
    fn a_party_is_silent_only_after_its_own_limit() {
        let beats = pair();
        assert!(beats.silent(Time(1010)).is_empty());
        let silent = beats.silent(Time(1011));
        assert!(silent.contains(0) && !silent.contains(1));
        assert!(beats.silent(Time(1101)).contains(1));
    }

    #[test]
    fn a_beat_counts_again() {
        let mut beats = pair();
        beats.beat(0, Time(1009));
        assert!(beats.silent(Time(1019)).is_empty());
        assert!(beats.silent(Time(1020)).contains(0));
    }

    #[test]
    fn a_paused_party_is_not_watched_until_it_resumes() {
        let mut beats = pair();
        beats.pause(0);
        beats.beat(0, Time(1001));
        assert!(beats.silent(Time(1100)).is_empty());
        beats.resume(0, Time(1100));
        assert!(beats.silent(Time(1100)).is_empty());
        assert!(beats.silent(Time(1111)).contains(0));
    }

    #[test]
    fn places_outside_the_table_and_time_before_the_last_beat_do_nothing() {
        let mut beats = pair();
        beats.beat(2, Time(9000));
        beats.pause(usize::MAX);
        assert!(beats.silent(Time(0)).is_empty());
        assert!(!beats.silent(Time(5000)).contains(40));
    }
}
