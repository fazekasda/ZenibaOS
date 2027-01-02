//! Apps on the FAT volume of the simulated flash.

extern crate std;

use core::num::NonZeroU64;

use std::boxed::Box;
use std::string::String;
use std::vec;
use std::vec::Vec;

use crate::process::ProcessState;
use zeniba_core::supervisor::{App, Cause, Order, Orders, Place, Starter, Supervisor};
use zeniba_core::{Ipc, ProcessId, Time};
use zeniba_py::{Answer, Files, Frame, Stat, Value};
use zeniba_store::device::testing::{SimFlash, erased};
use zeniba_store::flash::Part;
use zeniba_store::public::{Memory, Public};

use super::*;
use crate::MODULES;
use crate::runner::{Platform, ProcessHost, Program, Runner, Turn};
use crate::testing::Shared;

const IMAGE: &[u8] = &[
    0x4d, 0x06, 0x00, 0x1f, 0x07, 0x00, 0x0c, 0x61, 0x70, 0x70, 0x2e, 0x70, 0x79, 0x00, 0x0f, 0x0a,
    0x69, 0x6d, 0x61, 0x67, 0x65, 0x00, 0x02, 0x66, 0x00, 0x02, 0x6e, 0x00, 0x81, 0x77, 0x02, 0x78,
    0x00, 0x81, 0x5c, 0x18, 0x06, 0x01, 0x23, 0x44, 0x86, 0x16, 0x04, 0x32, 0x00, 0x16, 0x03, 0x11,
    0x05, 0x10, 0x02, 0x11, 0x03, 0x11, 0x04, 0x34, 0x01, 0x34, 0x02, 0x59, 0x51, 0x63, 0x01, 0x48,
    0x11, 0x06, 0x03, 0x06, 0x40, 0xb0, 0x87, 0xf4, 0x63,
];

/// The first operation of the drive.
const DRIVE: u32 = 1 << 31;

/// The FAT drive, which answers at once or as an operation.
struct Drive {
    fat: FatDrive<'static, &'static mut SimFlash<'static>>,
    later: bool,
    asked: Option<u32>,
    operations: u32,
}

impl Drive {
    /// `Some` for an answer that has to be waited for: the call that asks
    /// again after it gets it.
    fn put_off(&mut self) -> Option<u32> {
        if !self.later || self.asked.take().is_some() {
            return None;
        }
        self.operations += 1;
        self.asked = Some(DRIVE + self.operations);
        self.asked
    }

    fn write(&mut self, path: &str, content: &[u8]) {
        self.fat
            .0
            .session(|volume| {
                for (at, _) in path.match_indices('/') {
                    let folder = &path[..at];
                    if volume.stat(folder).is_err() {
                        volume.make_directory(folder)?;
                    }
                }
                volume.replace(path, content)
            })
            .unwrap();
    }

    fn remove(&mut self, path: &str) {
        self.fat.0.session(|volume| volume.remove(path)).unwrap();
    }
}

impl Files for Drive {
    fn stat(&mut self, path: &[u8]) -> Answer<Stat> {
        match self.put_off() {
            Some(operation) => Answer::Later(operation),
            None => self.fat.stat(path),
        }
    }

    fn read(&mut self, path: &[u8], mark: u32, offset: u32, into: &mut [u8]) -> Answer<usize> {
        match self.put_off() {
            Some(operation) => Answer::Later(operation),
            None => self.fat.read(path, mark, offset, into),
        }
    }
}

/// A formatted drive with these files.
fn drive(files: &[(&str, &[u8])]) -> Drive {
    let cells = Box::leak(erased(Part::Public).into_boxed_slice());
    let memory = Box::leak(Box::new(Memory::new()));
    let flash = Box::leak(Box::new(SimFlash::new(cells, Part::Public)));
    let mut public = Public::new(memory, flash);
    public.format(1).unwrap();
    let mut drive = Drive {
        fat: FatDrive(public),
        later: false,
        asked: None,
        operations: 0,
    };
    for (path, content) in files {
        drive.write(path, content);
    }
    drive
}

struct Board {
    ipc: Shared,
    files: AppFiles<Drive>,
    written: Vec<u8>,
    now_us: u64,
}

impl Platform for Board {
    fn wake(&mut self, _: zeniba_core::WakeSet) {}

    fn write(&mut self, bytes: &[u8]) {
        self.written.extend_from_slice(bytes);
    }

    fn close_handle(&mut self, _: u16, _: NonZeroU64) {}

