//! Counts starts that did not reach [`PROVEN_AFTER`], to leave out what may
//! have caused them.
//!
//! The count is stored with its complement, so that memory after power on
//! reads as 0.

use crate::Time;

/// Failed starts in a row that make the next one a safe start.
pub const SAFE_AFTER: u32 = 3;
/// A start that runs this long did not fail.
pub const PROVEN_AFTER: Time = Time(60_000);

/// What a start is told.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Start {
    /// Starts in a row before this one that did not reach [`PROVEN_AFTER`].
    pub failed: u32,
    /// Start without apps and without Wi-Fi.
    pub safe: bool,
}

const fn pair(count: u32) -> [u32; 2] {
    [count, !count]
}

const fn count(stored: [u32; 2]) -> u32 {
    let [count, check] = stored;
    if check == !count { count } else { 0 }
}

/// At every start. This start counts as failed until [`survived`] or
/// [`planned`] says otherwise. Store the pair.
pub const fn start(stored: [u32; 2]) -> (Start, [u32; 2]) {
    let failed = count(stored);
    let start = Start {
        failed,
        safe: failed >= SAFE_AFTER,
    };
    (start, pair(failed.saturating_add(1)))
}

/// What to store when a start has run for [`PROVEN_AFTER`].
pub const fn survived() -> [u32; 2] {
    pair(0)
}

/// What to store before a restart on purpose, which takes this start out of the
/// count.
pub const fn planned(stored: [u32; 2]) -> [u32; 2] {
    pair(count(stored).saturating_sub(1))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn memory_after_power_on_counts_as_none() {
        for stored in [[0, 0], [u32::MAX, u32::MAX], [7, 7]] {
            let (first, _) = start(stored);
            assert_eq!(
                first,
                Start {
                    failed: 0,
                    safe: false
                }
            );
        }
    }

    #[test]
    fn three_failures_in_a_row_make_a_safe_start() {
        let mut stored = [0, 0];
        for safe in [false, false, false, true, true] {
            let (this, next) = start(stored);
            assert_eq!(this.safe, safe);
            stored = next;
        }
    }

    #[test]
    fn a_start_that_survives_clears_the_count() {
        assert_eq!(start(survived()).0.failed, 0);
    }

    #[test]
    fn a_planned_restart_does_not_count() {
        let (_, stored) = start(pair(2));
        assert_eq!(start(planned(stored)).0.failed, 2);
        assert_eq!(start(planned(survived())).0.failed, 0);
    }

    #[test]
    fn the_count_does_not_wrap() {
        let (this, stored) = start(pair(u32::MAX));
        assert!(this.safe);
        assert!(start(stored).0.safe);
    }
}
