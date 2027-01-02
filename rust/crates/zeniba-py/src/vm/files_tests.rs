//! Tests of `import` of files and of `execfile`, with files that the test host
//! holds.

extern crate std;

use std::any::Any;
use std::format;
use std::string::String;
use std::vec::Vec;

use super::testing::Room;
use super::*;
use crate::compile::parser::Input;
use crate::{Answer, Files, Host, Stat};

/// Files in memory. A path that ends in `/` is a folder.
#[derive(Default)]
struct Drive {
    output: Vec<u8>,
    files: Vec<(&'static str, Vec<u8>)>,
    /// Every other call answers `Later`.
    later: bool,
    calls: u32,
    /// The calls answered `Later` that the VM has not made again.
    waits: Vec<u32>,
    /// What the VM said it resumes.
    resumed: Option<u32>,
    /// The operations that are still to be delivered.
    operations: Vec<u32>,
    /// The size that `stat` says for a file, when it is not the true one.
    claimed: Option<(&'static str, u32)>,
    /// The next `read` fails with this number.
    read_fails: Option<i32>,
    /// The next `stat` of this path fails with this number.
    stat_fails: Option<(&'static str, i32)>,
}

impl Drive {
    fn wait(&mut self) -> Option<u32> {
        self.calls += 1;
        // What is resumed was answered `Later`, and is resumed once.
        if let Some(operation) = self.resumed.take() {
            let at = self.waits.iter().position(|&n| n == operation);
            self.waits.remove(at.expect("a call that was made again"));
        }
        (self.later && self.calls % 2 == 1).then(|| {
            self.operations.push(self.calls);
            self.waits.push(self.calls);
            self.calls
        })
    }

    fn file(&self, path: &[u8]) -> Option<&Vec<u8>> {
        let found = self.files.iter().find(|file| file.0.as_bytes() == path);
        found.map(|file| &file.1)
    }
}

fn mark(content: &[u8]) -> u32 {
    let mix = |sum: u32, &byte: &u8| sum.wrapping_mul(31).wrapping_add(byte.into());
    content.iter().fold(7, mix) & crate::MARK_MASK
}

impl Files for Drive {
    fn resume(&mut self, operation: Option<u32>) {
        self.resumed = operation;
    }

    fn stat(&mut self, path: &[u8]) -> Answer<Stat> {
        if let Some(operation) = self.wait() {
            return Answer::Later(operation);
        }
        if let Some((_, errno)) = self.stat_fails.take_if(|f| f.0.as_bytes() == path) {
            return Answer::Failed(errno);
        }
        let mut folder = path.to_vec();
        folder.push(b'/');
        let inside = self
            .files
            .iter()
            .any(|file| file.0.as_bytes().starts_with(&folder));
        Answer::Now(match (self.file(path), inside) {
            (Some(content), _) => {
                let claimed = self.claimed.filter(|c| c.0.as_bytes() == path);
                Stat::File {
                    size: claimed.map_or(content.len() as u32, |c| c.1),
                    mark: mark(content),
                }
            }
            (None, true) => Stat::Folder,
            (None, false) => Stat::Missing,
        })
    }

    fn read(&mut self, path: &[u8], given: u32, offset: u32, into: &mut [u8]) -> Answer<usize> {
        if let Some(operation) = self.wait() {
            return Answer::Later(operation);
        }
        if let Some(errno) = self.read_fails.take() {
            return Answer::Failed(errno);
        }
        let Some(content) = self.file(path) else {
            return Answer::Failed(2);
        };
        if given != mark(content) {
            return Answer::Failed(5);
        }
        let rest = content.get(offset as usize..).unwrap_or_default();
        let count = rest.len().min(into.len());
        into[..count].copy_from_slice(&rest[..count]);
        Answer::Now(count)
    }
}

impl Host for Drive {
    fn write(&mut self, bytes: &[u8]) {
        self.output.extend(bytes);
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

fn drive(files: &[(&'static str, &str)]) -> Drive {
    Drive {
        files: files
            .iter()
            .map(|&(path, text)| (path, text.as_bytes().to_vec()))
            .collect(),
        ..Drive::default()
    }
}

/// How a test drives the VM.
#[derive(Clone, Copy)]
struct How {
    fuel: u32,
    collect: bool,
    later: bool,
}

const AT_ONCE: How = How {
    fuel: u32::MAX,
    collect: false,
    later: false,
};
const HOWS: [How; 4] = [
    AT_ONCE,
    How {
        fuel: 1,
        collect: false,
        later: false,
    },
    How {
        fuel: 1,
        collect: true,
        later: false,
    },
    How {
        fuel: 1,
        collect: false,
        later: true,
    },
];

fn finish(vm: &mut Vm<'_>, how: How) -> Status {
    loop {
        if how.collect {
            vm.collect_garbage().unwrap();
        }
        match vm.run(how.fuel) {
            Status::Spent => {}
            Status::Waiting(operation) => {
                let drive = vm.host.as_any().downcast_mut::<Drive>().unwrap();
                let at = drive.operations.iter().position(|&n| n == operation);
                drive
                    .operations
                    .remove(at.expect("an operation of the host"));
                assert!(vm.expects(operation));
                assert!(vm.deliver(operation, Value::NONE));
                // The result is there and the frame has not run.
                assert!(vm.expects(operation));
            }
            status => {
                // The VM has said of every wait that it is resumed.
                let drive = vm.host.as_any().downcast_mut::<Drive>().unwrap();
                assert!(drive.waits.is_empty(), "{:?}", drive.waits);
                return status;
            }
        }
    }
}

/// What the program writes, with the report of an uncaught exception.
fn ran(files: &mut Drive, how: How, program: &str) -> String {
    outcome(files, how, |vm| {
        vm.start_source(program.as_bytes(), "main.py", Input::File)
    })
}

/// The output of the program that `start` gives the VM.
fn outcome(
    files: &mut Drive,
    how: How,
    start: impl FnOnce(&mut Vm<'_>) -> Result<(), Fault>,
) -> String {
    let room = Room::default();
    let mut arena = std::vec![0; 256 * 1024];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    files.later = how.later;
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, files).unwrap();
    start(&mut vm).unwrap();
    vm.set_arguments(&["main.py"], &[""]).unwrap();
    match finish(&mut vm, how) {
        Status::Finished => {}
        Status::Failed => while !vm.print_exception(u32::MAX).unwrap() {},
        status => panic!("{status:?} {:?}", vm.error()),
    }
    let drive = vm.host.as_any().downcast_mut::<Drive>().unwrap();
    String::from_utf8(drive.output.clone()).unwrap()
}

/// The program writes this however it is driven.
#[track_caller]
fn writes(files: &[(&'static str, &str)], program: &str, expected: &str) {
    for how in HOWS {
        let got = ran(&mut drive(files), how, program);
        assert_eq!(
            got, expected,
            "fuel {} collect {} later {}",
            how.fuel, how.collect, how.later
        );
    }
}

#[test]
fn a_module_of_a_file() {
    writes(
        &[("mod.py", "x = 1\n")],
        "import sys, mod\nprint(mod.x, mod.__name__, mod.__file__, mod is sys.modules['mod'])\nprint(mod)\n",
        "1 mod mod.py True\n<module 'mod' from 'mod.py'>\n",
    );
}

/// Stock MicroPython writes the same for these.
#[test]
fn packages_and_relative_imports() {
    let files = [
        (
            "pkg/__init__.py",
            "from . import other as o\nfrom .other import v as rel\n",
        ),
        ("pkg/other.py", "v = 3\n"),
        (
            "pkg/sub/__init__.py",
            "from .. import other\nfrom ..other import v as up\nfrom . import leaf\n",
        ),
        ("pkg/sub/leaf.py", "v = 4\n"),
        ("ns/inner.py", "v = 5\n"),
    ];
    writes(
        &files,
        "import pkg.sub.leaf\n\
         print(pkg.sub.leaf.v, pkg.__name__, pkg.__path__, pkg.__file__)\n\
         from pkg import other\n\
         print(other.v, pkg.other is other, pkg.rel, pkg.sub.up)\n\
         from pkg.sub import leaf as l2\n\
         print(l2 is pkg.sub.leaf)\n\
         import ns.inner\n\
         print(ns.inner.v, hasattr(ns, '__file__'), ns.__path__)\n\
         m = __import__('pkg.sub.leaf')\n\
         print(m.__name__, __import__('pkg.sub.leaf', None, None, ('v',)).__name__)\n",
        "4 pkg pkg pkg/__init__.py\n3 True 3 3\nTrue\n5 False ns\npkg pkg.sub.leaf\n",
    );
}

#[test]
fn a_circle_of_imports_sees_the_module_as_far_as_it_is() {
    let files = [
        ("a.py", "before = 1\nimport b\nafter = 2\n"),
        (
            "b.py",
            "import a\nseen = (hasattr(a, 'before'), hasattr(a, 'after'))\n",
        ),
    ];
    writes(
        &files,
        "import a\nprint(a.after, a.b.seen)\n",
        "2 (True, False)\n",
    );
}

#[test]
fn a_module_that_fails_is_not_kept() {
    let files = [
        ("bad.py", "raise ValueError('x')\n"),
        ("outer/__init__.py", "ran = 1\n"),
        ("outer/boom.py", "raise ValueError('y')\n"),
        ("wrong.py", "x = (\n"),
    ];
    writes(
        &files,
        "import sys\n\
         for name in ('bad', 'outer.boom', 'wrong'):\n\
         \x20   try:\n\
         \x20       __import__(name)\n\
         \x20   except (ValueError, SyntaxError) as e:\n\
         \x20       print(type(e).__name__, name in sys.modules, 'outer' in sys.modules)\n",
        "ValueError False False\nValueError False True\nSyntaxError False True\n",
    );
}

#[test]
fn what_a_module_says_of_itself_counts() {
    let files = [
        ("swap.py", "import sys\nsys.modules['swap'] = 42\n"),
        (
            "lazy.py",
            "hello = 'h'\ndef __getattr__(n):\n    return 'got ' + n\n",
        ),
        (
            "allmod.py",
            "__all__ = ('one', 'two')\none = 1\ntwo = 2\nthree = 3\n",
        ),
        ("star.py", "pub = 1\n_hidden = 2\n"),
    ];
    writes(
        &files,
        "import sys, swap, lazy\n\
         print(type(swap).__name__, sys.modules['swap'])\n\
         print(lazy.hello, lazy.z)\n\
         from lazy import q\n\
         print(q)\n\
         from allmod import *\n\
         try:\n    three\nexcept NameError:\n    print(one, two)\n\
         from star import *\n\
         try:\n    _hidden\nexcept NameError:\n    print(pub)\n",
        "module 42\nh got z\ngot q\n1 2\n1\n",
    );
}

#[test]
fn the_main_module_can_be_imported() {
    writes(
        &[],
        "x = 1\nimport __main__\nprint(__main__.__name__, __main__.x, __main__ is __import__('__main__'))\n",
        "__main__ 1 True\n",
    );
}

#[test]
fn what_cannot_be_imported() {
    writes(
        &[("pkg/__init__.py", "")],
        "def tried(f):\n\
         \x20   try:\n\
         \x20       f()\n\
         \x20   except Exception as e:\n\
         \x20       print(type(e).__name__, e)\n\
         tried(lambda: __import__(''))\n\
         tried(lambda: __import__(1))\n\
         tried(lambda: __import__('x', None, None, None, -1))\n\
         tried(lambda: __import__('nothing.here'))\n\
         tried(lambda: __import__('pkg.nothing'))\n\
         try:\n\
         \x20   from pkg import nothing\n\
         except ImportError as e:\n\
         \x20   print(e)\n\
         try:\n\
         \x20   from . import x\n\
         except Exception as e:\n\
         \x20   print(type(e).__name__)\n",
        "ValueError \nTypeError can't convert 'int' object to str implicitly\nValueError \n\
         ImportError no module named 'nothing'\nImportError no module named 'pkg.nothing'\n\
         no module named 'pkg.nothing'\nImportError\n",
    );
}

#[test]
fn a_file_comes_before_an_extensible_built_in() {
    writes(
        &[("struct.py", "mine = 1\n"), ("gc.py", "mine = 1\n")],
        "import struct, gc, json\nprint(hasattr(struct, 'mine'), hasattr(gc, 'mine'), json.dumps(1))\n",
        "True False 1\n",
    );
}

#[test]
fn execfile_runs_a_file_in_namespaces() {
    writes(
        &[("run.py", "y = x + 1\n")],
        "x = 1\nexecfile('run.py')\nprint(y)\ng = {'x': 5}\nexecfile('run.py', g)\nprint(g['y'])\n\
         try:\n    execfile('none.py')\nexcept OSError as e:\n    print(e)\n",
        "2\n6\n[Errno 2] ENOENT\n",
    );
}

#[test]
fn a_long_file_is_read_in_pieces() {
    let long = format!("#{}\nv = 7\n", "#".repeat(20_000));
    let mut files = drive(&[]);
    files.files.push(("long.py", long.into_bytes()));
    let got = ran(&mut files, HOWS[3], "import long\nprint(long.v)\n");
    assert_eq!(got, "7\n");
}

#[test]
fn a_file_that_is_shorter_than_it_was_is_an_error() {
    let mut files = drive(&[("short.py", "x = 1\n")]);
    files.claimed = Some(("short.py", 5000));
    let got = ran(
        &mut files,
        AT_ONCE,
        "import sys\ntry:\n    import short\nexcept OSError as e:\n    print(e, 'short' in sys.modules)\n",
    );
    assert_eq!(got, "[Errno 5] EIO False\n");
}

#[test]
fn a_file_too_large_for_the_arena_is_a_memory_error() {
    let mut files = drive(&[("big.py", "x = 1\n")]);
    files.claimed = Some(("big.py", 4_000_000));
    let got = ran(
        &mut files,
        AT_ONCE,
        "try:\n    import big\nexcept MemoryError:\n    print('memory')\n",
    );
    assert_eq!(got, "memory\n");
}

#[test]
fn stop_ends_an_import_in_every_phase() {
    let source = format!("v = [{}]\n", "1,".repeat(60));
    for steps in (0..100_000).step_by(37) {
        let mut files = drive(&[]);
        files.files.push(("m.py", source.clone().into_bytes()));
        files.later = true;
        let room = Room::default();
        let mut arena = std::vec![0; 256 * 1024];
        let mut stack = std::vec![Value::NULL; room.stack];
        let mut frames = std::vec![Frame::EMPTY; room.frames];
        let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut files).unwrap();
        vm.start_source(b"import m\nprint('done')\n", "main.py", Input::File)
            .unwrap();
        vm.set_arguments(&["main.py"], &[""]).unwrap();
        let mut status = Status::Spent;
        for _ in 0..steps {
            status = vm.run(1);
            if let Status::Waiting(operation) = status {
                assert!(vm.deliver(operation, Value::NONE));
            } else if status != Status::Spent {
                break;
            }
        }
        if status == Status::Finished {
            return;
        }
        vm.raise(crate::object::KEYBOARD_INTERRUPT).unwrap();
        // It ends before long, and not with a corrupt VM.
        let how = How {
            later: true,
            ..AT_ONCE
        };
        let status = loop {
            match vm.run(how.fuel) {
                Status::Spent => {}
                Status::Waiting(operation) => assert!(vm.deliver(operation, Value::NONE)),
                status => break status,
            }
        };
        assert!(
            matches!(status, Status::Failed | Status::Finished),
            "after {steps}: {status:?}"
        );
    }
    panic!("the import takes more steps than the test makes");
}

/// As `import_star.py` of MicroPython: `__getattr__` is asked for `__all__`,
/// and only its `AttributeError` means that there is none.
#[test]
fn getattr_of_a_module_is_asked_for_all() {
    let files = [
        (
            "none.py",
            "pub = 1\ndef __getattr__(n):\n    raise AttributeError(n)\n",
        ),
        (
            "list.py",
            "def __getattr__(n):\n    return ['made'] if n == '__all__' else 2\n",
        ),
        ("bad.py", "def __getattr__(n):\n    raise ValueError(n)\n"),
    ];
    writes(
        &files,
        "from none import *\nprint(pub)\nfrom list import *\nprint(made)\n\
         try:\n    from bad import *\nexcept ValueError as e:\n    print(e)\n",
        "1\n2\n__all__\n",
    );
}

#[test]
fn texts_that_are_longer_than_a_path_raise() {
    writes(
        &[],
        "try:\n    execfile('a' * 600)\nexcept RuntimeError as e:\n    print(e)\ntry:\n    __import__('x', {'__name__': 'a.' * 300}, None, None, 1)\nexcept RuntimeError as e:\n    print(e)\ntry:\n    __import__('b' * 200, {'__name__': 'a' * 400 + '.m'}, None, None, 1)\nexcept RuntimeError:\n    print('joined')\ntry:\n    __import__('x', {'__name__': 'a' * 600}, None, None, 1)\nexcept ImportError as e:\n    print(e)\ntry:\n    __import__('x', {'__name__': 'a' * 4097}, None, None, 1)\nexcept RuntimeError as e:\n    print(e)\n",
        "name too long\nname too long\njoined\ncan't perform relative import\nname too long\n",
    );
}

#[test]
fn dots_make_no_empty_part() {
    let program = "def t(name):\n    try:\n        __import__(name)\n    except ImportError as e:\n        print(e)\nfor name in ('.a', '..', '...', 'a..b', 'a.', '.a.b', '.gc'):\n    t(name)\n";
    writes(
        &[("a/__init__.py", ""), ("./__init__.py", "")],
        program,
        "no module named '.a'\nno module named '..'\nno module named '..'\nno module named 'a.'\nno module named 'a.'\nno module named '.a'\nno module named '.gc'\n",
    );
}

#[test]
fn odd_globals_and_paths() {
    writes(
        &[("d/x.py", ""), ("bad.mpy", "x = 1\nprint('source', x)\n")],
        "def t(f, *a):\n    try:\n        f(*a)\n    except (KeyError, TypeError, OSError) as e:\n        print(type(e).__name__, e)\nt(__import__, 'x', {}, None, None, 1)\nt(__import__, 'x', {'__name__': 1}, None, None, 1)\nt(execfile, 'd')\nt(execfile, 'bad.mpy')\n",
        "KeyError __name__\nTypeError can't convert 'int' object to str implicitly\nOSError [Errno 21] EISDIR\nsource 1\n",
    );
}

#[test]
fn a_submodule_that_its_parent_does_not_take_is_not_kept() {
    writes(
        &[("p/s.py", "")],
        "import sys\nclass P:\n    __path__ = 'p'\n    def __setattr__(self, name, value):\n        raise ValueError\nsys.modules['p'] = P()\ntry:\n    import p.s\nexcept ValueError:\n    print('p.s' in sys.modules)\n",
        "False\n",
    );
}

/// The output of `program`, whose function `h` is called from outside once,
/// `steps` runs of one unit of fuel after it first asked the host, or as soon
/// after them as the VM
/// takes it. The host answers every other call later. `None` when the program
/// ended before the call.
fn with_a_call(files: &[(&'static str, &str)], program: &str, steps: usize) -> Option<String> {
    let mut files = drive(files);
    files.later = true;
    let room = Room::default();
    let mut arena = std::vec![0; 256 * 1024];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut files).unwrap();
    vm.start_source(program.as_bytes(), "main.py", Input::File)
        .unwrap();
    vm.set_arguments(&["main.py"], &[""]).unwrap();
    let mut called = false;
    // The run that first asked the host: before the import nothing is tried.
    let mut asked = None;
    for run in 0.. {
        let drive = vm.host.as_any().downcast_mut::<Drive>().unwrap();
        if asked.is_none() && drive.calls > 0 {
            asked = Some(run);
        }
        if !called
            && asked.is_some_and(|asked| run - asked >= steps)
            && !vm.globals.is_null()
            && let Some(function) = vm.global(vm.globals, "h")
        {
            called = vm.interrupt(function, &[]);
        }
        match vm.run(1) {
            Status::Spent => {}
            Status::Waiting(operation) => assert!(vm.deliver(operation, Value::NONE)),
            Status::Finished => break,
            status => {
                while !vm.print_exception(u32::MAX).unwrap() {}
                let drive = vm.host.as_any().downcast_mut::<Drive>().unwrap();
                panic!("{status:?} {}", String::from_utf8_lossy(&drive.output));
            }
        }
    }
    let drive = vm.host.as_any().downcast_mut::<Drive>().unwrap();
    called.then(|| String::from_utf8(drive.output.clone()).unwrap())
}

/// Wherever the call comes, each body runs once.
#[track_caller]
fn runs_once(files: &[(&'static str, &str)], program: &str, stride: usize, expected: &[&str]) {
    for steps in (0..).step_by(stride) {
        let Some(output) = with_a_call(files, program, steps) else {
            assert!(steps > 100, "no call was made");
            return;
        };
        let mut lines: Vec<&str> = output.lines().collect();
        lines.sort_unstable();
        assert_eq!(lines, expected, "call after {steps}: {output}");
    }
}

#[test]
fn two_imports_at_once_make_one_module() {
    runs_once(
        &[("m.py", "print('body')\n")],
        "def h():\n    import m\nimport sys\nimport m\nfor x in (1, 2, 3):\n    pass\nprint(m is sys.modules['m'])\n",
        5,
        &["True", "body"],
    );
    runs_once(
        &[
            ("pkg/__init__.py", "print('pkg')\n"),
            ("pkg/sub/__init__.py", "print('sub')\n"),
            ("pkg/sub/leaf.py", "print('leaf')\n"),
        ],
        "def h():\n    import pkg.sub.leaf\nimport sys\nimport pkg.sub.leaf\nfor x in (1, 2, 3):\n    pass\nprint(pkg.sub is sys.modules['pkg.sub'], pkg.sub.leaf is sys.modules['pkg.sub.leaf'])\n",
        29,
        &["True True", "leaf", "pkg", "sub"],
    );
}

#[test]
fn stop_ends_an_import_of_a_long_text() {
    let program = "try:\n    execfile('a' * 600)\nexcept RuntimeError:\n    pass\ntry:\n    __import__('x', {'__name__': 'a.' * 300}, None, None, 1)\nexcept RuntimeError:\n    pass\ntry:\n    __import__('b' * 200, {'__name__': 'a' * 400 + '.m'}, None, None, 1)\nexcept RuntimeError:\n    pass\n";
    for steps in (0..100_000).step_by(97) {
        let mut files = drive(&[]);
        let room = Room::default();
        let mut arena = std::vec![0; 256 * 1024];
        let mut stack = std::vec![Value::NULL; room.stack];
        let mut frames = std::vec![Frame::EMPTY; room.frames];
        let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut files).unwrap();
        vm.start_source(program.as_bytes(), "main.py", Input::File)
            .unwrap();
        let mut status = Status::Spent;
        for _ in 0..steps {
            status = vm.run(1);
            if status != Status::Spent {
                break;
            }
        }
        if status == Status::Finished {
            return;
        }
        vm.raise(crate::object::KEYBOARD_INTERRUPT).unwrap();
        for _ in 0..10_000 {
            status = vm.run(1);
            if status != Status::Spent {
                break;
            }
        }
        assert!(
            matches!(status, Status::Failed | Status::Finished),
            "stop after {steps}: {status:?}"
        );
    }
    panic!("the program did not end");
}

#[test]
fn what_a_module_has_is_not_a_submodule() {
    writes(
        &[
            ("pkg/__init__.py", "x = 1\n"),
            ("pkg/__dict__.py", "print('ran')\n"),
            ("pkg/__class__.py", "print('ran')\n"),
        ],
        "from pkg import __dict__ as d, __class__ as c\nprint(d['x'], c.__name__)\n",
        "1 module\n",
    );
}

/// The steps that `from m import *` takes after `m` has run.
fn steps_of_a_star(module: &'static str) -> usize {
    let mut files = drive(&[("m.py", module)]);
    let room = Room::default();
    let mut arena = std::vec![0; 1024 * 1024];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut files).unwrap();
    let program = "import m\nprint('go')\nfrom m import *\nprint(y)\n";
    vm.start_source(program.as_bytes(), "main.py", Input::File)
        .unwrap();
    vm.set_arguments(&["main.py"], &[""]).unwrap();
    let mut steps = 0;
    loop {
        let status = vm.run(1);
        let drive = vm.host.as_any().downcast_mut::<Drive>().unwrap();
        steps += usize::from(!drive.output.is_empty());
        match status {
            Status::Spent => {}
            Status::Finished => break,
            status => panic!("{status:?} {:?}", vm.error()),
        }
    }
    let drive = vm.host.as_any().downcast_mut::<Drive>().unwrap();
    assert_eq!(drive.output, b"go\n2\n");
    steps
}

#[test]
fn a_star_import_walks_deleted_keys_in_steps() {
    let plain = steps_of_a_star("y = 2\n");
    let deleted = steps_of_a_star(
        "import m\nd = m.__dict__\nfor i in range(4096):\n    d[i] = 1\nfor i in range(4096):\n    del d[i]\ny = 2\n",
    );
    assert!(deleted >= plain + 60, "{plain} {deleted}");
}

/// The host fails once. Whatever the arena holds at that moment, the program
/// gets that error or runs out of memory, and the host is not asked again.
fn a_failure_is_not_lost(program: &str, files: fn() -> Drive) {
    let mut seen = 0;
    for garbage in 0..600 {
        let mut files = files();
        let room = Room::default();
        let mut arena = std::vec![0; 12 * 1024 / 4];
        let mut stack = std::vec![Value::NULL; room.stack];
        let mut frames = std::vec![Frame::EMPTY; room.frames];
        let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut files).unwrap();
        let program = program.replace("GARBAGE", &format!("{garbage}"));
        vm.start_source(program.as_bytes(), "main.py", Input::File)
            .unwrap();
        vm.set_arguments(&["main.py"], &[""]).unwrap();
        match finish(&mut vm, AT_ONCE) {
            Status::Finished => {
                let drive = vm.host.as_any().downcast_mut::<Drive>().unwrap();
                let output = String::from_utf8_lossy(&drive.output);
                assert_eq!(output, "5\n", "garbage {garbage}");
                seen += 1;
            }
            _ => {
                let error = format!("{:?}", vm.error());
                assert!(error.contains("Memory"), "garbage {garbage}: {error}");
            }
        }
    }
    assert!(seen > 300, "{seen}");
}

#[test]
fn a_failed_read_or_stat_is_asked_once() {
    let program = "for i in range(GARBAGE):\n    [i]\ntry:\n    import m\n    print('lost')\nexcept OSError as e:\n    print(e.errno)\n";
    a_failure_is_not_lost(program, || Drive {
        read_fails: Some(5),
        ..drive(&[("m.py", "")])
    });
    let program = "for i in range(GARBAGE):\n    [i]\ntry:\n    execfile('m.py')\n    print('lost')\nexcept OSError as e:\n    print(e.errno)\n";
    a_failure_is_not_lost(program, || Drive {
        stat_fails: Some(("m.py", 5)),
        ..drive(&[("m.py", "")])
    });
}

#[test]
fn execfile_gives_the_number_of_a_failed_stat() {
    let mut files = drive(&[("loop", "")]);
    files.stat_fails = Some(("loop", 40));
    let program = "try:\n    execfile('loop')\nexcept OSError as e:\n    print(e.errno)\n";
    assert_eq!(ran(&mut files, AT_ONCE, program), "40\n");
}

#[test]
fn an_entry_of_the_path_that_is_too_long_is_passed_over() {
    writes(
        &[("m.py", "x = 1\n")],
        "import sys\nsys.path = ('x' * 600, '')\nimport m\nprint(m.x)\n",
        "1\n",
    );
}

#[test]
fn an_empty_path_leaves_only_the_built_in_modules() {
    writes(
        &[("json.py", "x = 1\n")],
        "import sys, json\nprint(json.x)\nsys.path.clear()\nimport json\nprint(hasattr(json, 'x'), json is __import__('json'))\n",
        "1\nFalse True\n",
    );
}

#[test]
fn a_module_that_a_call_imported_is_found_by_the_search_it_broke() {
    let program = "def h():\n    import sys\n    sys.path = ('c',)\n    import m\nimport sys\nsys.path = ('a', 'b')\ntry:\n    import m\n    print('found')\nexcept ImportError:\n    print('no')\nfor x in (1, 2, 3):\n    pass\n";
    // A later call can find that the import has already failed.
    let output = with_a_call(&[("c/m.py", "print('body')\n")], program, 0);
    assert_eq!(output.unwrap(), "body\nfound\n");
}

#[test]
fn a_star_import_has_one_allowance_for_a_step() {
    // Every 64th key stays, so no stretch of 64 entries is without one.
    let plain = steps_of_a_star("y = 2\n");
    let sparse = steps_of_a_star(
        "import m\nd = m.__dict__\nfor i in range(4096):\n    d['_%d' % i] = 1\nfor i in range(4096):\n    if i % 64:\n        del d['_%d' % i]\ny = 2\n",
    );
    assert!(sparse >= plain + 60, "{plain} {sparse}");
}

#[test]
fn a_name_is_asked_for_if_it_fits_in_a_path() {
    // A path of 508 bytes. The name of an `__init__.mpy` would not fit beside
    // it, and a source could not be compiled under a name so long.
    let folder = "d".repeat(502);
    let mut files = drive(&[]);
    let image = super::unwrap_tests::compile("x = 1\n");
    files.files.push((format!("{folder}/m.mpy").leak(), image));
    let program = format!("import sys\nsys.path = ('{folder}',)\nimport m\nprint(m.x)\n");
    assert_eq!(ran(&mut files, AT_ONCE, &program), "1\n");

    let program = "import sys\nsys.path = ('d' * 600, '')\nimport n\nprint(n.x)\n";
    writes(&[("n.py", "x = 2\n")], program, "2\n");
}

#[test]
fn dir_of_a_module_of_a_file_lists_its_globals() {
    writes(
        &[
            ("m.py", "x = 1\ndef f():\n    pass\n"),
            ("p/__init__.py", "y = 2\n"),
            ("p/sub.py", "z = 3\n"),
        ],
        "import m, p, p.sub\nprint(sorted(dir(m)))\nprint(sorted(dir(p)))\nprint(sorted(dir(p.sub)))\n",
        "['__class__', '__dict__', '__file__', '__name__', 'f', 'x']\n\
         ['__class__', '__dict__', '__file__', '__name__', '__path__', 'sub', 'y']\n\
         ['__class__', '__dict__', '__file__', '__name__', 'z']\n",
    );
}

/// What a program that is a file or a module writes, however it is driven.
#[track_caller]
fn starts(files: &[(&'static str, &str)], module: bool, what: &str, expected: &str) {
    for how in HOWS {
        let got = outcome(&mut drive(files), how, |vm| match module {
            true => vm.start_module(what),
            false => vm.start_file(what),
        });
        assert_eq!(
            got, expected,
            "fuel {} collect {} later {}",
            how.fuel, how.collect, how.later
        );
    }
}

#[test]
fn a_program_of_a_file() {
    starts(
        &[(
            "app/main.py",
            "import sys, __main__\nx = 1\nprint(__name__, __file__, __main__.x, 'x' in sys.modules)\n",
        )],
        false,
        "app/main.py",
        "__main__ app/main.py 1 False\n",
    );
    starts(
        &[("bad.py", "x = 1\n1 // 0\n")],
        false,
        "bad.py",
        "Traceback (most recent call last):\n  File \"bad.py\", line 2, in <module>\nZeroDivisionError: divide by zero\n",
    );
    starts(&[], false, "gone.py", "OSError: [Errno 2] ENOENT\n");
}

#[test]
fn a_program_of_a_module() {
    let files = &[
        ("pkg/__init__.py", "print('init', __name__)\n"),
        (
            "pkg/run.py",
            "import sys\nfrom . import other\nprint(__name__, sys.modules['__main__'] is sys.modules['pkg.run'])\n",
        ),
        ("pkg/other.py", "print('other', __name__)\n"),
        (
            "pkg/__main__.py",
            "from .other import __name__ as n\nprint('main', __name__, n)\n",
        ),
    ];
    starts(
        files,
        true,
        "pkg.run",
        "init pkg\nother pkg.other\n__main__ True\n",
    );
    starts(
        files,
        true,
        "pkg",
        "init pkg\nother pkg.other\nmain __main__ pkg.other\n",
    );
}

#[test]
fn loading_an_image_charges_the_words_it_copies() {
    // 30,000 bytes are 15,000 words to read and write, about 940 of fuel.
    let source = format!("x = b'{}'\n", "a".repeat(30_000));
    let image = super::unwrap_tests::compile(&source);
    let mut files = drive(&[]);
    let room = Room::default();
    let mut arena = std::vec![0; 1024 * 1024];
    let mut stack = std::vec![Value::NULL; room.stack];
    let mut frames = std::vec![Frame::EMPTY; room.frames];
    let mut vm = Vm::new(&mut arena, &mut stack, &mut frames, &mut files).unwrap();
    vm.start(&image).unwrap();
    let mut slices = 0;
    while vm.is_loading() {
        assert_eq!(vm.run_load(100), Status::Spent);
        slices += 1;
    }
    assert!(slices >= 9, "{slices}");
}

#[test]
fn a_long_literal_keeps_its_characters() {
    // Characters of two and three bytes lie across the ends of the pieces.
    let source = format!("x = '{}'\n", "é€".repeat(1000));
    writes(
        &[("m.py", source.leak())],
        "import m\nprint(len(m.x), m.x == 'é€' * 1000)\n",
        "2000 True\n",
    );
    let mut files = drive(&[]);
    let mut bad = format!("x = '{}", "a".repeat(2000)).into_bytes();
    bad.extend(b"\xe2\x82'\n");
    files.files.push(("bad.py", bad));
    let output = ran(
        &mut files,
        AT_ONCE,
        "try:\n    import bad\nexcept SyntaxError:\n    print('bad')\n",
    );
    assert_eq!(output, "bad\n");
}

#[test]
fn a_program_of_a_module_goes_on_once() {
    let files = &[
        ("nested/__init__.py", ""),
        ("nested/__main__/__init__.py", "print('init', __name__)\n"),
        ("nested/__main__/__main__.py", "print('main', __name__)\n"),
    ];
    let expected = "init nested.__main__\nmain __main__\n";
    starts(files, true, "nested.__main__", expected);
    // From the package above, the `__main__` of `__main__` is not looked for.
    starts(files, true, "nested", "init nested.__main__\n");
}

#[test]
fn a_file_named_mpy_alone_is_a_source() {
    starts(&[(".mpy", "print(1)\n")], false, ".mpy", "1\n");
    starts(&[("d/.mpy", "print(2)\n")], false, "d/.mpy", "2\n");
}