    fn ticks_us(&mut self) -> u64 {
        self.now_us
    }

    fn unix_ns(&mut self) -> u64 {
        self.now_us * 1000
    }

    fn ipc<R>(&mut self, with: impl FnOnce(&mut Ipc<'_>, Time) -> R) -> R {
        self.ipc.with(with)
    }

    fn files(&mut self) -> Option<&mut dyn Files> {
        Some(&mut self.files)
    }
}

/// Probes the folder, and answers at once what is put off.
fn probe(files: &mut AppFiles<Drive>) -> Result<Found, Refused> {
    let mut probe = Probe::new();
    for now in 0..10_000 {
        match probe.step(files, Time(now)) {
            Probed::Waits(operation) => assert!(probe.deliver(operation, Time(now))),
            Probed::Done(result) => return result,
        }
    }
    panic!("the probe does not end");
}

fn leak<T: Clone>(value: T, len: usize) -> &'static mut [T] {
    Box::leak(vec![value; len].into_boxed_slice())
}

/// One app with its supervisor.
struct Running {
    ipc: Shared,
    supervisor: Supervisor,
    id: ProcessId,
    runner: Runner<'static, Board>,
    now: u64,
}

impl Running {
    /// Starts the program `entry` of the folder behind `files`.
    fn new(files: AppFiles<Drive>, entry: &str) -> Self {
        let ipc = Shared::default();
        let mut supervisor = Supervisor::new(4096);
        let orders = supervisor
            .start(
                &mut ipc.lock(),
                Place::Foreground,
                App(1),
                64,
                Starter::Wearer,
                Time(0),
            )
            .unwrap();
        let id = loading(orders);
        let board = Board {
            ipc: ipc.clone(),
            files,
            written: Vec::new(),
            now_us: 0,
        };
        let runner = Runner::new(
            id,
            leak(0xA5A5_A5A5, 16 * 1024),
            leak(Value::NULL, 512),
            leak(Frame::EMPTY, 32),
            Box::leak(Box::new(ProcessHost::new(
                board,
                Box::leak(Box::new(ProcessState::new())),
            ))),
            &MODULES,
            Program::File(entry),
        )
        .unwrap();
        Self {
            ipc,
            supervisor,
            id,
            runner,
            now: 0,
        }
    }

    fn board(&mut self) -> &mut Board {
        &mut self.runner.host().unwrap().platform
    }

    fn drive(&mut self) -> &mut Drive {
        &mut self.board().files.drive
    }

    /// One slice at `now`, without an answer of the drive.
    fn slice_at(&mut self, now: u64) -> Turn {
        self.now = now;
        self.board().now_us = now * 1000;
        self.ipc.slice(&mut self.runner, Time(now), 64)
    }

    /// One slice, a millisecond after the last, with the answer of the drive
    /// if one is due.
    fn slice(&mut self) -> Turn {
        if let Some(operation) = self.drive().asked {
            self.runner.deliver(operation, Value::NONE, Time(self.now));
        }
        self.slice_at(self.now + 1)
    }

    /// Slices until the program ends.
    fn end(&mut self) -> Turn {
        for _ in 0..100_000 {
            let turn = self.slice();
            if let Turn::Finished(_) = turn {
                return turn;
            }
        }
        panic!("no end: {}", self.written());
    }

    fn loaded(&mut self) {
        while self.slice() != Turn::Loaded {}
    }

    fn written(&mut self) -> String {
        String::from_utf8_lossy(&self.board().written).into_owned()
    }

    /// Ends the process as the supervisor orders, and nothing of it is left.
    fn drop_process(mut self, orders: Orders) {
        assert!(orders.iter().any(|order| order == Order::Drop(self.id)));
        let _ = self
            .supervisor
            .dropped(&mut self.ipc.lock(), self.id)
            .unwrap();
        assert_eq!(self.ipc.lock().next_deadline(), None);
        // The slot and all its memory are free again.
        let orders = self
            .supervisor
            .start(
                &mut self.ipc.lock(),
                Place::Foreground,
                App(2),
                4096,
                Starter::Wearer,
                Time(self.now),
            )
            .unwrap();
        loading(orders);
    }

    /// Says to the supervisor that the load has failed.
    fn fail(mut self, cause: Cause) {
        let orders = self
            .supervisor
            .finished(self.id, Err(cause), Time(self.now))
            .unwrap();
        self.drop_process(orders);
    }

