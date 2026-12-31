//! The arguments of MicroPython's Unix program (`ports/unix/main.c`), as far as
//! `tests/run-tests.py` and its `# cmdline:` lines use them.

use std::ffi::{OsStr, OsString};
use std::path::PathBuf;

/// The arena of a foreground app, the plan's table of PSRAM.
pub const DEFAULT_HEAP_BYTES: usize = 2048 * 1024;
/// Fuel of one `Vm::run`, unless `-X fuel=N` says else.
pub const DEFAULT_FUEL: u32 = 10_000;

#[derive(Debug, PartialEq, Eq)]
pub enum Source {
    /// A `.py` or `.mpy` file.
    File(PathBuf),
    /// `-m`.
    Module(String),
    /// `-c`.
    Command(OsString),
}

/// What compiles a source file or the text of `-c`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Compiler {
    /// Ours, in the VM.
    Zeniba,
    /// The stock `mpy-cross`, `-X compiler=mpy-cross`.
    MpyCross,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Options {
    pub source: Source,
    pub heap_bytes: usize,
    /// The level of `-O`, which only the compiler uses.
    pub optimise: u8,
    pub compiler: Compiler,
    /// `-X write-mpy=FILE`: where the image of our compiler goes before it is
    /// run.
    pub write_mpy: Option<PathBuf>,
    pub fuel: u32,
    /// `-X gc-every-step`: a collection starts after each step, so that a
    /// value that nothing roots is found.
    pub gc_every_step: bool,
    /// What follows the script, the module or the command, for `sys.argv`.
    pub rest: Vec<OsString>,
}

