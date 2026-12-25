//! The private volume: V1's littlefs, of which this image uses the folder
//! `/rust` and changes nothing outside it. The mount policy is that of
//! docs/storage.md, "Boot mount".

use core::ffi::CStr;
use core::fmt;

pub use zeniba_lfs::{Entry, Error, Memory};
use zeniba_lfs::{NAME_BYTES, Volume};

use crate::device::{Flash, PartDevice};
use crate::flash::{self, Part};

#[cfg(test)]
mod tests;

/// The one folder of the volume that is this image's.
const ROOT: &str = "rust";
/// Longest path below `/rust`, in bytes.
pub const PATH_BYTES: usize = 255;

/// Why the volume is not mounted. Nothing was written to it, except as
/// [`Failure::Format`] and [`Failure::New`] say.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Failure {
    /// It does not mount or cannot be listed, and it is not erased.
    Volume(Error),
    /// It does not mount, and reading it failed.
    Read(flash::Error),
    /// The erased partition could not be formatted. If it is now partly
    /// written, no later start formats it again. If the flash service refused
    /// the change, nothing was written and the next start tries again.
    Format(Error),
    /// The new filesystem does not mount.
    New(Error),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    Mounted,
    /// The partition was erased, and is now formatted and mounted.
    Formatted,
    Unmounted(Failure),
}

impl fmt::Display for State {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            State::Mounted => f.write_str("mounted"),
            State::Formatted => f.write_str("was blank, formatted and mounted"),
            State::Unmounted(Failure::Volume(error)) => {
                write!(f, "not mounted, left unchanged ({error:?})")
            }
            State::Unmounted(Failure::Read(error)) => {
                write!(f, "not mounted, left unchanged: reading failed ({error:?})")
            }
            State::Unmounted(Failure::Format(error)) => {
                write!(
                    f,
                    "not mounted: format of the blank partition failed ({error:?})"
                )
            }
            State::Unmounted(Failure::New(error)) => {
                write!(
                    f,
                    "not mounted: formatted, but it does not mount ({error:?})"
                )
            }
        }
    }
}

/// A path below `/rust` as littlefs takes it.
struct Path {
    bytes: [u8; ROOT.len() + 1 + PATH_BYTES + 1],
    len: usize,
}

impl Path {
    /// `relative` is names joined by `/`. Empty names `/rust` itself. A name
    /// is at most 255 bytes, and `.`, `..` and NUL are refused, so that no
    /// path leads out of `/rust`.
    fn new(relative: &str) -> Result<Self, Error> {
        if relative.len() > PATH_BYTES {
            return Err(Error::NameTooLong);
        }
        let names_ok = relative.is_empty()
            || relative.split('/').all(|name| {
                !matches!(name, "" | "." | "..")
                    && name.len() <= NAME_BYTES as usize
                    && !name.contains('\0')
            });
        if !names_ok {
            return Err(Error::Invalid);
        }
        let mut path = Self {
            bytes: [0; ROOT.len() + 1 + PATH_BYTES + 1],
            len: 0,
        };
        path.push(ROOT)?;
        if !relative.is_empty() {
            path.push("/")?;
            path.push(relative)?;
        }
        Ok(path)
    }

    /// As [`Path::new`] for a change, which `/rust` itself does not take.
    fn below(relative: &str) -> Result<Self, Error> {
        if relative.is_empty() {
            return Err(Error::Invalid);
        }
        Self::new(relative)
    }

    /// Keeps the last byte 0.
    fn push(&mut self, text: &str) -> Result<(), Error> {
        let end = self.len.saturating_add(text.len());
        let last = self.bytes.len() - 1;
        let to = self
            .bytes
            .get_mut(..last)
            .and_then(|b| b.get_mut(self.len..end));
        to.ok_or(Error::NameTooLong)?
            .copy_from_slice(text.as_bytes());
        self.len = end;
        Ok(())
    }

    fn get(&self) -> Result<&CStr, Error> {
        CStr::from_bytes_until_nul(&self.bytes).map_err(|_| Error::Invalid)
    }
}

/// The private volume and its state. All calls block, see `DESIGN.md`.
pub struct Private<'m, F: Flash> {
    volume: Volume<'m, PartDevice<F>>,
    state: State,
}

