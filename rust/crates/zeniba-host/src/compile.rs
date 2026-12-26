//! Python source to an `.mpy` image. Until our compiler is there (RS15), the
//! stock `mpy-cross` that `MICROPY_MPYCROSS` names does it, and [`compile`] is
//! the one place that knows.

use std::ffi::OsStr;
use std::fs::{self, DirBuilder};
use std::io;
use std::os::unix::fs::DirBuilderExt;
use std::path::{Path, PathBuf};
use std::process::Command;

pub enum Input<'a> {
    File(&'a Path),
    /// The text of `-c`.
    Command(&'a OsStr),
}

pub enum CompileError {
    NoCompiler,
    /// What the compiler wrote about the source.
    Refused(Vec<u8>),
    Io(io::Error),
}

impl From<io::Error> for CompileError {
    fn from(error: io::Error) -> Self {
        Self::Io(error)
    }
}

/// A folder of our own for the files of one compilation, removed with them.
struct Scratch(PathBuf);

impl Scratch {
    fn new() -> io::Result<Self> {
        let base = std::env::temp_dir();
        let pid = std::process::id();
        // A name that is taken, as by a run that was killed, is left alone.
        for n in 0..100 {
            let folder = base.join(format!("zeniba-host-{pid}-{n}"));
            match DirBuilder::new().mode(0o700).create(&folder) {
                Ok(()) => return Ok(Self(folder)),
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {}
                Err(e) => return Err(e),
            }
        }
        Err(io::ErrorKind::AlreadyExists.into())
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        // Nothing is left to do about a failure.
        let _ = fs::remove_dir_all(&self.0);
    }
}

pub fn compile(input: Input<'_>, optimise: u8) -> Result<Vec<u8>, CompileError> {
    let compiler = std::env::var_os("MICROPY_MPYCROSS").ok_or(CompileError::NoCompiler)?;
    let scratch = Scratch::new()?;
    let image = scratch.0.join("out.mpy");
    let mut command = Command::new(compiler);
    command.arg("-o").arg(&image);
    command.args(["-X", "emit=bytecode"]);
    if optimise != 0 {
        command.arg(format!("-O{optimise}"));
    }
    match input {
        // The name in tracebacks is the path as it was given, as in MicroPython.
        Input::File(path) => command.arg("--").arg(path),
        Input::Command(text) => {
            let source = scratch.0.join("command.py");
            fs::write(&source, text.as_encoded_bytes())?;
            command.args(["-s", "<stdin>", "--"]).arg(source)
        }
    };
    let output = command.output()?;
    if !output.status.success() {
        let mut text = output.stdout;
        text.extend(output.stderr);
        return Err(CompileError::Refused(text));
    }
    Ok(fs::read(&image)?)
}
