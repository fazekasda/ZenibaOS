//! Runs one script in the VM with the arguments and exit codes of MicroPython's
//! Unix program, so that `tests/run-tests.py` can drive it.
//!
//! As there, an uncaught exception of a file or of `-c` goes to standard output
//! and one of `-m` to standard error.

#![forbid(unsafe_code)]

mod compile;

use std::any::Any;
use std::cell::Cell;
use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::rc::Rc;

use compile::{CompileError, Input, compile};
use zeniba_host::args::{self, Options, Source};
use zeniba_host::modules::{self, Found};
use zeniba_py::{Fault, Frame, Host, Status, SystemExit, Value, Vm};

/// The value stack and frame table, about 10 KiB of SRAM: a quarter of the
/// 40 KB that the plan has for the VMs.
const STACK_VALUES: usize = 1024;
const FRAMES: usize = 128;

/// The VM broke a rule. No script leaves with it by accident, and the crash log
/// keeps it apart from one that asks for it.
const EXIT_CORRUPT: u8 = 70;
/// The VM waits for something that nobody will deliver.
const EXIT_STUCK: u8 = 71;

struct Terminal {
    /// Whether output goes to standard error, which the VM cannot reach.
    errors: Rc<Cell<bool>>,
}

impl Host for Terminal {
    fn write(&mut self, bytes: &[u8]) {
        if self.errors.get() {
            write_to(io::stderr().lock(), bytes);
        } else {
            write_to(io::stdout().lock(), bytes);
        }
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }

    fn as_any_ref(&self) -> &dyn Any {
        self
    }
}

/// Flushed at once, so both streams keep their order in a shared pipe. A closed
/// pipe is ignored, as MicroPython ignores `SIGPIPE`.
fn write_to(mut stream: impl Write, bytes: &[u8]) {
    let _ = stream.write_all(bytes).and_then(|()| stream.flush());
}

fn say(text: &str) {
    write_to(
        io::stderr().lock(),
        format!("zeniba-host: {text}\n").as_bytes(),
    );
}

/// Adds a line to the file that `rust/suite` reads, so that a crash is seen
/// even where the runner drops the output.
fn log_crash(text: &str) {
    let Some(path) = std::env::var_os("ZENIBA_CRASH_LOG") else {
        return;
    };
    let script: Vec<_> = std::env::args_os().skip(1).collect();
    let folder = std::env::current_dir().unwrap_or_default();
    let line = format!("{text}: {script:?} in {folder:?}\n").replace('\r', " ");
    let written = OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
        .and_then(|mut file| file.write_all(line.as_bytes()));
    if written.is_err() {
        say("cannot write ZENIBA_CRASH_LOG");
    }
}

fn corrupt(what: &str) -> ExitCode {
    let text = format!("the VM is corrupt ({what})");
    say(&text);
    log_crash(&text);
    ExitCode::from(EXIT_CORRUPT)
}

fn main() -> ExitCode {
    let report = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        log_crash(&format!("panic: {info}").replace('\n', " "));
        report(info);
    }));
    match args::parse(std::env::args_os().skip(1)) {
        Ok(options) => run(&options),
        Err(error) => {
            say(error.message());
            ExitCode::FAILURE
        }
    }
}

/// The image of the program, or the exit code after saying why there is none.
fn image(options: &Options, errors: &Cell<bool>) -> Result<Vec<u8>, ExitCode> {
    let file = |path: &Path| match path.extension() {
        Some(extension) if extension == "mpy" => fs::read(path).map_err(|e| {
            say(&format!("cannot read {}: {e}", path.display()));
            ExitCode::from(2)
        }),
        _ => compiled(Input::File(path), options.optimise, errors),
    };
    match &options.source {
        Source::Command(text) => compiled(Input::Command(text), options.optimise, errors),
        Source::File(path) if path.is_file() => file(path),
        Source::File(path) => {
            say(&format!("can't open file '{}'", path.display()));
            Err(ExitCode::from(2))
        }
        Source::Module(name) => {
            let variable = std::env::var("MICROPYPATH").unwrap_or_default();
            let home = std::env::var_os("HOME").map(PathBuf::from);
            match modules::find(name, &modules::search_path(&variable, home.as_deref())) {
                // MicroPython finds `./name` and calls it `name`.
                Found::File(found) => file(found.strip_prefix(".").unwrap_or(&found)),
                Found::Package => {
                    say("running a package needs import, which the VM does not have (RS32)");
                    Err(ExitCode::FAILURE)
                }
                Found::Missing => {
                    let text = format!("ImportError: no module named '{name}'\n");
                    write_to(io::stderr().lock(), text.as_bytes());
                    Err(ExitCode::FAILURE)
                }
            }
        }
    }
}

