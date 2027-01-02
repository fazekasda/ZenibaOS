//! The public volume: the FAT that a host edits over USB and V1 shares. The
//! states and the mount policy are those of docs/volumes.md. A mount writes
//! nothing, and only [`Public::format`] erases.
//!
//! No handle of the driver outlives a call: [`Public::session`] mounts, runs
//! and writes everything back.

use core::fmt;
use core::sync::atomic::AtomicU32;

use hadris_fat::embedded::{MountToken, Options};
use hadris_fat::{FatKind, FatOptions};
use hadris_fat_raw::fold_unicode;
use hadris_fs::ErrorKind;

use self::cache::{Cache, Device, DeviceError, Driver};
pub use self::session::{Info, Marked, Session};
pub use hadris_fat::embedded::File;
pub use hadris_fs::OpenOptions;

use crate::device::{Flash, PartDevice};
use crate::flash::{self, Part, SECTOR};

mod cache;
mod check;
mod session;
#[cfg(test)]
mod tests;

/// Mount attempts for an error that can clear.
pub const ATTEMPTS: u8 = 3;
/// Folders of the root that this image may make, see [`Session::make_layout`].
pub const LAYOUT: [&str; 2] = ["rust-apps", "shared"];
/// Names of the root that are compared with each other.
const NAMES: usize = 512;

/// The memory the volume works in.
pub struct Memory {
    sector: [u8; SECTOR as usize],
    names: [u32; NAMES],
    /// The block that the driver read last.
    last: AtomicU32,
}

impl Memory {
    pub const fn new() -> Self {
        Self {
            sector: [0; SECTOR as usize],
            names: [0; NAMES],
            last: AtomicU32::new(0),
        }
    }
}

impl Default for Memory {
    fn default() -> Self {
        Self::new()
    }
}

/// Why the partition does not hold a volume to use.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Corrupt {
    /// Every byte of the boot sector is `0xFF`, as on a blank partition.
    Erased,
    /// The boot sector is zero, as an interrupted format leaves it.
    Zero,
    /// Unknown data, or a volume this driver refuses.
    NotFat,
    /// The root directory cannot be read through, or is damaged.
    Root,
    /// A name that no FAT implementation writes.
    Name,
    /// Two root entries that differ only in case.
    SameName,
    /// A file of the root larger than the partition.
    TooLarge,
    /// The format on request did not finish.
    Format,
}

impl Corrupt {
    fn reason(self) -> &'static str {
        match self {
            Corrupt::Erased => {
                "no FAT volume: the boot sector is erased (0xFF), as on a blank partition"
            }
            Corrupt::Zero => "no FAT volume: the boot sector is zero",
            Corrupt::NotFat => "no FAT volume this firmware can read",
            Corrupt::Root => "the root directory is damaged",
            Corrupt::Name => "invalid root entry name",
            Corrupt::SameName => "two root entries differ only in case",
            Corrupt::TooLarge => "a root file is larger than the partition",
            Corrupt::Format => "the format did not finish",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    Mounted {
        attempts: u8,
    },
    /// Reading failed on every attempt.
    Unreadable(flash::Error),
    Corrupt(Corrupt),
    /// A USB host owns the partition.
    Released,
    Unmounted,
}

impl fmt::Display for State {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            State::Mounted { attempts: 1 } => f.write_str("mounted"),
            State::Mounted { attempts } => write!(f, "mounted on attempt {attempts}"),
            State::Unreadable(error) => write!(
                f,
                "unreadable: I/O error on {ATTEMPTS} attempts ({error:?})"
            ),
            State::Corrupt(why) => write!(f, "corrupt: {}", why.reason()),
            State::Released => f.write_str("released"),
            State::Unmounted => f.write_str("unmounted"),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    NotMounted,
    NotFound,
    Exists,
    NotADirectory,
    IsADirectory,
    NotEmpty,
    NoSpace,
    NameTooLong,
    /// A name or a request that FAT cannot hold.
    Invalid,
    /// Both files of a session are open.
    TooManyOpen,
    /// The file is open.
    Busy,
    Corrupt,
    Flash(flash::Error),
    Other,
}

impl From<hadris_fs::Error<DeviceError>> for Error {
    fn from(error: hadris_fs::Error<DeviceError>) -> Self {
        if let Some(DeviceError(cause)) = error.device_error() {
            return Error::Flash(*cause);
        }
        match error.kind() {
            ErrorKind::NotFound => Error::NotFound,
            ErrorKind::AlreadyExists => Error::Exists,
            ErrorKind::NotADirectory => Error::NotADirectory,
            ErrorKind::IsADirectory => Error::IsADirectory,
            ErrorKind::DirectoryNotEmpty => Error::NotEmpty,
            ErrorKind::NoSpace => Error::NoSpace,
            ErrorKind::NameTooLong => Error::NameTooLong,
            ErrorKind::InvalidInput => Error::Invalid,
            ErrorKind::LimitExceeded => Error::TooManyOpen,
            ErrorKind::Busy => Error::Busy,
            ErrorKind::Corrupt => Error::Corrupt,
            _ => Error::Other,
        }
    }
}

pub struct Public<'m, F> {
    cache: Cache<'m, F>,
    names: &'m mut [u32; NAMES],
    last: &'m AtomicU32,
    state: State,
}