impl<'m, F: Flash> Private<'m, F> {
    /// Mounts the volume. It formats only a partition whose every byte reads
    /// as `0xFF`, and leaves any other that does not mount as it is.
    pub fn open(memory: &'m mut Memory, flash: F) -> Self {
        let device = PartDevice::new(flash, Part::Private);
        let blocks = device.blocks();
        let mut volume = Volume::new(memory, device, blocks);
        let state = boot(&mut volume);
        Self { volume, state }
    }

    pub fn state(&self) -> State {
        self.state
    }

    /// The last failure of the flash behind an [`Error::Io`].
    pub fn flash_error(&mut self) -> Option<flash::Error> {
        self.volume.device().last_error()
    }

    pub fn flash(&mut self) -> &mut F {
        self.volume.device().flash()
    }

    pub fn stat(&mut self, path: &str) -> Result<Entry, Error> {
        let path = Path::new(path)?;
        self.volume.stat(path.get()?)
    }

    /// Calls `visit` for each entry of a folder until it returns `false`.
    pub fn list(
        &mut self,
        path: &str,
        visit: impl FnMut(&[u8], Entry) -> bool,
    ) -> Result<(), Error> {
        let path = Path::new(path)?;
        self.volume.list(path.get()?, visit)
    }

    /// Reads a file from `offset` and returns the bytes read.
    pub fn read(&mut self, path: &str, offset: u32, out: &mut [u8]) -> Result<usize, Error> {
        let path = Path::below(path)?;
        self.volume.read(path.get()?, offset, out)
    }

    /// Replaces or makes a file. A power cut or a failure, such as
    /// [`Error::NoSpace`], leaves the old content or the new one. A new file can
    /// be left empty by either.
    pub fn write(&mut self, path: &str, data: &[u8]) -> Result<(), Error> {
        let path = Path::below(path)?;
        self.make_root()?;
        self.volume.write(path.get()?, data)
    }

    pub fn make_directory(&mut self, path: &str) -> Result<(), Error> {
        let path = Path::below(path)?;
        self.make_root()?;
        self.volume.make_directory(path.get()?)
    }

    /// Removes a file or an empty folder.
    pub fn remove(&mut self, path: &str) -> Result<(), Error> {
        let path = Path::below(path)?;
        self.volume.remove(path.get()?)
    }

    /// Renames in one step, over a file or an empty folder of the new name. A
    /// folder cannot move into itself: littlefs would lose it with all in it.
    pub fn rename(&mut self, from: &str, to: &str) -> Result<(), Error> {
        if to
            .strip_prefix(from)
            .is_some_and(|rest| rest.starts_with('/'))
        {
            return Err(Error::Invalid);
        }
        let from = Path::below(from)?;
        let to = Path::below(to)?;
        self.volume.rename(from.get()?, to.get()?)
    }

    /// Free blocks of 4 KB. littlefs walks the whole volume for this.
    pub fn free_blocks(&mut self) -> Result<u32, Error> {
        let used = self.volume.used_blocks()?;
        Ok(self.volume.device().blocks().saturating_sub(used))
    }

    /// `/rust` is made at the first change, not at the mount.
    fn make_root(&mut self) -> Result<(), Error> {
        match self.volume.make_directory(c"rust") {
            Ok(()) | Err(Error::Exists) => Ok(()),
            Err(error) => Err(error),
        }
    }
}

/// Mounted, and the root can be listed.
fn mount<F: Flash>(volume: &mut Volume<'_, PartDevice<F>>) -> Result<(), Error> {
    volume.mount()?;
    let listed = volume.list(c"/", |_, _| true);
    if listed.is_err() {
        let _ = volume.unmount();
    }
    listed
}

fn boot<F: Flash>(volume: &mut Volume<'_, PartDevice<F>>) -> State {
    let Err(failure) = mount(volume) else {
        return State::Mounted;
    };
    match volume.device().blank() {
        Ok(true) => {}
        Ok(false) => return State::Unmounted(Failure::Volume(failure)),
        Err(error) => return State::Unmounted(Failure::Read(error)),
    }
    if let Err(error) = volume.format() {
        return State::Unmounted(Failure::Format(error));
    }
    match mount(volume) {
        Ok(()) => State::Formatted,
        Err(error) => State::Unmounted(Failure::New(error)),
    }
}
