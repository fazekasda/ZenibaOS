//! Our images against those of the stock `mpy-cross`, whose path is in
//! `MICROPY_MPYCROSS`. Without it the test says so and does nothing.
//!
//! Floats are left out: the digits differ, see DESIGN.md.

extern crate std;

use std::format;
use std::io::Write;
use std::process::Command;
use std::string::String;
use std::vec::Vec;

use super::CompileError;
use super::tests::{WORDS, compile, compile_block, single_image};
use crate::object;

/// The image of `mpy-cross`, or what it says about an error.
pub(super) fn mpy_cross(program: &str, at: usize, source: &str) -> Result<Vec<u8>, String> {
    let directory = std::env::temp_dir().join(format!("zeniba-mpy-{}-{at}", std::process::id()));
    std::fs::create_dir_all(&directory).unwrap();
    let input = directory.join("t.py");
    let output = directory.join("t.mpy");
    std::fs::write(&input, source).unwrap();
    let run = Command::new(program)
        .args(["-s", "t.py", "-o"])
        .arg(&output)
        .arg(&input)
        .output()
        .unwrap();
    let result = if run.status.success() {
        Ok(std::fs::read(&output).unwrap())
    } else {
        Err(String::from_utf8_lossy(&run.stderr).into_owned())
    };
    std::fs::remove_dir_all(&directory).unwrap();
    result
}

/// The end of the traceback of an error, as `mpy-cross` writes it.
fn traceback(error: CompileError, line: u32, block: &str) -> String {
    let class = match error.class() {
        object::SYNTAX_ERROR => "SyntaxError",
        object::RUNTIME_ERROR => "RuntimeError",
        _ => "NotImplementedError",
    };
    format!("line {line}, in {block}\n{class}: {error}\n")
}

