//! The first half of a start: what the supervisor has to know before it, so
//! before there is an arena.

use zeniba_core::Time;
use zeniba_core::arenas::BACKGROUND_ARENA_KB;
use zeniba_core::supervisor::Place;
use zeniba_py::{Answer, Files, Stat};

use super::{AppFiles, DriveWait, ENTRIES, MANIFEST_MAX, Manifest, Refused};

const MANIFEST: &[u8] = b"app.json";

/// An app that can be started. The folder can change before the load, so
/// this says what to try and promises nothing.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Found {
    pub manifest: Manifest,
    /// The file of the foreground program.
    pub entry: &'static str,
}

impl Found {
    /// What the arena of its program in `place` is to take. `memory` of the
    /// manifest is for the foreground program alone.
    pub fn memory_kb(&self, place: Place) -> u32 {
        match place {
            Place::Foreground => self.manifest.memory_kb.unwrap_or(2048),
            Place::Background => BACKGROUND_ARENA_KB,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Probed {
    /// Step again when this operation of the drive is delivered, or at
    /// [`Probe::deadline`].
    Waits(u32),
    Done(Result<Found, Refused>),
}

#[derive(Clone, Copy)]
enum Stage {
    Manifest,
    Read { size: usize, mark: u32, done: usize },
    Entry(usize),
    Background(&'static str),
    Done(Result<Found, Refused>),
}

/// Reads the folder of one app. To give it up, drop it: what the drive
/// delivers afterwards has no one to go to.
pub struct Probe {
    stage: Stage,
    manifest: Manifest,
    text: [u8; MANIFEST_MAX],
    waiting: Option<u32>,
    /// The operation whose answer has come, until the call is made again.
    delivered: Option<u32>,
    wait: DriveWait,
}

impl Probe {
    pub fn new() -> Self {
        Self {
            stage: Stage::Manifest,
            manifest: Manifest::default(),
            text: [0; MANIFEST_MAX],
            waiting: None,
            delivered: None,
            wait: DriveWait::new(),
        }
    }

    /// `true` when this was the operation that it waits for, and in time. The
    /// wait ends at `now`, however late the next step comes. An answer at the
    /// deadline or later is not taken: the next step gives the probe up.
    pub fn deliver(&mut self, operation: u32, now: Time) -> bool {
        let in_time = self.wait.deadline().is_none_or(|end| now < end);
        let mine = in_time && self.waiting == Some(operation);
        if mine {
            self.delivered = self.waiting.take();
            self.wait.went_on(now);
        }
        mine
    }

    /// When the probe is given up if the drive does not answer: step then.
    pub fn deadline(&self) -> Option<Time> {
        self.waiting.and(self.wait.deadline())
    }

    /// Goes on as far as the drive answers.
    pub fn step<D: Files>(&mut self, files: &mut AppFiles<D>, now: Time) -> Probed {
        if let Some(operation) = self.waiting {
            if !self.wait.waits(now) {
                return Probed::Waits(operation);
            }
            self.waiting = None;
            self.stage = Stage::Done(Err(Refused::NoAnswer));
        }
        loop {
            if let Stage::Done(result) = self.stage {
                return Probed::Done(result);
            }
            // The first call after an answer is the one that it was for.
            files.resume(self.delivered.take());
            match self.call(files) {
                Ok(None) => self.wait.went_on(now),
                Ok(Some(operation)) => {
                    // A wait that follows an answer is a new one.
                    if self.wait.waits(now) {
                        self.stage = Stage::Done(Err(Refused::NoAnswer));
                        continue;
                    }
                    self.waiting = Some(operation);
                    return Probed::Waits(operation);
                }
                Err(refused) => self.stage = Stage::Done(Err(refused)),
            }
        }
    }

    /// One call of the drive, `Some` for its operation if the answer comes
    /// later.
    fn call<D: Files>(&mut self, files: &mut AppFiles<D>) -> Result<Option<u32>, Refused> {
        macro_rules! answer {
            ($call:expr) => {
                match $call {
                    Answer::Now(value) => value,
                    Answer::Later(operation) => return Ok(Some(operation)),
                    Answer::Failed(_) => return Err(Refused::Drive),
                }
            };
        }
        match self.stage {
            Stage::Manifest => match answer!(files.stat(MANIFEST)) {
                Stat::Missing => self.stage = Stage::Entry(0),
                Stat::Folder => return Err(Refused::ManifestNotObject),
                Stat::File { size, mark } => {
                    let size = size as usize;
                    if size > MANIFEST_MAX {
                        return Err(Refused::ManifestSize);
                    }
                    self.stage = Stage::Read {
                        size,
                        mark,
                        done: 0,
                    };
                }
            },
            Stage::Read { size, mark, done } if done < size => {
                let into = self.text.get_mut(done..size).ok_or(Refused::Drive)?;
                let count = answer!(files.read(MANIFEST, mark, done as u32, into));
                // The file is shorter than it was.
                if count == 0 || count > size - done {
                    return Err(Refused::Drive);
                }
                let done = done + count;
                self.stage = Stage::Read { size, mark, done };
            }
            Stage::Read { size, .. } => {
                let text = self.text.get(..size).ok_or(Refused::Drive)?;
                self.manifest = Manifest::parse(text)?;
                self.stage = Stage::Entry(0);
            }
            Stage::Entry(at) => {
                let entry = *ENTRIES.get(at).ok_or(Refused::NoProgram)?;
                match answer!(files.stat(entry.as_bytes())) {
                    Stat::File { .. } => self.stage = Stage::Background(entry),
                    _ => self.stage = Stage::Entry(at + 1),
                }
            }
            Stage::Background(entry) => {
                if let Some(file) = self.manifest.background {
                    match answer!(files.stat(file.as_str().as_bytes())) {
                        Stat::File { .. } => {}
                        _ => return Err(Refused::NoBackground),
                    }
                }
                let manifest = self.manifest;
                self.stage = Stage::Done(Ok(Found { manifest, entry }));
            }
            Stage::Done(_) => {}
        }
        Ok(None)
    }
}

impl Default for Probe {
    fn default() -> Self {
        Self::new()
    }
}
