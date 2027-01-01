//! Runs one script in the VM with the arguments and exit codes of MicroPython's
//! Unix program, so that `tests/run-tests.py` can drive it.
//!
//! As there, an uncaught exception of a file or of `-c` goes to standard output
//! and one of `-m` to standard error.
//!
//! The VM compiles sources with our compiler. `-X compiler=mpy-cross` has the
//! stock one make the image instead, and `-X write-mpy=FILE` writes the image of
//! ours into a file and runs that.
//!
//! A file and the module of `-m` are read by the VM, which compiles them with
//! our compiler.

#![forbid(unsafe_code)]

mod compile;

use std::any::Any;
use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::path::Path;
use std::process::ExitCode;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use compile::{CompileError, Input, compile};
use zeniba_host::args::{self, Compiler, Options, Source};
use zeniba_host::files::DiskFiles;
use zeniba_py::compile::parser::Input as Parse;
use zeniba_py::{Clock, Fault, Files, Frame, Host, Status, SystemExit, Value, Vm};

/// The value stack and frame table, about 10 KiB of SRAM: a quarter of the
/// 40 KB that the plan has for the VMs.
const STACK_VALUES: usize = 1024;
const FRAMES: usize = 128;

/// The VM broke a rule. No script leaves with it by accident, and the crash log
/// keeps it apart from one that asks for it.
const EXIT_CORRUPT: u8 = 70;
/// The VM waits for something that nobody will deliver.
const EXIT_STUCK: u8 = 71;

/// The sleeps that the VM has started: their numbers and when they end.
type Sleeps = Arc<Mutex<Vec<(u32, Instant)>>>;

struct Terminal {
    started: Instant,
    sleeps: Sleeps,
    operations: u32,
    /// Whether output goes to standard error, which the VM cannot reach.
    errors: Arc<AtomicBool>,
    files: DiskFiles,
}

impl Host for Terminal {
    fn write(&mut self, bytes: &[u8]) {
        if self.errors.load(Ordering::Relaxed) {
            write_to(io::stderr().lock(), bytes);
        } else {
            write_to(io::stdout().lock(), bytes);
        }
    }

    fn platform(&self) -> &'static str {
        "linux"
    }

    fn machine(&self) -> &'static str {
        "zeniba-host"
    }

    fn clock(&mut self) -> Option<&mut dyn Clock> {
        Some(self)
    }

    fn files(&mut self) -> Option<&mut dyn Files> {
        Some(&mut self.files)
    }

    fn seed(&mut self) -> u32 {
        // Any number that two runs do not share.
        let nanos = since_1970().subsec_nanos();
        nanos ^ std::process::id().rotate_left(16) ^ self.started.elapsed().subsec_nanos()
    }

    fn as_any(&mut self) -> &mut dyn Any {
        self
    }

    fn as_any_ref(&self) -> &dyn Any {
        self
    }
}

fn since_1970() -> Duration {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
}

fn nanos(time: Duration) -> u64 {
    u64::try_from(time.as_nanos()).unwrap_or(u64::MAX)
}

impl Clock for Terminal {
    fn ticks_us(&mut self) -> u64 {
        nanos(self.started.elapsed()) / 1000
    }

    fn unix_ns(&mut self) -> u64 {
        nanos(since_1970())
    }

    fn sleep(&mut self, us: u64) -> u32 {
        self.operations = self.operations.wrapping_add(1);
        let length = Duration::from_micros(us);
        let now = Instant::now();
        // A sleep that no clock reaches is one of a century.
        let end = now
            .checked_add(length)
            .unwrap_or_else(|| now + Duration::from_secs(100 * 365 * 86_400));
        self.sleeps
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push((self.operations, end));
        self.operations
    }
}