    fn home(mut self) {
        let mut orders = self.supervisor.home(Time(self.now));
        if orders
            .iter()
            .any(|order| matches!(order, Order::Exit(id, _) if id == self.id))
        {
            assert!(!self.runner.exit());
            orders = self.supervisor.exited(self.id).unwrap();
        }
        self.drop_process(orders);
    }
}

fn loading(orders: Orders) -> ProcessId {
    orders
        .iter()
        .find_map(|order| match order {
            Order::Load { process, .. } => Some(process),
            _ => None,
        })
        .unwrap()
}

/// The app in the folder `a` of these files, and what the probe says.
fn app(files: &[(&str, &[u8])]) -> (AppFiles<Drive>, Result<Found, Refused>) {
    let mut app = AppFiles::new(drive(files), "a").unwrap();
    let found = probe(&mut app);
    (app, found)
}

fn start(files: &[(&str, &[u8])], later: bool) -> Running {
    let (mut app, found) = app(files);
    app.drive.later = later;
    Running::new(app, found.unwrap().entry)
}

#[test]
fn an_app_imports_the_files_of_its_folder() {
    let main = b"import sys\nfrom pkg import one\nprint(__name__, __file__, sys.path, sys.argv)\n\
        print(one.value, one.__file__)\n";
    let files: &[(&str, &[u8])] = &[
        ("rust-apps/a/MAIN.PY", main),
        ("rust-apps/a/pkg/__init__.py", b""),
        ("rust-apps/a/pkg/one.py", b"from .two import value\n"),
        ("rust-apps/a/pkg/two.py", b"value = 2\n"),
    ];
    for later in [false, true] {
        let mut app = start(files, later);
        assert_eq!(app.end(), Turn::Finished(Ok(())), "{}", app.written());
        assert_eq!(
            app.written(),
            "__main__ main.py [''] ['main.py']\n2 pkg/one.py\n"
        );
    }
}

#[test]
fn says_what_is_an_app() {
    let main: (&str, &[u8]) = ("rust-apps/a/main.py", b"pass\n");
    let (_, found) = app(&[main]);
    let found = found.unwrap();
    assert_eq!(found.entry, "main.py");
    assert_eq!(found.memory_kb(Place::Foreground), 2048);
    assert_eq!(found.memory_kb(Place::Background), 1024);

    let (_, found) = app(&[
        ("rust-apps/a/main.mpy", IMAGE),
        (
            "rust-apps/a/app.json",
            b"{\"memory\": 64, \"background\": \"w.py\"}",
        ),
        ("rust-apps/a/w.py", b""),
    ]);
    let found = found.unwrap();
    assert_eq!(found.entry, "main.mpy");
    assert_eq!(found.memory_kb(Place::Foreground), 64);
    assert_eq!(found.memory_kb(Place::Background), 1024);

    // Each of these in place of the manifest.
    let long = [b' '; MANIFEST_MAX + 1];
    for (manifest, why) in [
        (&b"{\"memory\": 1}"[..], Refused::Memory),
        (b"\x8f\x00{", Refused::ManifestSyntax { line: 1 }),
        (&long, Refused::ManifestSize),
        (b"", Refused::ManifestSyntax { line: 1 }),
        (b"{\"background\": \"w.py\"}", Refused::NoBackground),
    ] {
        let (_, found) = app(&[main, ("rust-apps/a/app.json", manifest)]);
        assert_eq!(found, Err(why));
    }
    let (_, found) = app(&[main, ("rust-apps/a/app.json/x", b"")]);
    assert_eq!(found, Err(Refused::ManifestNotObject));
    for files in [
        &[][..],
        &[("rust-apps/a/other.py", &b""[..])],
        &[("rust-apps/a/main.py/x", b"")],
        &[("rust-apps/b/main.py", b"")],
    ] {
        assert_eq!(app(files).1, Err(Refused::NoProgram));
    }
}

#[test]
fn a_damaged_image_does_not_start() {
    let mut damaged = IMAGE.to_vec();
    damaged.truncate(IMAGE.len() / 2);
    for image in [&damaged[..], b"", b"M\x06\x00\x1f\xff\xff\xff\xff"] {
        let mut app = start(&[("rust-apps/a/main.mpy", image)], false);
        assert_eq!(app.end(), Turn::Finished(Err(Cause::Broken)));
        assert!(!app.runner.error_text().is_empty());
        app.fail(Cause::Broken);
    }
}

