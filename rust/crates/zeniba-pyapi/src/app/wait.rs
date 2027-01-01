//! The time that a load waits for the drive.

use zeniba_core::Time;

/// What one probe or one load waits for the drive, all its waits together. A
/// flash change takes up to 400 ms, so a dozen of them can lie ahead, and it
/// is the time after which an app counts as not responding.
pub const DRIVE_MS: u64 = 5_000;

/// Counts the waits of one load against [`DRIVE_MS`].
#[derive(Clone, Copy, Debug, Default)]
pub struct DriveWait {
    spent: u64,
    since: Option<Time>,
    /// The drive has answered, so the next wait is another one.
    answered: bool,
}

impl DriveWait {
    pub const fn new() -> Self {
        Self {
            spent: 0,
            since: None,
            answered: false,
        }
    }

    /// The load waits at `now`. Whether its time is up.
    pub fn waits(&mut self, now: Time) -> bool {
        if self.answered {
            self.went_on(now);
        }
        let since = *self.since.get_or_insert(now);
        now.0.saturating_sub(since.0) >= DRIVE_MS - self.spent
    }

    /// The load has gone on. Each wait counts 1 ms at least, so that a drive
    /// that puts off every answer cannot hold a load for ever.
    pub fn went_on(&mut self, now: Time) {
        self.answered = false;
        if let Some(since) = self.since.take() {
            let waited = now.0.saturating_sub(since.0).max(1);
            self.spent = self.spent.saturating_add(waited).min(DRIVE_MS);
        }
    }

    /// The drive has delivered what the load waits for.
    pub fn answered(&mut self) {
        self.answered = true;
    }

    /// When the time is up, while the load waits.
    pub fn deadline(&self) -> Option<Time> {
        let since = self.since?;
        Some(Time(since.0.saturating_add(DRIVE_MS - self.spent)))
    }
}