fn compiled(input: Input<'_>, optimise: u8, errors: &Cell<bool>) -> Result<Vec<u8>, ExitCode> {
    compile(input, optimise).map_err(|error| {
        match error {
            CompileError::NoCompiler => {
                say("source needs mpy-cross: set MICROPY_MPYCROSS to it (until RS15)");
            }
            CompileError::Refused(text) => {
                if errors.get() {
                    write_to(io::stderr().lock(), &text);
                } else {
                    write_to(io::stdout().lock(), &text);
                }
            }
            CompileError::Io(e) => say(&format!("cannot run mpy-cross: {e}")),
        }
        ExitCode::FAILURE
    })
}

fn run(options: &Options) -> ExitCode {
    let errors = Rc::new(Cell::new(matches!(options.source, Source::Module(_))));
    let image = match image(options, &errors) {
        Ok(image) => image,
        Err(code) => return code,
    };

    let mut arena = Vec::new();
    let words = options.heap_bytes / 4;
    if arena.try_reserve_exact(words).is_err() {
        say("no memory for the heap");
        return ExitCode::FAILURE;
    }
    arena.resize(words, 0);
    let mut stack = vec![Value::NULL; STACK_VALUES];
    let mut frames = vec![Frame::EMPTY; FRAMES];
    let traceback_errors = errors.get();
    errors.set(false);
    let mut host = Terminal {
        errors: Rc::clone(&errors),
    };
    let Ok(mut vm) = Vm::new(&mut arena, &mut stack, &mut frames, &mut host) else {
        say("the heap size is outside what the VM takes, 4 KiB to 8 MiB");
        return ExitCode::FAILURE;
    };
    match vm.start(&image) {
        Ok(()) => {}
        Err(Fault::NoSpace) => {
            say("MemoryError: the heap cannot hold the program");
            return ExitCode::FAILURE;
        }
        Err(_) => return corrupt("start"),
    }
    loop {
        match vm.run(options.fuel) {
            Status::Spent => {}
            Status::Finished => return ExitCode::SUCCESS,
            Status::Failed => break,
            Status::Corrupt => return corrupt("run"),
            // This host starts no operation, so none can finish.
            Status::Waiting(operation) => {
                let text = format!("the VM waits for operation {operation}, which nobody started");
                say(&text);
                log_crash(&text);
                return ExitCode::from(EXIT_STUCK);
            }
        }
    }
    match finish(&mut vm, options, &errors, traceback_errors) {
        Ok(code) => code,
        Err(Fault::Corrupt) => corrupt("report of the exception"),
        Err(_) => {
            say("MemoryError: the heap cannot hold the report");
            ExitCode::FAILURE
        }
    }
}

/// The report and the exit code after an uncaught exception. `-m` follows
/// `handle_uncaught_exception` of `main.c`, the others `shared/runtime/pyexec.c`.
fn finish(
    vm: &mut Vm<'_>,
    options: &Options,
    errors: &Cell<bool>,
    traceback_errors: bool,
) -> Result<ExitCode, Fault> {
    let module = matches!(options.source, Source::Module(_));
    Ok(match vm.system_exit()? {
        None => {
            errors.set(traceback_errors);
            while !vm.print_exception(options.fuel)? {}
            ExitCode::FAILURE
        }
        Some(SystemExit::None) => ExitCode::SUCCESS,
        Some(SystemExit::Int(code)) => ExitCode::from(code),
        Some(SystemExit::Bool(value)) if module => ExitCode::from(u8::from(value)),
        Some(SystemExit::Bool(_) | SystemExit::Other) => {
            if !module {
                errors.set(true);
                vm.print_system_exit()?;
            }
            ExitCode::FAILURE
        }
    })
}
