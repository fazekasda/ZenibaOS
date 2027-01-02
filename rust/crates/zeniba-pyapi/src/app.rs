//! An app from its folder under [`ROOT`]: which folders are apps, what
//! `app.json` says and which [`App`] number stands for a folder (`DESIGN.md`
//! of this crate).
//!
//! Everything here is pure and of a fixed size, so the launcher can use it
//! without a process.

use zeniba_core::supervisor::App;

mod fat;
mod files;
mod manifest;
mod probe;
mod remote;
mod wait;

pub use fat::FatDrive;
pub use files::AppFiles;
pub use manifest::{MANIFEST_MAX, Manifest, Needs};
pub use probe::{Found, Probe, Probed};
pub use remote::{Ask, CHUNK, Call, Remote, Reply};
pub use wait::{DRIVE_MS, DriveWait};

/// The folder of the drive that holds the apps.
pub const ROOT: &str = "rust-apps";
/// The program of an app, in the order in which the names are looked for.
pub const ENTRIES: [&str; 2] = ["main.py", "main.mpy"];
/// Bytes of the name of a folder.
pub const FOLDER_MAX: usize = 51;
/// Bytes of the name of an app.
pub const NAME_MAX: usize = 32;
/// Bytes of the name of the file of a background program.
pub const FILE_MAX: usize = 32;
/// Folders that have a number while the system runs.
pub const APPS: usize = 64;

/// Why something is not an app, or cannot start.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Refused {
    FolderName,
    TooManyApps,
    ManifestSize,
    /// `app.json` is not JSON, from this line on.
    ManifestSyntax {
        line: u32,
    },
    ManifestNotObject,
    ManifestDepth,
    Name,
    Memory,
    Background,
    Needs,
    /// `background` names the program of the foreground.
    BackgroundIsMain,
    /// There is no `main.py` and no `main.mpy`.
    NoProgram,
    NoBackground,
    /// The drive failed, or a file changed while it was read.
    Drive,
    /// The drive did not answer within [`DRIVE_MS`].
    NoAnswer,
}

/// The text for the wearer.
impl core::fmt::Display for Refused {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.write_str(match self {
            Self::FolderName => "the folder name cannot be used",
            Self::TooManyApps => "too many app folders since the start, restart the badge",
            Self::ManifestSize => "app.json is longer than 1024 bytes",
            Self::ManifestSyntax { line } => {
                return write!(f, "app.json is not valid JSON, line {line}");
            }
            Self::ManifestNotObject => "app.json is not a JSON object",
            Self::ManifestDepth => "app.json is nested too deeply",
            Self::Name => "app.json: name must be 1 to 32 bytes of text",
            Self::Memory => "app.json: memory must be 16 to 8192 (KB)",
            Self::Background => {
                "app.json: background must be a file like service.py, ASCII, 32 bytes at most"
            }
            Self::Needs => "app.json: needs can list ethernet, ip and monitor",
            Self::BackgroundIsMain => "app.json: background cannot be main.py or main.mpy",
            Self::NoProgram => "the folder has no main.py and no main.mpy",
            Self::NoBackground => "app.json: the background file is missing",
            Self::Drive => "the drive could not be read",
            Self::NoAnswer => "the drive did not answer",
        })
    }
}

/// A short text in place.
#[derive(Clone, Copy)]
pub struct Text<const N: usize> {
    bytes: [u8; N],
    len: usize,
}

impl<const N: usize> Text<N> {
    const EMPTY: Self = Self {
        bytes: [0; N],
        len: 0,
    };

    /// `None` if it does not fit.
    fn new(text: &str) -> Option<Self> {
        let mut new = Self::EMPTY;
        new.bytes
            .get_mut(..text.len())?
            .copy_from_slice(text.as_bytes());
        new.len = text.len();
        Some(new)
    }

    pub fn as_str(&self) -> &str {
        let bytes = self.bytes.get(..self.len).unwrap_or_default();
        core::str::from_utf8(bytes).unwrap_or_default()
    }
}

impl<const N: usize> core::fmt::Debug for Text<N> {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        self.as_str().fmt(f)
    }
}

impl<const N: usize> PartialEq for Text<N> {
    fn eq(&self, other: &Self) -> bool {
        self.as_str() == other.as_str()
    }
}

impl<const N: usize> Eq for Text<N> {}

/// Whether a folder of [`ROOT`] with this name can be an app. Letters of ASCII,
/// digits, `-`, `_` and `.`, with no dot at either end: FAT drops one at the
/// end, and hosts hide what starts with one.
pub fn is_folder_name(name: &str) -> bool {
    (1..=FOLDER_MAX).contains(&name.len())
        && !name.starts_with('.')
        && !name.ends_with('.')
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.'))
}

/// Gives each folder its [`App`] number, the same one while the system runs.
/// Names are compared without case, as FAT does.
pub struct Apps {
    folders: [Text<FOLDER_MAX>; APPS],
    len: usize,
}

impl Apps {
    pub const fn new() -> Self {
        Self {
            folders: [Text::EMPTY; APPS],
            len: 0,
        }
    }

    /// From 1 up: 0 is the REPL, which is no app.
    pub fn number(&mut self, folder: &str) -> Result<App, Refused> {
        if !is_folder_name(folder) {
            return Err(Refused::FolderName);
        }
        let known = self
            .folders
            .iter()
            .take(self.len)
            .position(|known| known.as_str().eq_ignore_ascii_case(folder));
        let at = match known {
            Some(at) => at,
            None => {
                let free = self.folders.get_mut(self.len).ok_or(Refused::TooManyApps)?;
                *free = Text::new(folder).ok_or(Refused::FolderName)?;
                self.len += 1;
                self.len - 1
            }
        };
        Ok(App(at as u32 + 1))
    }

    /// The folder of a number, as it was first asked for.
    pub fn folder(&self, app: App) -> Option<&str> {
        let at = (app.0 as usize).checked_sub(1)?;
        let folder = self.folders.get(..self.len)?.get(at)?;
        Some(folder.as_str())
    }
}

impl Default for Apps {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod load_tests;
#[cfg(test)]
mod tests;
