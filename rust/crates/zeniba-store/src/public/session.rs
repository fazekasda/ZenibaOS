//! The file operations, on one mounted volume.

use core::ops::ControlFlow;

use hadris_fat::embedded::{Dir, File};
use hadris_fs::{DirCursor, FileType, OpenOptions, SeekFrom};

use super::cache::Driver;
use super::{Error, LAYOUT};

/// The name a file is written under before it takes its own.
const TEMPORARY: &str = ".zeniba.tmp";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Info {
    pub directory: bool,
    pub size: u64,
}

/// The volume for the calls of one [`super::Public::session`].
///
/// A path is names joined by `/`, from the root, with no leading or trailing
/// slash. The root is `""`. Names are compared as V1 compares them, with the
/// case of ASCII letters folded and everything else exact.
pub struct Session<'s> {
    fat: Driver<'s>,
}

/// The folder and the last name of a path below the root.
fn split(path: &str) -> Result<(&str, &str), Error> {
    let (folders, name) = path.rsplit_once('/').unwrap_or(("", path));
    if matches!(name, "" | "." | "..") || path.starts_with('/') {
        return Err(Error::Invalid);
    }
    Ok((folders, name))
}

impl<'s> Session<'s> {
    pub(super) fn new(fat: Driver<'s>) -> Self {
        Self { fat }
    }

    pub(super) fn finish(mut self) -> Result<(), Error> {
        Ok(self.fat.sync()?)
    }

    fn folder(&mut self, path: &str) -> Result<Dir, Error> {
        let mut dir = self.fat.root();
        if path.is_empty() {
            return Ok(dir);
        }
        for name in path.split('/') {
            if matches!(name, "" | "." | "..") {
                return Err(Error::Invalid);
            }
            dir = self.fat.open_dir(dir, name)?;
        }
        Ok(dir)
    }

    fn parent<'p>(&mut self, path: &'p str) -> Result<(Dir, &'p str), Error> {
        let (folders, name) = split(path)?;
        Ok((self.folder(folders)?, name))
    }

    /// Calls `each` with the UTF-16 name of every entry, until it returns
    /// `false`. A name that a host wrote is as the host stored it, so it need
    /// not be valid UTF-16, and then no call here can name the entry.
    pub fn list(
        &mut self,
        path: &str,
        mut each: impl FnMut(&[u16], Info) -> bool,
    ) -> Result<(), Error> {
        let dir = self.folder(path)?;
        self.fat.list(dir, DirCursor::START, |entry| {
            let info = Info {
                directory: entry.is_dir(),
                size: entry.len(),
            };
            match each(entry.name_utf16(), info) {
                true => ControlFlow::Continue(()),
                false => ControlFlow::Break(()),
            }
        })?;
        Ok(())
    }

    pub fn stat(&mut self, path: &str) -> Result<Info, Error> {
        if path.is_empty() {
            return Ok(Info {
                directory: true,
                size: 0,
            });
        }
        let (dir, name) = self.parent(path)?;
        let found = self.fat.metadata(dir, name)?;
        Ok(Info {
            directory: found.file_type() == FileType::Dir,
            size: found.len(),
        })
    }

    /// Opens a file. Two can be open at a time.
    pub fn open(&mut self, path: &str, options: OpenOptions) -> Result<File<'s>, Error> {
        let (dir, name) = self.parent(path)?;
        Ok(self.fat.open(dir, name, options)?)
    }

    /// Makes an empty file.
    pub fn create(&mut self, path: &str) -> Result<(), Error> {
        let file = self.open(path, OpenOptions::new().write().create_new())?;
        self.close(file)
    }

    /// Moves the position of `file` to `offset` from its start.
    pub fn seek(&mut self, file: &File<'s>, offset: u64) -> Result<(), Error> {
        self.fat.seek(file, SeekFrom::Start(offset))?;
        Ok(())
    }

    /// Reads at the position and returns how much, 0 at the end.
    pub fn read(&mut self, file: &File<'s>, out: &mut [u8]) -> Result<usize, Error> {
        Ok(self.fat.read(file, out)?)
    }

    /// Writes all of `data` at the position.
    pub fn write(&mut self, file: &File<'s>, mut data: &[u8]) -> Result<(), Error> {
        while !data.is_empty() {
            let count = self.fat.write(file, data)?;
            data = data.get(count..).ok_or(Error::Other)?;
            if count == 0 {
                return Err(Error::NoSpace);
            }
        }
        Ok(())
    }

    pub fn close(&mut self, file: File<'s>) -> Result<(), Error> {
        Ok(self.fat.close(file)?)
    }

    /// Removes a file or an empty folder.
    pub fn remove(&mut self, path: &str) -> Result<(), Error> {
        let (dir, name) = self.parent(path)?;
        if self.fat.metadata(dir, name)?.file_type() == FileType::Dir {
            self.fat.remove_dir(dir, name)?;
        } else {
            self.fat.remove_file(dir, name)?;
        }
        Ok(())
    }

    pub fn make_directory(&mut self, path: &str) -> Result<(), Error> {
        let (dir, name) = self.parent(path)?;
        self.fat.create_dir(dir, name)?;
        Ok(())
    }

    /// Renames or moves. A file that has the new name is replaced, and so is
    /// an empty folder by a folder.
    pub fn rename(&mut self, from: &str, to: &str) -> Result<(), Error> {
        let (from_dir, from) = self.parent(from)?;
        let (to_dir, to) = self.parent(to)?;
        self.fat.rename(from_dir, from, to_dir, to)?;
        Ok(())
    }

    /// Writes the whole of a file, new or not, so that a power cut leaves the
    /// old content or the new one: the content goes to a temporary name in the
    /// same folder, which then replaces `path`. `DESIGN.md` has the order of
    /// the writes and where it can leave both names.
    pub fn replace(&mut self, path: &str, data: &[u8]) -> Result<(), Error> {
        let (dir, name) = self.parent(path)?;
        match self.fat.metadata(dir, name).map_err(Error::from) {
            Ok(found) if found.file_type() == FileType::Dir => return Err(Error::IsADirectory),
            Ok(_) | Err(Error::NotFound) => {}
            Err(error) => return Err(error),
        }
        self.discard(dir)?;
        let file = self
            .fat
            .open(dir, TEMPORARY, OpenOptions::new().write().create_new())?;
        let written = self.write(&file, data);
        let closed = self.close(file);
        if let Err(error) = written.and(closed) {
            // The first error counts, and the next replace removes what stays.
            let _ = self.discard(dir);
            return Err(error);
        }
        self.fat.rename(dir, TEMPORARY, dir, name)?;
        Ok(())
    }

    /// Removes the temporary file of `dir`, if there is one.
    fn discard(&mut self, dir: Dir) -> Result<(), Error> {
        match self.fat.remove_file(dir, TEMPORARY).map_err(Error::from) {
            Ok(()) | Err(Error::NotFound) => Ok(()),
            Err(error) => Err(error),
        }
    }

    pub fn free_bytes(&mut self) -> Result<u64, Error> {
        self.fat.stats()?.free_bytes().ok_or(Error::Other)
    }

    /// Makes the folders of [`LAYOUT`] that the root has no entry for.
    pub fn make_layout(&mut self) -> Result<(), Error> {
        for name in LAYOUT {
            match self.stat(name) {
                Ok(_) => {}
                Err(Error::NotFound) => self.make_directory(name)?,
                Err(error) => return Err(error),
            }
        }
        Ok(())
    }
}