/// Sources that compile. Each has to give the same bytes.
const SOURCES: &[&str] = &[
    // Constants and names.
    "x = 1\ny = -16\nz = 48\nw = -100000\nv = 100000000000000000000\n",
    "x = 'ab'\ny = 'a longer text'\nz = b'bytes'\nw = (1, 'a', None, ...)\nx = True or False\n",
    "x = 'a longer text'\ny = 'a longer text'\nz = 'print'\nA = const(5)\nprint(A)\n",
    "1\n'a'\nif 0:\n    x = 1\nif 1:\n    y = 2\n",
    // Operators.
    "x = a + b * c - d // e % f / g @ h ** i\n",
    "x = a | b ^ c & d << e >> f\n",
    "x = -a\ny = +b\nz = ~c\nw = not d\n",
    "x = a < b\ny = a <= b > c >= d == e != f\n",
    "x = a in b\ny = a not in b\nz = a is b\nw = a is not b\n",
    "x = a or b or c and d and not e\ny = a if b else c\n",
    "a += 1\nb.c -= 2\nd[e] *= 3\nf //= 4\ng **= 5\nh <<= 1\n",
    // Calls, attributes, subscripts and displays.
    "f()\nf(a, b)\nf(k=a)\nf(a, k=b, j=c)\nf(*a, **b)\nf(a, *b, c=d, **e)\n",
    "a.f(b)\na.f(*b)\na.b.c()\na.b(k=1).c[0]\nsuper()\n",
    "a[0]\na[b:c]\na[:]\na[::b]\na[b:c:d]\na[b, c]\na[b:]\n",
    "x = []\ny = [a]\nz = [a, b]\nw = (a,)\nv = a, b\nu = ()\n",
    "x = {}\ny = {a: b}\nz = {a: b, c: d}\nw = {a}\nv = {a, b}\n",
    // Targets and `del`.
    "a.b = c\na[b] = c\na, b = c\n[a] = c\n[] = c\na, *b = c\na = b = c\n",
    "a, b = c, d\na, b, c = d, e, f\n(a, (b, c)) = d\n*a, b = c\n",
    "x: int\ny: int = 2\n",
    "del a\ndel a, b.c, d[0]\ndel (a, b)\n",
    // Conditions.
    "if a:\n    x = 1\nelif b:\n    x = 2\nelse:\n    x = 3\n",
    "if a and (b or not c):\n    pass\n",
    "global x\nx = 1\nx\n",
    // Longer chains.
    // Cells on both sides of the pieces of a search for them.
    "def f():\n    a = b = 0\n    c = d = e = 0\n    def g(h=a):\n        return e, c, a\n    class C:\n        x = d\n        y = [b for i in x]\n    return g, lambda: (b, d)\n",
    "x = a < b not in c is not d\n*(a, *b), c = d\na.b.c += 1\na().b = c\na[b] += c\n",
    // `lambda`, comprehensions, `yield` and the walrus.
    "f = lambda: 0\ng = lambda a, b=c, *d, e, f=g, **h: a\n",
    "f = lambda a: lambda b=1: a\nh = lambda *, k=c: 0\n",
    "f = lambda a, /, b: (a, b)\ng = lambda: (yield 1)\nh = lambda: (yield from a)\n",
    "x = [a for a in b]\ny = [a for a in b if a]\nz = {a: 1 for a in b}\n",
    "x = {a for a in b}\nf(a for a in b)\ny = [a for b in c if b for a in b]\n",
    "x = (a := 1)\n[y := a for a in b]\nf(c := 2)\n",
    "f = lambda: [y := a for a in b]\n",
    "global y\nx = [y := a for a in b]\n",
    "x = [(a, c) for a in b for c in a]\nf(x for x in (lambda: y)())\n",
    // Functions.
    "def f():\n    pass\n",
    "def f(a): return a\ndef g(): return\ndef h(): return 1, 2\n",
    "def f(a, b=c, *, d, e=g): pass\n",
    "def f(a: int, *b: x, c: y = 1, **d: z) -> r: pass\n",
    "def f(a, b=1, /, c=2, *d, **e):\n    return a, b, c, d, e\n",
    "def f(*, a):\n    a = 1\ndef g(*a): pass\ndef h(**a): pass\n",
    "def f(a, b, c): return a if b else c\n",
    "def f(a):\n    if a:\n        return 1\n    elif a > 1:\n        return\n    x = 2\n    return x\n",
    "def f():\n    'doc'\n    x: int\n    del x\n",
    "def f():\n    x = 1\n    def g():\n        nonlocal x\n        x = 2\n    return g\n",
    "def f(a, b):\n    def g(c=a):\n        def h():\n            return a + b + c\n        return h\n    return g\n",
    "def f(a, *b, **c):\n    return lambda: (a, b, c)\n",
    "def f(x):\n    return [x + y for y in x], {y for y in x}, (x for y in x)\n",
    "def f():\n    global y\n    (y := 1)\n    del y\n",
    "def f():\n    [y := a for a in b]\n    return y\n",
    "def f(self): super().g()\ndef g(a):\n    super().__init__(1, k=2)\n    return super()\n",
    "def f(self):\n    return super().x\n",
    "def f():\n    yield\n    x = yield 1\n    yield from x\n    return x\n",
    "@a\n@b.c(1)\n@d()\ndef f(): pass\n",
    "@micropython.bytecode\n@a\ndef f():\n    @b\n    def g(): pass\n    return g\n",
    "@d.e(f=lambda: 1)\ndef g(a, b=c, /, h: i = 1, *j, k, l=m, **n) -> o:\n    p = 1\n    def q(r=p):\n        nonlocal p\n        p = r if a else b\n        return lambda: p\n    return q if h else super()\n",
    "def f(a, b, c, d, e, f, g, h, i, j, k, l, m, n, o, p, q, r):\n    r = q\n    del r\n",
    "if a:\n    def f():\n        return\nelse:\n    def f():\n        pass\nif 0:\n    def g(): pass\n",
    // A `nonlocal` name that passes a function in between, and `del` of a
    // closed-over name.
    "def f():\n    x = 1\n    def g():\n        def h():\n            nonlocal x\n            x = 2\n        return h\n    return g\n",
    "def f():\n    x = 1\n    def g():\n        return x\n    del x\n",
    "def f(*, a=1): pass\ndef g(*b, c, d=e): pass\n",
    "def f(*a): super().g()\ndef h(**k): return super()\n",
    // Loops.
    "while a:\n    b\n",
    "while a:\n    b\nelse:\n    c\n",
    "while 1:\n    b\n",
    "while True:\n    break\nelse:\n    c\n",
    "while 0:\n    break\nelse:\n    c\n",
    "while False:\n    x = 1\n",
    "while not a and (b or c):\n    continue\n",
    "while a:\n    if b:\n        break\n    elif c:\n        continue\n    d\n",
    "while a:\n    while b:\n        break\n    else:\n        break\n    continue\n",
    "for a in b:\n    c\n",
    "for a in b:\n    c\nelse:\n    d\n",
    "for a, *b in c:\n    break\nfor a.x in c:\n    continue\nfor a[0] in c, d:\n    pass\n",
    "for a in b:\n    for c in d:\n        break\n    else:\n        break\n    while e:\n        break\n    break\n",
    "def f(x):\n    for a in x:\n        if a:\n            return a\n    while x:\n        for b in x:\n            continue\n        break\n",
    "for i in range(3):\n    i\n",
    "for i in range(a):\n    i\nelse:\n    b\n",
    "for i in range(1, 10):\n    break\nelse:\n    b\n",
    "for i in range(a, b, 2):\n    continue\n",
    "for i in range(a, b, -2):\n    break\n",
    "for i in range(100, -100, -100):\n    i\n",
    "for i in range(1, 100000000000000000000):\n    i\n",
    "for i in range(a.b, c(), 1):\n    i\nelse:\n    j\n",
    "for i in range(a, b, 0):\n    i\n",
    "for i in range(a, b, c):\n    i\n",
    "for i in range(a, b, 1, 2):\n    i\n",
    "for i in range():\n    i\n",
    "for i in range(*a):\n    i\nfor i in range(a, *b):\n    i\nfor i in range(**a):\n    i\nfor i in range(k=1):\n    i\n",
    "for i in range(a for a in b):\n    i\n",
    "for i, j in range(3):\n    i\nfor i.x in range(3):\n    i\nfor i in range(3).x:\n    i\nfor i in range(3)(4):\n    i\nfor i in a.range(3):\n    i\n",
    "def f(n):\n    for i in range(n):\n        for j in range(i, n):\n            if j:\n                break\n        else:\n            continue\n        return i\n    else:\n        return n\n",
    "for a in b:\n    for i in range(3):\n        break\n    else:\n        break\n",
    "f = [a for a in range(3)]\nfor i in range(x if y else z):\n    pass\n",
    "for i in range(-1):\n    pass\nfor i in range(0x7fffffff, +5):\n    pass\n",
    // Classes.
    "class C:\n    pass\n",
    "class C():\n    x = 1\n    y = x\n",
    "class C(A): pass\n",
    "class C(A, B, metaclass=M, k=1): pass\n",
    "class C(*a, **b): pass\nclass D(e, *a, f=1, **b): pass\n",
    "class C:\n    'doc'\n    def f(self):\n        return self\n",
    "class C:\n    def f(self):\n        super().f()\n",
    "class C:\n    def f(self):\n        return __class__\n    g = lambda self: super()\n",
    "class C:\n    __class__\n",
    "class C:\n    class D:\n        def f(self):\n            super().f()\n    x = D\n",
    "def f(a):\n    class C(a):\n        x = a\n        def g(self):\n            return a\n    return C\n",
    "def f():\n    x = 1\n    class C:\n        nonlocal x\n        x = 2\n        y = x\n    return x\n",
    "def f():\n    x = 1\n    class C:\n        x = 2\n        def g(self):\n            return x\n",
    "class C:\n    global x\n    x = 1\n    del x\n    z: int = 2\n",
    "x = 1\nclass C:\n    y = [x for x in range(3)]\n    z = (i for i in y)\n    for i in y:\n        break\n",
    "@a\n@b(1)\nclass C(D): pass\n",
    "for a in b:\n    class C:\n        while a:\n            break\n    break\n",
    "class C:\n    if a:\n        def f(): pass\n    else:\n        f = None\n",
    // `import`.
    "import a\n",
    "import a, b as c, d\n",
    "import a.b\n",
    "import a.b.c as d\n",
    "import a.b.c, d.e as f\n",
    "import abcdefghij.klmnopqrst.uvwxyz\nimport sys\nimport os.path\n",
    "from a import b\n",
    "from a import b as c, d\n",
    "from a.b import (c, d as e)\n",
    "from a import (b,)\n",
    "from . import a\n",
    "from .. import a\n",
    "from ... import a\n",
    "from .... import a\n",
    "from . . . . . import a\n",
    "from .a import b\n",
    "from ...a.b import c\n",
    "from a import *\n",
    "from a.b import *\n",
    "from . import *\n",
    "from ..a import *\n",
    "def f():\n    import a.b as c\n    from d import e\n    return c, e\n",
    "class C:\n    import a\n    from b import c\n",
    "def f():\n    global a\n    import a.b\n    def g():\n        return a\n",
    // Blocks.
    "try:\n    a\nexcept:\n    b\n",
    "try:\n    a\nexcept A:\n    b\nexcept (B, C) as e:\n    e\nexcept:\n    c\nelse:\n    d\n",
    "try:\n    a\nfinally:\n    b\n",
    "try:\n    a\nexcept A as e:\n    b\nelse:\n    c\nfinally:\n    d\n",
    "def f():\n    try:\n        return a\n    except A as e:\n        return e\n    finally:\n        b\n",
    "def f():\n    for x in a:\n        try:\n            continue\n        finally:\n            break\n",
    "for i in range(a):\n    with b:\n        try:\n            break\n        except:\n            continue\n",
    "while a:\n    try:\n        for x in b:\n            with c:\n                break\n    finally:\n        continue\n",
    "with a:\n    b\n",
    "with a as b, c, d() as (e, f.g):\n    h\n",
    "def f(a):\n    with a as b:\n        return b\n",
    "raise\n",
    "raise a\n",
    "raise a from b\n",
    "def f():\n    raise ValueError('no') from None\n",
    "assert a\n",
    "assert a, 'a message'\n",
    "assert not a or b, (a,\n    b)\n",
    "assert 0\n",
    "assert 1, a\n",
    "def f():\n    assert x\n    return AssertionError\n",
    "def j(*a):\n    class C:\n        a\n        import b as __class__\n",
    "",
    "# a comment\n",
    "\n\n",
];

