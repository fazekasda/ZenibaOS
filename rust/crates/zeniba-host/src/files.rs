//! The files of the computer for the VM, with what the user of the program may
//! reach.

use std::collections::HashMap;
use std::ffi::OsStr;
use std::fs::{self, File, Metadata};
use std::io::{self, Read, Seek, SeekFrom};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;

use zeniba_py::{Answer, Files, Stat};

/// `EIO`, for a file that changed and where the system gives no number.
const EIO: i32 = 5;

/// What tells one content of a path from the next one.
#[derive(Clone, Copy, PartialEq, Eq)]
struct Stamp {
    device: u64,
    inode: u64,
    size: u64,
    modified: (i64, i64),
    changed: (i64, i64),
}

impl Stamp {
    fn of(found: &Metadata) -> Self {
        Self {
            device: found.dev(),
            inode: found.ino(),
            size: found.len(),
            modified: (found.mtime(), found.mtime_nsec()),
            changed: (found.ctime(), found.ctime_nsec()),
        }
    }
}

/// The VM asks for the size of a file and then for its pieces. A file that
/// changes in between would be compiled as a mixture, or cut off at its old
/// size, so the read of such a piece fails.
#[derive(Default)]
pub struct DiskFiles {
    /// Each file as `stat` last saw it. A program names few files, so nothing
    /// is taken out.
    seen: HashMap<Vec<u8>, Stamp>,
}

fn failed<T>(error: &io::Error) -> Answer<T> {
    Answer::Failed(error.raw_os_error().unwrap_or(EIO))
}

impl Files for DiskFiles {
    fn stat(&mut self, path: &[u8]) -> Answer<Stat> {
        match fs::metadata(OsStr::from_bytes(path)) {
            Ok(found) if found.is_dir() => Answer::Now(Stat::Folder),
            Ok(found) if found.is_file() => {
                self.seen.insert(path.to_vec(), Stamp::of(&found));
                // A size that no arena holds is one that is too large.
                let size = u32::try_from(found.len()).unwrap_or(u32::MAX);
                Answer::Now(Stat::File(size))
            }
            Ok(_) => Answer::Now(Stat::Missing),
            Err(error) if error.kind() == io::ErrorKind::NotFound => Answer::Now(Stat::Missing),
            Err(error) => failed(&error),
        }
    }

    fn read(&mut self, path: &[u8], offset: u32, into: &mut [u8]) -> Answer<usize> {
        let read = File::open(OsStr::from_bytes(path)).and_then(|mut file| {
            file.seek(SeekFrom::Start(offset.into()))?;
            let count = file.read(into)?;
            // Asked after the read, so that a change during it counts too.
            Ok((count, Stamp::of(&file.metadata()?)))
        });
        match read {
            Ok((count, now)) if self.seen.get(path).is_none_or(|seen| *seen == now) => {
                Answer::Now(count)
            }
            Ok(_) => Answer::Failed(EIO),
            Err(error) => failed(&error),
        }
    }
}

#[cfg(test)]
mod tests {
    use std::any::Any;
    use std::path::{Path, PathBuf};

    use zeniba_py::compile::parser::Input;
    use zeniba_py::{Frame, Host, Status, Value, Vm};

    use super::*;

    /// The files of the computer, with a change after the first piece.
    struct Changing {
        files: DiskFiles,
        change: Option<Box<dyn FnOnce()>>,
        output: Vec<u8>,
    }

    impl Files for Changing {
        fn stat(&mut self, path: &[u8]) -> Answer<Stat> {
            self.files.stat(path)
        }

        fn read(&mut self, path: &[u8], offset: u32, into: &mut [u8]) -> Answer<usize> {
            let answer = self.files.read(path, offset, into);
            if let Some(change) = self.change.take() {
                change();
            }
            answer
        }
    }

    impl Host for Changing {
        fn write(&mut self, bytes: &[u8]) {
            self.output.extend_from_slice(bytes);
        }

        fn platform(&self) -> &'static str {
            "linux"
        }

        fn files(&mut self) -> Option<&mut dyn Files> {
            Some(self)
        }

        fn as_any(&mut self) -> &mut dyn Any {
            self
        }

        fn as_any_ref(&self) -> &dyn Any {
            self
        }
    }

    struct Folder(PathBuf);

    impl Folder {
        fn new(name: &str) -> Self {
            let id = std::process::id();
            let path = std::env::temp_dir().join(format!("zeniba-files-{id}-{name}"));
            let _ = fs::remove_dir_all(&path);
            fs::create_dir(&path).unwrap();
            Self(path)
        }
    }

    impl Drop for Folder {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    /// A module of three pieces.
    fn module(value: u8) -> String {
        format!("{}value = {value}\n", "# padding\n".repeat(1000))
    }

    fn import_while(name: &str, change: impl FnOnce(&Path) + 'static) -> String {
        let folder = Folder::new(name);
        let file = folder.0.join("m.py");
        fs::write(&file, module(1)).unwrap();
        let mut host = Changing {
            files: DiskFiles::default(),
            change: Some(Box::new(move || change(&file))),
            output: Vec::new(),
        };
        let program = format!(
            "import sys\n\
             sys.path.insert(0, {:?})\n\
             try:\n    import m\n\
             except OSError as e:\n    print(e.errno, 'm' in sys.modules)\n\
             import m\n\
             print(m.value)\n",
            folder.0.to_str().unwrap()
        );
        let mut arena = vec![0; 64 * 1024];
        let mut stack = vec![Value::NONE; 1024];
        let mut frames = vec![Frame::default(); 64];
        let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut host).unwrap();
        vm.start_source(program.as_bytes(), "test.py", Input::File)
            .unwrap();
        loop {
            match vm.run(100) {
                Status::Spent => {}
                Status::Finished => break,
                other => panic!("{other:?}"),
            }
        }
        drop(vm);
        String::from_utf8(host.output).unwrap()
    }

    #[test]
    fn a_file_replaced_between_two_pieces_is_an_error() {
        let output = import_while("replaced", |file| {
            let next = file.with_extension("new");
            fs::write(&next, module(2)).unwrap();
            fs::rename(next, file).unwrap();
        });
        assert_eq!(output, "5 False\n2\n");
    }

    #[test]
    fn a_file_that_grows_between_two_pieces_is_an_error() {
        let output = import_while("grows", |file| {
            let mut text = module(1);
            text.push_str("value = 3\n");
            fs::write(file, text).unwrap();
        });
        assert_eq!(output, "5 False\n3\n");
    }
}
