//! The file operations, on one mounted volume.

use core::sync::atomic::{AtomicU32, Ordering};
use core::ops::ControlFlow;

use hadris_fat::embedded::{Dir, File};
use hadris_fat_raw::fold_unicode;
use hadris_fs::{DirCursor, ErrorKind, FileType, OpenOptions, SeekFrom};

use super::cache::Driver;
use super::{Error, LAYOUT};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Info {
    pub directory: bool,
    pub size: u64,
}

/// What [`Session::open_marked`] finds.
#[derive(Debug)]
pub enum Marked<'s> {
    Folder,
    File {
        file: File<'s>,
        size: u32,
        mark: u32,
    },
}

/// The volume for the calls of one [`super::Public::session`].
///
/// A path is names joined by `/`, from the root, with no leading or trailing
/// slash. The root is `""`. Names are compared as V1 compares them, without
/// case.
pub struct Session<'s> {
    fat: Driver<'s>,
    last: &'s AtomicU32,
}

/// Whether every name of `path` can be one.
fn check(path: &str) -> Result<(), Error> {
    match path
        .split('/')
        .any(|name| matches!(name, "" | "." | "..") || name.contains('\0'))
    {
        true => Err(Error::Invalid),
        false => Ok(()),
    }
}

/// Whether `to` names something below `from`.
fn inside(from: &str, to: &str) -> bool {
    to.split('/').count() > from.split('/').count()
        && from.split('/').zip(to.split('/')).all(|(a, b)| {
            a.encode_utf16()
                .map(fold_unicode)
                .eq(b.encode_utf16().map(fold_unicode))
        })
}

/// The folder and the last name of a path below the root.
fn split(path: &str) -> Result<(&str, &str), Error> {
    check(path)?;
    Ok(path.rsplit_once('/').unwrap_or(("", path)))
}

impl<'s> Session<'s> {
    pub(super) fn new(fat: Driver<'s>, last: &'s AtomicU32) -> Self {
        Self { fat, last }
    }

    pub(super) fn finish(mut self) -> Result<(), Error> {
        Ok(self.fat.sync()?)
    }

    fn folder(&mut self, path: &str) -> Result<Dir, Error> {
        let mut dir = self.fat.root();
        if path.is_empty() {
            return Ok(dir);
        }
        check(path)?;
        for name in path.split('/') {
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

    /// What is at `path`, and of a file the file itself, opened to read, with
    /// its size and a number of 30 bits for what it holds now, from its first
    /// cluster, its size and the time of its folder entry. The caller closes
    /// it.
    ///
    /// The time has steps of 2 s, and a writer without a clock leaves it the
    /// same, so a file that is rewritten in place at its old size can keep its
    /// number.
    pub fn open_marked(&mut self, path: &str) -> Result<Marked<'s>, Error> {
        if path.is_empty() {
            return Ok(Marked::Folder);
        }
        let (dir, name) = self.parent(path)?;
        let found = self.fat.metadata(dir, name)?;
        if found.file_type() == FileType::Dir {
            return Ok(Marked::Folder);
        }
        let size = u32::try_from(found.len()).map_err(|_| Error::Other)?;
        let time = found.modified().map_or(0, |time| time.unix_seconds());
        let file = self.fat.open(dir, name, OpenOptions::new().read())?;
        // The driver does not say where a file begins, and its `extents` walks
        // a whole run of clusters. A read of one byte asks the device for the
        // first block: after the open, the driver holds a block of the folder.
        let start = match size {
            0 => 0,
            _ => {
                let read = self
                    .fat
                    .read(&file, &mut [0])
                    .and_then(|_| self.fat.seek(&file, SeekFrom::Start(0)));
                if let Err(error) = read {
                    self.close(file)?;
                    return Err(error.into());
                }
                self.last.load(Ordering::Relaxed)
            }
        };
        // FNV-1a.
        let mut hash = 0x811C_9DC5_u32;
        for byte in start
            .to_le_bytes()
            .into_iter()
            .chain(size.to_le_bytes())
            .chain(time.to_le_bytes())
        {
            hash = (hash ^ u32::from(byte)).wrapping_mul(0x0100_0193);
        }
        let mark = (hash ^ (hash >> 30)) & 0x3FFF_FFFF;
        Ok(Marked::File { file, size, mark })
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

    /// Renames or moves, as V1's `os.rename`: a file that has the new name is
    /// removed first, and a folder is never replaced. So no power cut leaves two
    /// entries of one name, but one can leave the new name missing while the old
    /// one is still there. A change of case is not a replacement. It needs one of
    /// the two file slots.
    pub fn rename(&mut self, from: &str, to: &str) -> Result<(), Error> {
        if inside(from, to) {
            return Err(Error::Invalid);
        }
        let (from_dir, from_name) = self.parent(from)?;
        let (to_dir, to_name) = self.parent(to)?;
        let source = self.fat.metadata(from_dir, from_name)?.file_type();
        match self.fat.metadata(to_dir, to_name).map_err(Error::from) {
            Ok(target) if target.file_type() == FileType::Dir => {
                // The same first cluster is the same folder.
                let same = source == FileType::Dir
                    && self.fat.open_dir(from_dir, from_name)?
                        == self.fat.open_dir(to_dir, to_name)?;
                if !same {
                    return Err(match source {
                        FileType::Dir => Error::Exists,
                        _ => Error::IsADirectory,
                    });
                }
            }
            Ok(_) if source == FileType::Dir => self.fat.remove_file(to_dir, to_name)?,
            Ok(_) => self.remove_other((from_dir, from_name), (to_dir, to_name))?,
            Err(Error::NotFound) => {}
            Err(error) => return Err(error),
        }
        self.fat.rename(from_dir, from_name, to_dir, to_name)?;
        Ok(())
    }

    /// Removes the file `to`, unless it is the entry `from`.
    fn remove_other(
        &mut self,
        (from_dir, from): (Dir, &str),
        (to_dir, to): (Dir, &str),
    ) -> Result<(), Error> {
        // The driver refuses to remove an open file, so the source stays
        // whatever name `to` reaches it by.
        let open = self.fat.open(from_dir, from, OpenOptions::new().read())?;
        let removed = match self.fat.remove_file(to_dir, to) {
            Err(error) if error.kind() == ErrorKind::Busy => Ok(()),
            other => other.map_err(Error::from),
        };
        removed.and(self.close(open))
    }

    /// Writes the whole of a file, new or not, by emptying and rewriting it in
    /// place, as V1's programs do. It is **not** atomic: after a power cut or a
    /// failure the file can hold its old content, nothing, or the new content.
    /// `DESIGN.md` has the cut points.
    pub fn replace(&mut self, path: &str, data: &[u8]) -> Result<(), Error> {
        let file = self.open(path, OpenOptions::new().write().create().truncate())?;
        let written = self.write(&file, data);
        let closed = self.close(file);
        written.and(closed)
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