/// Sources with an error, which both have to report with the same line, block,
/// class and text.
const ERRORS: &[&str] = &[
    "nonlocal x\n",
    "pass\n1 = x\n",
    "x = 1\nif x:\n    1 = x\n",
    "x = 1\nif x:\n    global x\n",
    "pass\nyield\n",
    "pass\nreturn\n",
    "pass\ndel 1\n",
    "pass\nf(a=1, b)\n",
    "pass\nf(**a, *b)\n",
    "pass\nx = *a\n",
    "pass\na, *b, *c = d\n",
    "pass\nf = lambda a=1, b: 0\n",
    "pass\ndef f(a=1, b): pass\n",
    "pass\ndef f(a=1, b: c): pass\n",
    "pass\ndef f(a, a): pass\n",
    "pass\ndef f(a, *a): pass\n",
    "pass\ndef f(**k, a): pass\n",
    "pass\ndef f(*a, *b): pass\n",
    "pass\ndef f(/): pass\n",
    "pass\n@micropython.foo\ndef f(): pass\n",
    "pass\n@micropython\ndef f(): pass\n",
    "pass\ndef f():\n    nonlocal x\n",
    "pass\ndef f(a):\n    global a\n",
    "pass\ndef f():\n    super()\n",
    "pass\ndef f():\n    x = 1\n    1 = x\n",
    "pass\ndef f(a, /, b, /): pass\n",
    "pass\ndef f(*, /): pass\n",
    "pass\ndef f(a=1,\n      b): pass\n",
    "pass\ndef f(a=1,\n      b: c): pass\n",
    "pass\ndef f(a,\n      b,\n      a): pass\n",
    "pass\ndef f(a,\n      *b,\n      *c): pass\n",
    "pass\ndef f(**k,\n      a): pass\n",
    "pass\ndef f(\n    a,\n    /,\n    b,\n    /,\n): pass\n",
    "pass\nbreak\n",
    "pass\ncontinue\n",
    "if a:\n    break\n",
    "while a:\n    pass\nelse:\n    break\n",
    "for a in b:\n    pass\nelse:\n    continue\n",
    "for i in range(3):\n    pass\nelse:\n    break\n",
    "while a:\n    def f():\n        break\n",
    "for a in b:\n    class C:\n        continue\n",
    "while 0:\n    pass\nbreak\n",
    "class C:\n    return\n",
    "class C:\n    yield\n",
    "def f():\n    class C:\n        nonlocal x\n",
    "def f():\n    from a import *\n",
    "class C:\n    from a import *\n",
    "pass\nfor 1 in a:\n    pass\n",
    "pass\nfor f() in range(3):\n    pass\n",
    "pass\nclass C(a=1, b): pass\n",
    "pass\nclass C(**a, *b): pass\n",
    "try:\n    pass\nexcept:\n    pass\nexcept A:\n    pass\n",
    "try:\n    a\nexcept:\n    break\n",
    "def f():\n    with a as 1:\n        pass\n",
];