#[test]
fn the_load_copes_with_a_folder_that_has_changed_since_the_probe() {
    let (mut app, found) = app(&[("rust-apps/a/main.py", b"print(1)\n")]);
    app.drive.write("rust-apps/a/main.py", b"print('new')\n");
    let mut running = Running::new(app, found.unwrap().entry);
    assert_eq!(running.end(), Turn::Finished(Ok(())));
    assert_eq!(running.written(), "new\n");

    let (mut app, found) = self::app(&[("rust-apps/a/main.py", b"print(1)\n")]);
    app.drive.remove("rust-apps/a/main.py");
    let mut running = Running::new(app, found.unwrap().entry);
    assert_eq!(running.end(), Turn::Finished(Err(Cause::Broken)));
    assert!(
        running.written().contains("OSError"),
        "{}",
        running.written()
    );
    running.fail(Cause::Broken);
}

#[test]
fn a_file_that_changes_while_it_loads_does_not_start() {
    // More than one piece of the load.
    let first = [&b"#\n".repeat(5000)[..], b"print('first')\n"].concat();
    let second = [&b"#\n".repeat(5000)[..], b"print('other')\n"].concat();
    type Change = fn(&mut Drive, &[u8]);
    let changes: [Change; 3] = [
        |drive, _| drive.remove("rust-apps/a/main.py"),
        |drive, _| drive.write("rust-apps/a/main.py", b"print('short')\n"),
        // Of the same size, in other clusters.
        |drive, second| {
            drive.write("rust-apps/a/new.py", second);
            drive
                .fat
                .0
                .session(|volume| volume.rename("rust-apps/a/new.py", "rust-apps/a/main.py"))
                .unwrap();
        },
    ];
    for change in changes {
        let mut app = start(&[("rust-apps/a/main.py", &first)], true);
        // The size, and the first piece.
        for _ in 0..20 {
            assert!(matches!(app.slice(), Turn::Waits | Turn::Ran(_)));
            if app.drive().operations >= 3 {
                break;
            }
        }
        assert_eq!(app.drive().operations, 3);
        change(app.drive(), &second);
        assert_eq!(app.end(), Turn::Finished(Err(Cause::Broken)));
        let written = app.written();
        assert!(written.contains("OSError"), "{written}");
        app.fail(Cause::Broken);
    }
}

#[test]
fn a_drive_that_never_answers_ends_the_probe_and_the_load() {
    let files: &[(&str, &[u8])] = &[("rust-apps/a/main.py", b"print(1)\n")];
    let (mut app, _) = self::app(files);
    app.drive.later = true;
    let mut probe = Probe::new();
    let Probed::Waits(operation) = probe.step(&mut app, Time(100)) else {
        panic!("no wait");
    };
    assert_eq!(probe.deadline(), Some(Time(100 + DRIVE_MS)));
    let still = probe.step(&mut app, Time(99 + DRIVE_MS));
    assert_eq!(still, Probed::Waits(operation));
    let over = probe.step(&mut app, Time(100 + DRIVE_MS));
    assert_eq!(over, Probed::Done(Err(Refused::NoAnswer)));
    assert_eq!(probe.deadline(), None);
    // A late answer finds nothing.
    assert!(!probe.deliver(operation, Time(100 + DRIVE_MS)));

    let mut running = start(files, true);
    assert_eq!(running.slice_at(100), Turn::Waits);
    let operation = running.drive().asked.unwrap();
    assert_eq!(running.runner.load_deadline(), Some(Time(100 + DRIVE_MS)));
    assert_eq!(running.slice_at(99 + DRIVE_MS), Turn::Waits);
    let end = running.slice_at(100 + DRIVE_MS);
    assert_eq!(end, Turn::Finished(Err(Cause::Broken)));
    assert_eq!(running.runner.load_deadline(), None);
    let late = Time(100 + DRIVE_MS);
    assert!(!running.runner.deliver(operation, Value::NONE, late));
    assert_eq!(running.slice_at(200 + DRIVE_MS), Turn::Waits);
    assert!(running.written().contains("did not answer"));
    assert!(!running.runner.error_text().is_empty());
    running.fail(Cause::Broken);
}

