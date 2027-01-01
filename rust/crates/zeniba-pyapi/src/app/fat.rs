//! The public FAT volume as a drive. It answers at once, so it belongs to
//! whoever may call the volume (`DESIGN.md` of `zeniba-store`).

use zeniba_py::{Answer, Files, Stat};
use zeniba_store::device::Flash;
use zeniba_store::public::{Error, OpenOptions, Public, Session};

const ENOENT: i32 = 2;
const EIO: i32 = 5;

/// The volume, with paths from its root.
pub struct FatDrive<'m, F>(pub Public<'m, F>);

impl<F: Flash> FatDrive<'_, F> {
    fn session<T>(
        &mut self,
        path: &[u8],
        calls: impl FnOnce(&mut Session<'_>, &str) -> Result<T, Error>,
    ) -> Result<T, Error> {
        let path = core::str::from_utf8(path).map_err(|_| Error::Invalid)?;
        self.0.session(|volume| calls(volume, path))
    }
}

/// Whether the error says that there is nothing at the path.
fn missing(error: &Error) -> bool {
    matches!(
        error,
        Error::NotFound | Error::NotADirectory | Error::Invalid
    )
}

impl<F: Flash> Files for FatDrive<'_, F> {
    fn stat(&mut self, path: &[u8]) -> Answer<Stat> {
        let found = self.session(path, |volume, path| {
            Ok(match volume.stat(path)?.directory {
                true => Stat::Folder,
                false => {
                    let (size, mark) = volume.version(path)?;
                    Stat::File { size, mark }
                }
            })
        });
        match found {
            Ok(found) => Answer::Now(found),
            Err(error) if missing(&error) => Answer::Now(Stat::Missing),
            Err(_) => Answer::Failed(EIO),
        }
    }

    fn read(&mut self, path: &[u8], mark: u32, offset: u32, into: &mut [u8]) -> Answer<usize> {
        let read = self.session(path, |volume, path| {
            if volume.version(path)?.1 != mark {
                return Ok(None);
            }
            let file = volume.open(path, OpenOptions::new().read())?;
            let read = volume
                .seek(&file, offset.into())
                .and_then(|()| volume.read(&file, into));
            volume.close(file)?;
            read.map(Some)
        });
        match read {
            Ok(Some(count)) => Answer::Now(count),
            Err(error) if missing(&error) => Answer::Failed(ENOENT),
            Ok(None) | Err(_) => Answer::Failed(EIO),
        }
    }
}