/// Sources where `compile.c` goes on after the error and ends up with the line
/// of a later statement. We keep the line of the faulty node or of the
/// statement around it, which is given here.
pub(super) const OTHER_LINES: &[(&str, u32)] = &[
    ("pass\ndef f(a, a):\n    x = 1\n    y = 2\n", 2),
    ("pass\ndef f(/):\n    x = 1\n    y = 2\n", 2),
    ("pass\ndef f(**k, a):\n    x = 1\n    y = 2\n", 2),
    ("pass\nf = lambda a, a: [\n    x.y,\n    z.w]\n", 2),
    (
        "pass\n@micropython\n@a([\n    b.c,\n    d.e])\ndef f(): pass\n",
        2,
    ),
    (
        "pass\n@micropython.foo\n@a([\n    b.c,\n    d.e])\ndef f(): pass\n",
        2,
    ),
    ("pass\nif (1 := x):\n    y = 1\n    z = 2\n", 2),
    (
        "def f():\n    return 1 if (1 := x) else [\n        a.b,\n        c.d]\n",
        1,
    ),
];

#[test]
fn the_images_are_those_of_mpy_cross() {
    let Ok(program) = std::env::var("MICROPY_MPYCROSS") else {
        // Not through `eprintln`, which the test harness holds back.
        let _ = std::io::stderr()
            .write_all(b"SKIPPED: MICROPY_MPYCROSS is not set, nothing was compared\n");
        return;
    };
    let mut wrong = Vec::new();
    for (at, source) in SOURCES.iter().enumerate() {
        let theirs = mpy_cross(&program, at, source).unwrap();
        match compile(source) {
            Ok(ours) if ours == theirs => {}
            ours => wrong.push(format!(
                "{source:?}\n  ours   {ours:02x?}\n  theirs {theirs:02x?}"
            )),
        }
    }
    for (at, source) in ERRORS.iter().enumerate() {
        let theirs = mpy_cross(&program, SOURCES.len() + at, source);
        let ours = compile_block(WORDS, source, 1000);
        let same = match (&ours, &theirs) {
            (Err((error, line, block)), Err(said)) => {
                said.ends_with(&traceback(*error, *line, block))
            }
            _ => false,
        };
        if !same {
            wrong.push(format!(
                "{source:?}\n  ours   {ours:?}\n  theirs {theirs:?}"
            ));
        }
    }
    for (at, (source, line)) in OTHER_LINES.iter().enumerate() {
        let theirs = mpy_cross(&program, SOURCES.len() + ERRORS.len() + at, source);
        let ours = compile_block(WORDS, source, 1000);
        // The same but for the line.
        let same = match (&ours, &theirs) {
            (Err((error, found, block)), Err(said)) => {
                let end = traceback(*error, *found, block);
                let rest =
                    |text: &str| text.split_once(", in ").map(|(_, rest)| String::from(rest));
                found == line
                    && !said.ends_with(&end)
                    && rest(&end)
                        == rest(said.trim_start_matches("Traceback (most recent call last):\n"))
            }
            _ => false,
        };
        if !same {
            wrong.push(format!(
                "{source:?}\n  ours   {ours:?}\n  theirs {theirs:?}"
            ));
        }
    }
    assert!(
        wrong.is_empty(),
        "{} differ:\n{}",
        wrong.len(),
        wrong.join("\n")
    );
}

