//! The built-in functions and attributes for introspection, and `**` of a
//! mapping. The expected texts are those of MicroPython.

use super::unwrap_tests::check;

#[test]
fn names_and_scopes() {
    check(
        r#"x = 5
def f(a):
    b = 2
    return a
class C:
    z = 1
    def m(s): pass
    print(sorted(k for k in locals() if k[0] != '_'), 'z' in dir())
c = C()
c.y = 2
print(callable(f), callable(C), callable(c), callable(x), callable([].append), callable(None))
print(id(c) == id(c), id(c) == id(C()), type(id(1)), type(id('a')))
print(..., repr(Ellipsis), type(...), [...], {...: 1}[Ellipsis], ... == Ellipsis, bool(...))
print(globals()['x'], locals() is globals())
globals()['late'] = 3
print(late)
def g():
    y = 1
    return 'x' in locals(), 'x' in dir()
print(g())
print('y' in dir(c), 'm' in dir(c), 'z' in dir(C), 'append' in dir([]), 'x' in dir())
for bad in (lambda: callable(), lambda: id(), lambda: dir(1, 2), lambda: globals(1)):
    try:
        bad()
    except TypeError:
        print('TypeError')
"#,
        r#"['m', 'z'] True
True True False False True False
True False <class 'int'> <class 'int'>
Ellipsis Ellipsis <class ''> [Ellipsis] 1 True True
5 True
3
(True, True)
True True True True True
TypeError
TypeError
TypeError
TypeError
"#,
    );
}

#[test]
fn function_names_and_hashes() {
    check(
        r#"x = 5
def f(): pass
def g(): yield 1
class C:
    def m(s): pass
def clo():
    y = 1
    return lambda: y
print(f.__name__, g.__name__, C().m.__name__, C.m.__name__)
for n, f in (("b", lambda: print.__name__), ("a", lambda: [].append.__name__), ("k", lambda: dict.fromkeys.__name__), ("i", lambda: int.__name__)):
    try:
        print(n, f())
    except AttributeError:
        print(n, "AttributeError")
print(f.__globals__ is globals(), clo().__globals__['x'], C().m.__globals__['x'], hasattr(print, '__globals__'))
print(type(hash(g())), {g(): 1} and 1)
for v in (range(3), slice, [], {}, set(), bytearray(1), memoryview(b'a')):
    try:
        hash(v)
        print('hashed')
    except TypeError:
        print('TypeError')
    try:
        {v: 1}
        print('key')
    except TypeError:
        print('TypeError')
"#,
        r#"f g m m
b AttributeError
a AttributeError
k AttributeError
i int
True 5 5 False
<class 'int'> 1
TypeError
TypeError
hashed
key
TypeError
TypeError
TypeError
TypeError
TypeError
TypeError
TypeError
TypeError
TypeError
TypeError
"#,
    );
}

#[test]
fn slices_and_super() {
    check(
        r#"class S:
    def __getitem__(s, i):
        return i
a = S()[1:2]
b = S()[:7:2]
print(a, b, a.start, a.stop, a.step, b.start, b.stop, b.step)
print(a.indices(10), b.indices(5), S()[::-1].indices(4), S()[-100:100].indices(3))
for bad in (lambda: slice(1), lambda: a.indices(), lambda: a.indices('a'), lambda: a.nothing):
    try:
        bad()
    except (TypeError, AttributeError) as e:
        print(type(e).__name__)
class P:
    def __str__(s):
        return 'P!'
    def f(s):
        print(super())
        print(repr(super()), [super()])
P().f()
class I(int):
    def f(s):
        print(super(), super(I, I))
I(5).f()
class C:
    def __init__(s):
        print(str(super())[:18], [super()][0:1] and 1)
C()
"#,
        r#"slice(1, 2, None) slice(None, 7, 2) 1 2 None None 7 2
(1, 2, 1) (0, 5, 2) (3, -1, -1) (0, 3, 1)
TypeError
TypeError
TypeError
AttributeError
<super: <class 'P'>, P!>
<super: <class 'P'>, P!> [<super: <class 'P'>, P!>]
<super: <class 'I'>, 5> <super: <class 'I'>, <class 'I'>>
<super: <class 'C' 1
"#,
    );
}

#[test]
fn a_mapping_as_keywords_and_the_truth_of_exit() {
    check(
        r#"def kw(**k):
    return sorted(k.items())
class M:
    def keys(s):
        return ['a', 'b']
    def __getitem__(s, k):
        return k * 2
class K(M):
    def keys(s):
        return iter([1])
print(kw(**M()), kw(x=1, **M(), y=2))
for bad in (lambda: kw(a=1, **M()), lambda: kw(**K()), lambda: kw(**1)):
    try:
        bad()
    except (TypeError, AttributeError) as e:
        print(e)
class B:
    def __init__(s, v):
        s.v = v
    def __bool__(s):
        print('bool')
        return s.v
class CM:
    def __init__(s, r):
        s.r = r
    def __enter__(s):
        return s
    def __exit__(s, *a):
        return s.r
def w(r):
    try:
        with CM(r):
            raise KeyError(1)
    except KeyError:
        return 'raised'
    return 'swallowed'
print(w(B(True)), w(B(False)), w([]), w([1]))
"#,
        r#"[('a', 'aa'), ('b', 'bb')] [('a', 'aa'), ('b', 'bb'), ('x', 1), ('y', 2)]
function got multiple values for argument 'a'
can't convert 'int' object to str implicitly
'int' object has no attribute 'keys'
bool
bool
swallowed raised raised swallowed
"#,
    );
}

#[test]
fn throw_and_the_end_of_a_walk() {
    check(
        r#"def g():
    while True:
        try:
            yield 1
        except Exception as e:
            print('in', type(e).__name__, e.args, getattr(e, 'x', None))
class E(Exception):
    def __init__(s, *a):
        print('init', a)
        s.x = 7
class N(Exception):
    def __new__(cls, *a):
        print('new', a)
        return super().__new__(cls)
def d():
    yield from g()
def th(make, *a):
    x = make()
    next(x)
    try:
        return x.throw(*a)
    except TypeError as e:
        return 'TypeError'
print(th(g, E), th(g, E, 3), th(g, E(2), None), th(g, N, 4))
print(th(d, E, 5))
def ng():
    yield 1
print(th(ng, 123), th(d, 123))
class SI:
    def __getitem__(s, i):
        if i < 2:
            return i
        raise StopIteration(9)
def yf():
    v = yield from SI()
    print('v', v)
print(list(yf()), list(SI()), 1 in SI(), 5 in SI())
class Q(Exception):
    def __new__(cls, a):
        o = super().__new__(cls)
        o.k = a
        return o
print(Q(2).k, type(Q(3)) is Q)
"#,
        r#"init ()
in E () 7
in TypeError ('exceptions must derive from BaseException',) None
init (2,)
in E (2,) 7
in TypeError ('exceptions must derive from BaseException',) None
1 1 1 1
in TypeError ('exceptions must derive from BaseException',) None
1
in TypeError ('exceptions must derive from BaseException',) None
TypeError 1
v None
[0, 1] [0, 1] True False
2 True
"#,
    );
}
