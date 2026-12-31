//! Python source to an `.mpy` image outside the VM. The VM compiles sources
//! itself. [`compile`] asks the stock `mpy-cross` that `MICROPY_MPYCROSS`
//! names, to compare the two, and [`ours`] makes the image that our compiler
//! would give the loader, to write it into a file.

use std::ffi::OsStr;
use std::fs::{self, DirBuilder};
use std::io;
use std::os::unix::fs::DirBuilderExt;
use std::path::{Path, PathBuf};
use std::process::Command;

use zeniba_py::compile::codegen::{Compiled, compile_step, new_compiler};
use zeniba_py::compile::parser::{Input as Kind, Parsed, new_parser, parse_step};
use zeniba_py::heap::Heap;
use zeniba_py::names::Names;
use zeniba_py::string;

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

/// The arena of [`ours`], the largest that the VM takes.
const WORDS: usize = 1 << 21;

/// The image of a source with our compiler, `None` when it has none: the VM
/// then says why.
pub fn ours(source: &[u8], file: &str) -> Option<Vec<u8>> {
    let mut arena = vec![0; WORDS];
    let mut heap = Heap::new(&mut arena).ok()?;
    let mut names = Names::new();
    let source = string::new_bytes(&mut heap, source).ok()?;
    let file = string::new_str(&mut heap, file.as_bytes()).ok()??;
    let parser = new_parser(&mut heap, source, Kind::File).ok()?;
    let root = loop {
        match parse_step(&mut heap, &mut names, parser, &mut u32::MAX.clone()).ok()? {
            Parsed::More => {}
            Parsed::Done(root) => break root,
            Parsed::Failed { .. } => return None,
        }
    };
    let compiler = new_compiler(&mut heap, root, file, Kind::File).ok()?;
    loop {
        match compile_step(&mut heap, compiler, &mut u32::MAX.clone()).ok()? {
            Compiled::More => {}
            Compiled::Done(image) => return heap.bytes(image).ok().map(<[u8]>::to_vec),
            Compiled::Failed { .. } => return None,
        }
    }
}