/// The `single` mode has no counterpart in `mpy-cross`, but what it prints a
/// value with is a call that a file can make.
#[test]
fn a_single_statement_is_a_call_of_the_printer() {
    let Ok(program) = std::env::var("MICROPY_MPYCROSS") else {
        let _ = std::io::stderr()
            .write_all(b"SKIPPED: MICROPY_MPYCROSS is not set, nothing was compared\n");
        return;
    };
    let cases = [
        ("x\n", "__repl_print__(x)\n"),
        ("1\n", "__repl_print__(1)\n"),
        ("'a longer text'\n", "__repl_print__('a longer text')\n"),
        ("x = 1\n", "x = 1\n"),
        (
            "a; b.c; d += 1\n",
            "__repl_print__(a); __repl_print__(b.c); d += 1\n",
        ),
        (
            "if a:\n    b, c\n    d += 1\n",
            "if a:\n    __repl_print__((b, c))\n    d += 1\n",
        ),
        (
            "for h in i:\n    h()\n",
            "for h in i:\n    __repl_print__(h())\n",
        ),
        ("class C:\n    x\n", "class C:\n    x\n"),
        ("def f():\n    y\n", "def f():\n    y\n"),
    ];
    for (at, (single, file)) in cases.iter().enumerate() {
        let theirs = mpy_cross(&program, 20_000 + at, file).unwrap();
        let ours = single_image(single);
        assert!(ours == theirs, "{single:?}\n{ours:02x?}\n{theirs:02x?}");
    }
}
