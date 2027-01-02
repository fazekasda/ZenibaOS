//! What a program of an app reaches of the drive. Every path that it names
//! goes through [`AppFiles::full`], which is the only place that gives rights.

use zeniba_py::{Answer, Files, Stat};

use super::{FOLDER_MAX, ROOT, Refused, Text, is_folder_name};

const EACCES: i32 = 13;
/// `rust-apps/`, a folder name and `/`, and the longest path of the VM.
pub(super) const FULL: usize = ROOT.len() + FOLDER_MAX + 2 + 512;
const HOME: usize = ROOT.len() + 1 + FOLDER_MAX;

/// The files of one app: its own folder of the drive `D`, which takes paths
/// from the root of the drive. The folder is also the current directory.
pub struct AppFiles<D> {
    /// `rust-apps/<folder>`.
    home: Text<HOME>,
    pub drive: D,
}

impl<D: Files> AppFiles<D> {
    pub fn new(drive: D, folder: &str) -> Result<Self, Refused> {
        let mut home = Text::<HOME>::EMPTY;
        let parts = [ROOT, "/", folder];
        for part in parts {
            let end = home.len + part.len();
            let to = home.bytes.get_mut(home.len..end);
            to.ok_or(Refused::FolderName)?
                .copy_from_slice(part.as_bytes());
            home.len = end;
        }
        match is_folder_name(folder) {
            true => Ok(Self { home, drive }),
            false => Err(Refused::FolderName),
        }
    }

    /// The path on the drive of a path that the program names, `None` if the
    /// app may not read there. A path is relative to the folder of the app.
    /// `.` and empty parts say nothing. Refused are absolute paths, `..`, and
    /// what a FAT driver could read as something else: `\`, `:`, control
    /// characters and a dot or space at the end of a part.
    fn full<'a>(&self, path: &[u8], into: &'a mut [u8; FULL]) -> Option<&'a [u8]> {
        if path.starts_with(b"/") || core::str::from_utf8(path).is_err() {
            return None;
        }
        let mut len = self.home.len;
        into.get_mut(..len)?
            .copy_from_slice(self.home.as_str().as_bytes());
        for part in path.split(|&b| b == b'/') {
            if matches!(part, b"" | b".") {
                continue;
            }
            let odd = |&b: &u8| b < 0x20 || matches!(b, 0x7F | b'\\' | b':');
            if part.iter().any(odd) || part.ends_with(b".") || part.ends_with(b" ") {
                return None;
            }
            *into.get_mut(len)? = b'/';
            let end = len + 1 + part.len();
            into.get_mut(len + 1..end)?.copy_from_slice(part);
            len = end;
        }
        into.get(..len)
    }
}

impl<D: Files> Files for AppFiles<D> {
    fn resume(&mut self, operation: Option<u32>) {
        self.drive.resume(operation);
    }

    fn stat(&mut self, path: &[u8]) -> Answer<Stat> {
        let mut into = [0; FULL];
        match self.full(path, &mut into) {
            Some(full) => self.drive.stat(full),
            None => Answer::Now(Stat::Missing),
        }
    }

    fn read(&mut self, path: &[u8], mark: u32, offset: u32, into: &mut [u8]) -> Answer<usize> {
        let mut full = [0; FULL];
        match self.full(path, &mut full) {
            Some(full) => self.drive.read(full, mark, offset, into),
            None => Answer::Failed(EACCES),
        }
    }
}