#[test]
fn an_answer_at_the_deadline_or_later_does_not_start_the_app() {
    let files: &[(&str, &[u8])] = &[("rust-apps/a/main.py", b"print(1)\n")];
    for late in [DRIVE_MS, 3 * DRIVE_MS] {
        let (mut app, _) = self::app(files);
        app.drive.later = true;
        let mut probe = Probe::new();
        let Probed::Waits(operation) = probe.step(&mut app, Time(100)) else {
            panic!("no wait");
        };
        assert!(!probe.deliver(operation, Time(100 + late)));
        let over = probe.step(&mut app, Time(100 + late));
        assert_eq!(over, Probed::Done(Err(Refused::NoAnswer)));

        let mut running = start(files, true);
        assert_eq!(running.slice_at(100), Turn::Waits);
        let operation = running.drive().asked.unwrap();
        let now = Time(100 + late);
        assert!(!running.runner.deliver(operation, Value::NONE, now));
        let end = running.slice_at(now.0);
        assert_eq!(end, Turn::Finished(Err(Cause::Broken)));
        running.fail(Cause::Broken);
    }
}

#[test]
fn a_second_app_starts_in_the_memory_of_a_failed_one() {
    let ipc = Shared::default();
    let mut supervisor = Supervisor::new(4096);
    let mut arena = vec![0xA5A5_A5A5; 16 * 1024];
    let mut stack = vec![Value::NULL; 512];
    let mut frames = vec![Frame::EMPTY; 32];
    let (mut files, _) = app(&[("rust-apps/a/main.py", b"kept = [0] * 100\n1/0\n")]);
    for (program, wanted) in [
        (None, Err(Cause::Exception)),
        (Some(&b"print('second')\n"[..]), Ok(())),
    ] {
        if let Some(program) = program {
            files.drive.write("rust-apps/a/main.py", program);
        }
        let orders = supervisor
            .start(
                &mut ipc.lock(),
                Place::Foreground,
                App(1),
                4096,
                Starter::Wearer,
                Time(0),
            )
            .unwrap();
        let id = loading(orders);
        let mut host = ProcessHost::new(
            Board {
                ipc: ipc.clone(),
                files,
                written: Vec::new(),
                now_us: 0,
            },
            Box::leak(Box::new(ProcessState::new())),
        );
        let mut runner = Runner::new(
            id,
            &mut arena,
            &mut stack,
            &mut frames,
            &mut host,
            &MODULES,
            Program::File("main.py"),
        )
        .unwrap();
        let end = (0..10_000)
            .map(|now| ipc.slice(&mut runner, Time(now), 64))
            .find(|turn| matches!(turn, Turn::Finished(_)));
        assert_eq!(end, Some(Turn::Finished(wanted)));
        let _ = orders_of(&mut supervisor, id, wanted);
        let _ = supervisor.dropped(&mut ipc.lock(), id).unwrap();
        assert_eq!(ipc.lock().next_deadline(), None);
        // The runner has no `Drop`: its borrows end here, and the drive goes
        // on to the next process.
        files = host.platform.files;
    }
}

/// Tells the supervisor that the program has ended.
fn orders_of(supervisor: &mut Supervisor, id: ProcessId, end: Result<(), Cause>) -> Orders {
    let mut orders = supervisor.finished(id, end, Time(0)).unwrap();
    if orders
        .iter()
        .any(|order| matches!(order, Order::Exit(of, _) if of == id))
    {
        orders = supervisor.exited(id).unwrap();
    }
    assert!(orders.iter().any(|order| order == Order::Drop(id)));
    orders
}

#[test]
fn the_waits_of_one_load_count_together() {
    let files: &[(&str, &[u8])] = &[("rust-apps/a/main.py", b"print(1)\n")];
    // Each answer is long in coming, and one that is there at once counts too.
    for (late, waits) in [(2_000, 3), (0, DRIVE_MS)] {
        let (mut app, _) = self::app(files);
        app.drive.later = true;
        let mut probe = Probe::new();
        let mut now = 0;
        let mut seen = 0;
        loop {
            // A drive that puts off every call, for ever.
            app.drive.asked = None;
            match probe.step(&mut app, Time(now)) {
                Probed::Waits(operation) => {
                    now += late;
                    app.drive.asked = None;
                    // Late ones are not taken.
                    probe.deliver(operation, Time(now));
                    seen += 1;
                }
                Probed::Done(result) => {
                    assert_eq!(result, Err(Refused::NoAnswer));
                    break;
                }
            }
            assert!(seen <= waits);
        }
        assert_eq!(seen, waits, "{late}");
    }
}