#[derive(Debug, PartialEq, Eq)]
pub enum ArgsError {
    /// What `main.c` answers with "Invalid command line arguments".
    Invalid,
    /// An argument that MicroPython takes and this program cannot follow.
    Unsupported(&'static str),
    /// Nothing to run. MicroPython starts its REPL here.
    NoScript,
}

impl ArgsError {
    pub fn message(&self) -> &str {
        match self {
            Self::Invalid => "Invalid command line arguments.",
            Self::Unsupported(text) => text,
            Self::NoScript => "no script given, and there is no REPL",
        }
    }
}

/// The arguments without the name of the program.
pub fn parse(args: impl IntoIterator<Item = OsString>) -> Result<Options, ArgsError> {
    let mut args = args.into_iter();
    let mut heap_bytes = DEFAULT_HEAP_BYTES;
    let mut optimise = 0;
    let mut level_given = false;
    let mut fuel = DEFAULT_FUEL;
    let mut compiler = Compiler::Zeniba;
    let mut write_mpy = None;
    let mut gc_every_step = false;
    let source = loop {
        let Some(arg) = args.next() else {
            return Err(ArgsError::NoScript);
        };
        let bytes = arg.as_encoded_bytes();
        if !bytes.starts_with(b"-") {
            break Source::File(PathBuf::from(arg));
        }
        match bytes {
            b"-c" => break Source::Command(args.next().ok_or(ArgsError::Invalid)?),
            b"-m" => {
                let name = args.next().ok_or(ArgsError::Invalid)?;
                break Source::Module(name.into_string().map_err(|_| ArgsError::Invalid)?);
            }
            b"-i" => {
                return Err(ArgsError::Unsupported(
                    "-i needs a REPL, which there is not",
                ));
            }
            b"-v" => {}
            b"-X" => {
                let value = args.next().ok_or(ArgsError::Invalid)?;
                let value = OsStr::to_str(&value).ok_or(ArgsError::Invalid)?;
                match value.split_once('=') {
                    None if value == "realtime" => {}
                    Some(("emit", "bytecode")) => {}
                    Some(("compiler", "mpy-cross")) => compiler = Compiler::MpyCross,
                    Some(("compiler", "zeniba")) => compiler = Compiler::Zeniba,
                    Some(("write-mpy", file)) if !file.is_empty() => {
                        write_mpy = Some(PathBuf::from(file));
                    }
                    Some(("emit", "native" | "viper")) => {
                        return Err(ArgsError::Unsupported("only -X emit=bytecode is supported"));
                    }
                    Some(("heapsize", size)) => {
                        heap_bytes = heap_size(size).ok_or(ArgsError::Invalid)?;
                    }
                    Some(("fuel", n)) => {
                        fuel = n
                            .parse()
                            .ok()
                            .filter(|&n| n != 0)
                            .ok_or(ArgsError::Invalid)?;
                    }
                    None if value == "gc-every-step" => gc_every_step = true,
                    _ => return Err(ArgsError::Invalid),
                }
            }
            [b'-', b'O', rest @ ..] => {
                level_given = true;
                optimise = match rest.first() {
                    Some(&digit) if digit.is_ascii_digit() => digit - b'0',
                    _ => {
                        let more = rest.iter().take_while(|&&b| b == b'O').count();
                        u8::try_from(more + 1).unwrap_or(u8::MAX)
                    }
                };
            }
            _ => return Err(ArgsError::Invalid),
        }
    };
    // Our compiler has no levels, and another one is only taken if asked for.
    if level_given && compiler == Compiler::Zeniba {
        return Err(ArgsError::Unsupported("-O needs -X compiler=mpy-cross"));
    }
    Ok(Options {
        source,
        heap_bytes,
        optimise,
        compiler,
        write_mpy,
        fuel,
        gc_every_step,
        rest: args.collect(),
    })
}

/// `<n>[w][K|M]` of `-X heapsize`, with a base prefix as `strtol` takes it.
/// `w` scales by the word size over 32 bits, and our words have 32.
fn heap_size(text: &str) -> Option<usize> {
    let (digits, radix) = match text.get(..2) {
        Some("0x" | "0X") => (text.get(2..)?, 16),
        Some(start) if start.starts_with('0') => (text, 8),
        _ => (text, 10),
    };
    let end = digits
        .find(|c: char| !c.is_digit(radix))
        .unwrap_or(digits.len());
    let (number, suffix) = digits.split_at_checked(end)?;
    let number = usize::from_str_radix(number, radix).ok()?;
    let suffix = suffix.strip_prefix(['w', 'W']).unwrap_or(suffix);
    let unit = match suffix {
        "" => 1,
        "k" | "K" => 1024,
        "m" | "M" => 1024 * 1024,
        _ => return None,
    };
    number.checked_mul(unit)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parsed(args: &[&str]) -> Result<Options, ArgsError> {
        parse(args.iter().map(OsString::from))
    }

    #[test]
    fn the_runner_call() {
        let options = parsed(&["-X", "emit=bytecode", "-m", "tmp", "rest"]).unwrap();
        assert_eq!(options.source, Source::Module("tmp".into()));
        assert_eq!(options.heap_bytes, DEFAULT_HEAP_BYTES);
        assert_eq!(options.rest, [OsString::from("rest")]);
    }

    #[test]
    fn sizes_and_levels() {
        let args = ["-X", "heapsize=16wK", "-OOO", "a.py"];
        assert!(matches!(parsed(&args), Err(ArgsError::Unsupported(_))));
        assert!(matches!(
            parsed(&["-O0", "a.py"]),
            Err(ArgsError::Unsupported(_))
        ));
        let args = [
            "-X",
            "compiler=mpy-cross",
            "-X",
            "heapsize=16wK",
            "-OOO",
            "a.py",
        ];
        let options = parsed(&args).unwrap();
        assert_eq!(options.heap_bytes, 16 * 1024);
        assert_eq!(options.optimise, 3);
        assert_eq!(heap_size("0x1000"), Some(4096));
        assert_eq!(heap_size("2m"), Some(2 * 1024 * 1024));
        assert_eq!(heap_size("2g"), None);
        assert_eq!(heap_size(""), None);
    }

    #[test]
    fn the_compiler_and_its_image() {
        let ours = parsed(&["a.py"]).unwrap();
        assert_eq!((ours.compiler, ours.write_mpy), (Compiler::Zeniba, None));
        let theirs = parsed(&["-X", "compiler=mpy-cross", "a.py"]).unwrap();
        assert_eq!(theirs.compiler, Compiler::MpyCross);
        assert!(matches!(
            parsed(&["-O", "a.py"]),
            Err(ArgsError::Unsupported(_))
        ));
        let written = parsed(&["-X", "write-mpy=a.mpy", "a.py"]).unwrap();
        assert_eq!(written.write_mpy, Some(PathBuf::from("a.mpy")));
        assert_eq!(
            parsed(&["-X", "write-mpy=", "a.py"]),
            Err(ArgsError::Invalid)
        );
    }

    #[test]
    fn refusals() {
        assert_eq!(parsed(&[]), Err(ArgsError::NoScript));
        assert_eq!(parsed(&["-c"]), Err(ArgsError::Invalid));
        assert!(matches!(
            parsed(&["-i", "a.py"]),
            Err(ArgsError::Unsupported(_))
        ));
        assert!(matches!(
            parsed(&["-X", "emit=native", "a.py"]),
            Err(ArgsError::Unsupported(_))
        ));
    }
}