impl<'m, F: Flash> Public<'m, F> {
    /// The volume, not yet mounted.
    pub fn new(memory: &'m mut Memory, flash: F) -> Self {
        let part = PartDevice::new(flash, Part::Public);
        Self {
            cache: Cache::new(part, &mut memory.sector, &memory.last),
            names: &mut memory.names,
            last: &memory.last,
            state: State::Unmounted,
        }
    }

    pub fn state(&self) -> State {
        self.state
    }

    pub fn flash(&mut self) -> &mut F {
        self.cache.part.flash()
    }

    /// Checks the volume and takes it into use. Writes nothing.
    pub fn mount(&mut self) -> State {
        let mut state = State::Unmounted;
        for attempt in 1..=ATTEMPTS {
            self.cache.reset();
            self.cache.part.take_error();
            let checked = check::volume(&mut self.cache, self.names);
            state = match (checked, self.cache.part.take_error()) {
                (Ok(()), _) => State::Mounted { attempts: attempt },
                (Err(_), Some(error)) => State::Unreadable(error),
                (Err(why), None) => State::Corrupt(why),
            };
            if !matches!(state, State::Unreadable(_)) {
                break;
            }
        }
        self.state = state;
        state
    }

    /// Stops using the volume. A released one stays the host's.
    pub fn unmount(&mut self) {
        self.cache.reset();
        if self.state != State::Released {
            self.state = State::Unmounted;
        }
    }

    /// Gives the partition up, for a USB host. Until [`Public::mount`] every
    /// call answers [`Error::NotMounted`].
    pub fn release(&mut self) {
        self.cache.reset();
        self.state = State::Released;
    }

    /// Runs `calls` on the volume. When it returns, all it changed is on the
    /// flash, or an error says that it is not.
    pub fn session<T>(
        &mut self,
        calls: impl FnOnce(&mut Session<'_>) -> Result<T, Error>,
    ) -> Result<T, Error> {
        self.bounded_session(u32::MAX, calls)
    }

    /// A [`Public::session`] that fails once it has read `blocks` blocks of
    /// 512 bytes, so that it takes a bounded time. For one that only reads: a
    /// write would stop in the middle of a change.
    pub fn bounded_session<T>(
        &mut self,
        blocks: u32,
        calls: impl FnOnce(&mut Session<'_>) -> Result<T, Error>,
    ) -> Result<T, Error> {
        if !matches!(self.state, State::Mounted { .. }) {
            return Err(Error::NotMounted);
        }
        self.cache.reset();
        self.cache.limit(blocks);
        let mut token = MountToken::new();
        let device: &mut Device<'_> = &mut self.cache;
        // Names compare as in V1, which folds more than ASCII.
        let options = Options::new().with_fold(fold_unicode);
        let fat = Driver::mount_with(device, &mut token, options)
            .map_err(|failed| Error::from(failed.into_error()))?;
        let mut session = Session::new(fat, self.last);
        let value = calls(&mut session);
        // Also after a failed call: it finishes what that call left behind.
        let synced = session.finish();
        let written = self.cache.commit().map_err(Error::Flash);
        // A write that failed counts, whatever the calls made of it.
        written?;
        let value = value?;
        synced?;
        Ok(value)
    }

    /// Erases the public volume and makes an empty FAT12 as V1 does, then
    /// mounts it. The order is that of docs/volumes.md: the boot sector is
    /// zeroed first and written last, so that a format that stops early does
    /// not mount. A released volume is the host's and is refused.
    pub fn format(&mut self, serial: u32) -> Result<(), Error> {
        if self.state == State::Released {
            return Err(Error::NotMounted);
        }
        self.state = State::Unmounted;
        let made = self.make_filesystem(serial);
        if let Err(error) = made {
            self.cache.reset();
            self.state = State::Corrupt(Corrupt::Format);
            return Err(error);
        }
        match self.mount() {
            State::Mounted { .. } => Ok(()),
            State::Unreadable(error) => Err(Error::Flash(error)),
            _ => Err(Error::Corrupt),
        }
    }

    fn make_filesystem(&mut self, serial: u32) -> Result<(), Error> {
        self.cache.set_start(0);
        self.cache.zero_boot_sector().map_err(Error::Flash)?;
        self.cache.hold_boot();
        let options = FatOptions::new()
            .with_kind(FatKind::Fat12)
            .with_sector_size(SECTOR)
            .with_cluster_size(SECTOR)
            .with_fat_count(1)
            .with_root_entries(NAMES as u16)
            .with_serial(serial);
        hadris_fat::sync::format(&mut self.cache, &options)?;
        self.cache.release_boot().map_err(Error::Flash)
    }
}