#[test]
fn home_ends_a_load_and_an_import_that_wait() {
    let files: &[(&str, &[u8])] = &[
        ("rust-apps/a/main.py", b"import other\nprint('no')\n"),
        ("rust-apps/a/other.py", b""),
    ];
    // While it loads.
    let mut app = start(files, true);
    assert_eq!(app.slice_at(1), Turn::Waits);
    app.home();

    // While it runs: an import waits as long as the drive takes.
    let mut app = start(files, true);
    app.loaded();
    let mut turn = app.slice();
    while turn != Turn::Waits {
        turn = app.slice();
    }
    assert_eq!(app.slice_at(app.now + 100 * DRIVE_MS), Turn::Waits);
    assert_eq!(app.runner.load_deadline(), None);
    assert_eq!(app.written(), "");
    let operation = app.drive().asked.unwrap();
    app.home();

    // The next process in the slot has the same drive, whose numbers go on:
    // that of the old read is not free before the read is over.
    let mut next = start(files, true);
    next.drive().operations = operation - DRIVE;
    assert_eq!(next.slice_at(1), Turn::Waits);
    assert_ne!(next.drive().asked, Some(operation));
    // So the late answer finds nothing, and the new load still waits.
    assert!(!next.runner.deliver(operation, Value::NONE, Time(1)));
    assert_eq!(next.slice_at(2), Turn::Waits);
    assert_eq!(next.end(), Turn::Finished(Ok(())));
}

#[test]
fn an_answer_in_time_counts_to_when_it_came() {
    let files: &[(&str, &[u8])] = &[("rust-apps/a/main.py", b"print(1)\n")];
    // The next step or slice comes long after the limit.
    let (mut app, _) = self::app(files);
    app.drive.later = true;
    let mut probe = Probe::new();
    let mut step = probe.step(&mut app, Time(0));
    let mut now = 0;
    while let Probed::Waits(operation) = step {
        assert!(probe.deliver(operation, Time(now)));
        now += 2 * DRIVE_MS;
        step = probe.step(&mut app, Time(now));
    }
    assert!(matches!(step, Probed::Done(Ok(_))), "{step:?}");

    let mut running = start(files, true);
    assert_eq!(running.slice_at(0), Turn::Waits);
    let operation = running.drive().asked.unwrap();
    assert!(running.runner.deliver(operation, Value::NONE, Time(0)));
    let turn = running.slice_at(DRIVE_MS);
    assert!(!matches!(turn, Turn::Finished(_)), "{turn:?}");
    running.now = DRIVE_MS;
    assert_eq!(running.end(), Turn::Finished(Ok(())));
}

#[test]
fn an_app_reads_nothing_outside_its_folder() {
    let tries = [
        "execfile('../b/s.py')",
        "execfile('/rust-apps/b/s.py')",
        "execfile('x/../../b/s.py')",
        "execfile('..\\\\b\\\\s.py')",
        "execfile('.. /b/s.py')",
        "execfile('.../b/s.py')",
        "execfile('/main.py')",
        "sys.path[:] = ['..']\n    import b.s",
        "sys.path[:] = ['../b']\n    import s",
        "sys.path[:] = ['/rust-apps/b']\n    import s",
        "sys.path[:] = ['/rust-apps']\n    import b.s",
        "sys.path[:] = ['/']\n    import rust_apps",
        "import pkg\n    pkg.__path__ = '../b'\n    import pkg.s",
    ];
    let mut main = String::from("import sys\n");
    for (at, what) in tries.iter().enumerate() {
        main +=
            &std::format!("try:\n    {what}\nexcept (ImportError, OSError):\n    print({at})\n");
    }
    // The folder itself in other spellings is still the folder.
    main += "execfile('./x//../main2.py') if 0 else execfile('.//main2.py')\n";
    let files: &[(&str, &[u8])] = &[
        ("rust-apps/a/main.py", main.as_bytes()),
        ("rust-apps/a/main2.py", b"print('own')\n"),
        ("rust-apps/a/pkg/__init__.py", b""),
        ("rust-apps/b/s.py", b"print('secret')\n"),
    ];
    let mut app = start(files, false);
    assert_eq!(app.end(), Turn::Finished(Ok(())), "{}", app.written());
    let mut wanted: String = (0..tries.len()).map(|at| std::format!("{at}\n")).collect();
    wanted += "own\n";
    assert_eq!(app.written(), wanted);
}

#[test]
fn fat_finds_names_in_any_case() {
    // Unlike on a file system with case, each spelling gives a module.
    let main = b"import Foo, foo\nprint(Foo is foo)\n";
    let files: &[(&str, &[u8])] = &[
        ("rust-apps/a/main.py", main),
        ("rust-apps/a/foo.py", b"print(__name__)\n"),
    ];
    let mut app = start(files, false);
    assert_eq!(app.end(), Turn::Finished(Ok(())));
    assert_eq!(app.written(), "Foo\nfoo\nFalse\n");
}