/// Waits for the sleep with this number and delivers it. `false` if there is
/// none.
fn wake(vm: &mut Vm<'_>, sleeps: &Sleeps, operation: u32) -> bool {
    let mut sleeps = sleeps.lock().unwrap_or_else(PoisonError::into_inner);
    let Some(at) = sleeps.iter().position(|sleep| sleep.0 == operation) else {
        return false;
    };
    let (_, end) = sleeps.swap_remove(at);
    std::thread::sleep(end.saturating_duration_since(Instant::now()));
    vm.deliver(operation, Value::NONE)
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

/// What the VM is given.
enum Program {
    Image(Vec<u8>),
    /// Python, with its name in tracebacks.
    Source(Vec<u8>, String),
    /// A `.py` or `.mpy` file, which the VM reads itself. The name in
    /// tracebacks is the path as it was given.
    File(String),
    /// The module of `-m`, which the VM looks for and reads.
    Module(String),
}

/// The program, or the exit code after saying why there is none.
fn program(options: &Options, errors: &AtomicBool) -> Result<Program, ExitCode> {
    let read = |path: &Path| {
        fs::read(path).map_err(|e| {
            say(&format!("cannot read {}: {e}", path.display()));
            ExitCode::from(2)
        })
    };
    let theirs = options.compiler == Compiler::MpyCross;
    let file = |path: &Path| {
        let image = path.extension().is_some_and(|extension| extension == "mpy");
        match path.to_str() {
            _ if theirs && !image => {
                compiled(Input::File(path), options.optimise, errors).map(Program::Image)
            }
            // `-X write-mpy` takes the content here, and so does a path that
            // is no UTF-8.
            Some(path) if options.write_mpy.is_none() => Ok(Program::File(path.to_string())),
            _ if image => read(path).map(Program::Image),
            _ => Ok(Program::Source(
                read(path)?,
                path.to_string_lossy().into_owned(),
            )),
        }
    };
    match &options.source {
        Source::Command(text) if theirs => {
            compiled(Input::Command(text), options.optimise, errors).map(Program::Image)
        }
        Source::Command(text) => Ok(Program::Source(
            text.as_encoded_bytes().to_vec(),
            "<stdin>".into(),
        )),
        Source::File(path) if path.is_file() => file(path),
        Source::File(path) => {
            say(&format!("can't open file '{}'", path.display()));
            Err(ExitCode::from(2))
        }
        // The VM reads and compiles a module itself.
        Source::Module(_) if theirs => {
            say("-X compiler=mpy-cross does not go with -m");
            Err(ExitCode::FAILURE)
        }
        Source::Module(name) if options.write_mpy.is_none() => Ok(Program::Module(name.clone())),
        Source::Module(_) => {
            say("-X write-mpy does not go with -m");
            Err(ExitCode::FAILURE)
        }
    }
}

/// `-X write-mpy`: the image of a source goes into the file and is what runs. A
/// source with no image stays, so that the VM says what is wrong.
fn written(program: Program, path: &Path) -> Result<Program, ExitCode> {
    let image = match &program {
        Program::Image(image) => image.clone(),
        Program::Source(source, file) => match compile::ours(source, file) {
            Some(image) => image,
            None => return Ok(program),
        },
        // With `-X write-mpy` there is neither.
        Program::File(_) | Program::Module(_) => return Ok(program),
    };
    fs::write(path, &image).map_err(|e| {
        say(&format!("cannot write {}: {e}", path.display()));
        ExitCode::FAILURE
    })?;
    Ok(Program::Image(image))
}

fn compiled(input: Input<'_>, optimise: u8, errors: &AtomicBool) -> Result<Vec<u8>, ExitCode> {
    compile(input, optimise).map_err(|error| {
        match error {
            CompileError::NoCompiler => {
                say("mpy-cross is asked for: set MICROPY_MPYCROSS to it");
            }
            CompileError::Refused(text) => {
                if errors.load(Ordering::Relaxed) {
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
    let errors = Arc::new(AtomicBool::new(matches!(options.source, Source::Module(_))));
    let program = program(options, &errors).and_then(|program| match &options.write_mpy {
        Some(path) => written(program, path),
        None => Ok(program),
    });
    let program = match program {
        Ok(program) => program,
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
    let traceback_errors = errors.load(Ordering::Relaxed);
    errors.store(false, Ordering::Relaxed);
    let sleeps = Sleeps::default();
    let mut host = Terminal {
        started: Instant::now(),
        sleeps: Arc::clone(&sleeps),
        operations: 0,
        errors: Arc::clone(&errors),
        files: DiskFiles,
    };
    let Ok(mut vm) = Vm::new(&mut arena, &mut stack, &mut frames, &mut host) else {
        say("the heap size is outside what the VM takes, 4 KiB to 8 MiB");
        return ExitCode::FAILURE;
    };
    let started = match &program {
        Program::Image(image) => vm.start(image),
        Program::Source(source, file) => vm.start_source(source, file, Parse::File),
        Program::File(path) => vm.start_file(path),
        Program::Module(name) => vm.start_module(name),
    };
    match started {
        Ok(()) => {}
        Err(Fault::NoSpace) => {
            say("MemoryError: the heap cannot hold the program");
            return ExitCode::FAILURE;
        }
        Err(_) => return corrupt("start"),
    }
    // The Unix program takes them as `-c`, the module or the script first.
    let (argv, path) = arguments(options);
    let argv: Vec<&str> = argv.iter().map(String::as_str).collect();
    let path: Vec<&str> = path.iter().map(String::as_str).collect();
    match vm.set_arguments(&argv, &path) {
        Ok(()) => {}
        Err(Fault::NoSpace) => {
            say("MemoryError: the heap cannot hold the arguments");
            return ExitCode::FAILURE;
        }
        Err(_) => return corrupt("arguments"),
    }
    let fuel = if options.gc_every_step {
        1
    } else {
        options.fuel
    };
    loop {
        if options.gc_every_step && vm.collect_garbage().is_err() {
            return corrupt("collection");
        }
        match vm.run(fuel) {
            Status::Spent => {}
            Status::Finished => return ExitCode::SUCCESS,
            Status::Failed => break,
            Status::Corrupt => return corrupt("run"),
            // The only operations of this host are sleeps.
            Status::Waiting(operation) => {
                if wake(&mut vm, &sleeps, operation) {
                    continue;
                }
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

/// `sys.argv` and `sys.path` as `ports/unix/main.c` fills them.
fn arguments(options: &Options) -> (Vec<String>, Vec<String>) {
    let (first, folder) = match &options.source {
        Source::Command(_) => ("-c".to_string(), String::new()),
        Source::Module(name) => (name.clone(), String::new()),
        Source::File(path) => {
            // MicroPython resolves the path first, so links lead to the folder
            // of the file.
            let folder = fs::canonicalize(path)
                .ok()
                .and_then(|path| path.parent().map(|p| p.to_string_lossy().into_owned()));
            (
                path.to_string_lossy().into_owned(),
                folder.unwrap_or_default(),
            )
        }
    };
    let rest = options
        .rest
        .iter()
        .map(|arg| arg.to_string_lossy().into_owned());
    let argv = std::iter::once(first).chain(rest).collect();
    let variable = std::env::var("MICROPYPATH")
        .unwrap_or_else(|_| ".frozen:~/.micropython/lib:/usr/lib/micropython".to_string());
    // As there, only an empty entry at the start goes, and `~/` is the home
    // folder.
    let home = std::env::var("HOME").ok();
    let entries = variable.split(':').enumerate();
    let entries = entries.filter_map(|(at, entry)| (at > 0 || !entry.is_empty()).then_some(entry));
    let entries = entries.map(|entry| match (entry.strip_prefix('~'), &home) {
        (Some(rest), Some(home)) if rest.starts_with('/') => format!("{home}{rest}"),
        _ => entry.to_string(),
    });
    let path = std::iter::once(folder).chain(entries).collect();
    (argv, path)
}

/// The report and the exit code after an uncaught exception. `-m` follows
/// `handle_uncaught_exception` of `main.c`, the others `shared/runtime/pyexec.c`.
fn finish(
    vm: &mut Vm<'_>,
    options: &Options,
    errors: &AtomicBool,
    traceback_errors: bool,
) -> Result<ExitCode, Fault> {
    let module = matches!(options.source, Source::Module(_));
    Ok(match vm.system_exit()? {
        None => {
            errors.store(traceback_errors, Ordering::Relaxed);
            while !vm.print_exception(options.fuel)? {}
            ExitCode::FAILURE
        }
        Some(SystemExit::None) => ExitCode::SUCCESS,
        Some(SystemExit::Int(code)) => ExitCode::from(code),
        Some(SystemExit::Bool(value)) if module => ExitCode::from(u8::from(value)),
        Some(SystemExit::Bool(_) | SystemExit::Other) => {
            if !module {
                errors.store(true, Ordering::Relaxed);
                vm.print_system_exit()?;
            }
            ExitCode::FAILURE
        }
    })
}
