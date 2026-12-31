//! Instances of classes with a built-in base where an operation takes the value
//! of the base. The stock MicroPython prints the same, or raises where this VM
//! goes on, which `DESIGN.md` lists under the differences.

extern crate std;

use std::format;
use std::vec::Vec;

use super::container_tests::collecting;
use super::exception_tests::{output, prints};
use super::testing::{Room, run};
use crate::Status;
use crate::compile::codegen::{Compiled, compile_step, new_compiler};
use crate::compile::parser::{Input, Parsed, new_parser, parse_step};
use crate::heap::Heap;
use crate::names::Names;
use crate::string;

/// The image of a source.
pub(super) fn compile(source: &str) -> Vec<u8> {
    let mut arena = std::vec![0; 1 << 17];
    let mut heap = Heap::new(&mut arena).unwrap();
    let mut names = Names::new();
    let source = string::new_bytes(&mut heap, source.as_bytes()).unwrap();
    let file = string::new_str(&mut heap, b"t.py").unwrap().unwrap();
    let parser = new_parser(&mut heap, source, Input::File).unwrap();
    let root = loop {
        match parse_step(&mut heap, &mut names, parser, &mut u32::MAX.clone()).unwrap() {
            Parsed::More => {}
            Parsed::Done(root) => break root,
            Parsed::Failed { .. } => panic!("the source does not parse"),
        }
    };
    let compiler = new_compiler(&mut heap, root, file, Input::File).unwrap();
    loop {
        match compile_step(&mut heap, compiler, &mut u32::MAX.clone()).unwrap() {
            Compiled::More => {}
            Compiled::Done(image) => return heap.bytes(image).unwrap().to_vec(),
            Compiled::Failed { .. } => panic!("the source does not compile"),
        }
    }
}

/// Runs a source with all the fuel, with one unit at a time, and with a
/// collection between all steps.
pub(super) fn check(source: &str, expected: &str) {
    let image = compile(source);
    prints(32 * 1024, &image, expected);
    collecting(&image, expected);
}

/// A `__init__` of the program returns, and there is no memory for the value of
/// the base: the step runs again and does not take the instance for the result.
#[test]
fn value_of_the_base_after_init_without_memory() {
    let image = compile(
        "class E(enumerate):\n    def __init__(self, a):\n        pass\nfor i in range(200):\n    x = E([1])\nprint(list(x))\n",
    );
    for arena in (4 * 1024..12 * 1024).step_by(4) {
        let room = Room {
            arena,
            ..Room::default()
        };
        run(room, &image, |vm, status| match status {
            Status::Finished => assert_eq!(output(vm), b"[(0, 1)]\n", "arena {arena}"),
            _ => {
                let error = format!("{:?}", vm.error());
                // Only a true lack of memory may end it.
                assert!(error.contains("Memory"), "arena {arena}: {error}");
            }
        });
    }
}

#[test]
fn iterators_as_bases() {
    check(
        "class M(map):
    pass
class Z(zip):
    pass
class N(enumerate):
    pass
class R(reversed):
    pass
class F(filter):
    pass
def f(*a):
    return a
print(sorted(M(int, (2, 1))), sum(M(int, (2, 1))), ','.join(M(str, (1, 2))), next(M(int, (5,))))
a, b = M(int, (3, 4))
print(a, b, f(*M(int, (2, 1))), max(M(int, (2, 1))), any(M(int, (1,))), all(M(int, (1,))))
print(list(Z([1], [2])), list(N([1])), list(R([1, 2])), list(F(None, [0, 1])))
l = []
l.extend(M(int, (1,)))
print(l)
",
        "[1, 2] 3 1,2 5\n3 4 (2, 1) 2 True True\n[(1, 2)] [(0, 1)] [2, 1] [1]\n[1]\n",
    );
}

#[test]
fn hash_and_length_of_the_value() {
    check(
        "class I(int):
    pass
class S(str):
    pass
class F(float):
    pass
class Z(frozenset):
    pass
class L(list):
    pass
print(hash(I(7)) == hash(7), hash(S('a')) == hash('a'), hash(F(1.5)) == hash(1.5))
print(hash(Z([1])) == hash(frozenset([1])), len(S('\\u00e9' * 300)))
try:
    hash(L())
except TypeError:
    print('unhashable')
",
        "True True True\nTrue 300\nunhashable\n",
    );
}

#[test]
fn truth_and_signs_of_a_bool() {
    check(
        "class B(bool):
    pass
if B(False):
    print('taken')
print(not B(0), any([B(0)]), abs(B(1)), -B(1), +B(1), ~B(1))
",
        "True False 1 -1 1 -2\n",
    );
}

#[test]
fn indices_and_numbers_of_an_int() {
    check(
        "class I(int):
    pass
print('abcd'[I(1)], 'abcd'[I(1):I(3)], [1, 2, 3][I(1):], (1, 2, 3)[:I(2)], b'ab'[I(1)])
print(bytes([I(65)]), bytearray([I(66)]), round(1.25, I(1)), '1 2'.split(' ', I(1)), chr(I(65)), hex(I(10)), oct(I(8)))
print(divmod(I(7), 2), '%s is %d' % ('n', I(5)))
print('%d %x %c %i %o' % (I(65), I(255), I(65), I(2), I(8)))
",
        "b bc [2, 3] (1, 2) 98\nb'A' bytearray(b'B') 1.2 ['1', '2'] A 0xa 0o10\n(3, 1) n is 5\n65 ff A 2 10\n",
    );
}

#[test]
fn float_formats_of_subclasses() {
    check(
        "class I(int):
    pass
class F(float):
    pass
print('%.1f %g %.2e' % (I(2), F(1.5), I(3)), '%d %.1f' % (F(2.5), F(1)))
print('{:.1f} {:d} {} {:.2f}'.format(I(2), I(2), F(1.5), F(1.5)))
",
        "2.0 1.5 3.00e+00 2 1.0\n2.0 2 1.5 1.50\n",
    );
}

#[test]
fn super_before_the_value_is_made() {
    check(
        "class C(list):
    def __init__(self):
        print(hasattr(super(C, self), 'append'))
        super().__init__([1])
        print(hasattr(super(C, self), 'append'))
print(C())
",
        "False\nTrue\n[1]\n",
    );
}

#[test]
fn not_a_number_is_itself_in_no_list() {
    check(
        "class F(float):
    pass
n = F(float('nan'))
print([n] == [n], n == n, n != n)
",
        "False False True\n",
    );
}

#[test]
fn init_of_the_base_without_an_instance() {
    check(
        "class C(list):
    @classmethod
    def make(cls):
        super().__init__([1])
for f in (C.make, lambda: super(C, C).__init__()):
    try:
        f()
    except TypeError:
        print('TypeError')
",
        "TypeError\nTypeError\n",
    );
}

#[test]
fn class_methods_of_a_base() {
    check(
        "class I(int):
    pass
class D(dict):
    pass
class B(bytearray):
    pass
class Y(bytes):
    pass
print(I.from_bytes(b'\\x01', 'big'), I(3).from_bytes(b'\\x02', 'big'), int.from_bytes(Y(b'\\x03'), 'big'))
print(D.fromkeys([1], 3), D().fromkeys([2]), B.fromhex('0102'))
",
        "1 2 3\n{1: 3} {2: None} bytearray(b'\\x01\\x02')\n",
    );
}

#[test]
fn format_asks_the_class_of_its_argument() {
    check(
        "def make(base):
    class X(base):
        def __str__(self):
            return 'S'
        def __repr__(self):
            return 'R'
    return X
for base, value in ((int, 3), (str, 'a'), (list, [1]), (dict, {1: 2}), (tuple, (1,)), (float, 1.5)):
    x = make(base)(value)
    print('%s %r' % (x, x), '%s' % x, '%r' % x)
class T(tuple):
    pass
print('%s' % T((1,)))
",
        "S R S R\nS R S R\nS R S R\nS R S R\nS R S R\nS R S R\n(1,)\n",
    );
}

#[test]
fn exception_with_a_str_subclass() {
    check(
        "class S(str):
    pass
class O(OSError):
    pass
e = ValueError(S('bad'))
print(str(e), e)
print(str(O(S('x'))), str(KeyError(S('k'))))
",
        "bad bad\nx k\n",
    );
}

#[test]
fn run_text_of_a_str_subclass() {
    check(
        "class S(str):
    pass
print(eval(S('1+1')))
exec(S('print(2)'))
",
        "2\n2\n",
    );
}

#[test]
fn a_receiver_with_no_base_to_make() {
    check(
        "class L(list):
    def reset(self):
        super().__init__()
class M:
    pass
for value in (object(), M(), 1):
    try:
        L.reset(value)
    except TypeError:
        print('TypeError')
",
        "TypeError\nTypeError\nTypeError\n",
    );
}

#[test]
fn values_given_back_stay_instances() {
    check(
        "class L(list):
    pass
x = L()
print(next(iter(()), x) is x, getattr(1, 'zz', x) is x, min([], default=x) is x, max([], default=x) is x)
d = {}
print(d.get(1, x) is x, d.setdefault(2, x) is x, d[2] is x, d.pop(3, x) is x, sorted([x])[0] is x)
l = []
l.append(x)
class O:
    pass
o = O()
setattr(o, 'a', x)
print(l[0] is x, o.a is x)
",
        "True True True True\nTrue True True True True\nTrue True\n",
    );
}

#[test]
fn a_map_made_again_while_it_is_sorted() {
    check(
        "class M(map):
    pass
def f(v):
    if v == 1:
        super(M, m).__init__(f, [9, 9, 9])
    return v
m = M(f, [1, 2, 3])
print(sorted(m))
class S(str):
    pass
s = S('ab')
def g(c):
    super(S, s).__init__('\\u00e9\\u00e9\\u00e9')
    return c
print(max(s, key=g))
class L(list):
    pass
r = L([3, 1])
def h(v):
    super(L, r).__init__([0, 0, 0])
    return v
print(max(r, key=h), sorted(S('ba'), key=g))
",
        "[1, 2, 3]\nb\n3 ['a', 'b']\n",
    );
}

#[test]
fn the_default_of_next_is_given_back() {
    check(
        "class I(int):
    pass
class L(list):
    pass
END = L()
print(type(next(iter([]), I(3))) is I, next(iter(()), END) is END)
",
        "True True\n",
    );
}

#[test]
fn class_methods_of_a_base_through_super() {
    check(
        "class I(int):
    @classmethod
    def from_bytes(cls, b):
        return super().from_bytes(b, 'big')
class D(dict):
    @classmethod
    def one(cls, k):
        return super().fromkeys(k, 5)
    def two(self, k):
        return super().fromkeys(k, 6)
class B(bytearray):
    @classmethod
    def read(cls, t):
        return super().fromhex(t)
class Y(bytes):
    @classmethod
    def read(cls, t):
        return super().fromhex(t)
print(I.from_bytes(b'\\x01'), D.one([1]), D().two([2]), B.read('0102'), Y.read('03'))
",
        "1 {1: 5} {2: 6} bytearray(b'\\x01\\x02') b'\\x03'\n",
    );
}

#[test]
fn a_dict_subclass_is_read_one_way() {
    check(
        "class D(dict):
    pass
d = {}
d.update(D({(1, 2): 10, (3, 4): 20}))
print(d)
",
        "{1: 2, 3: 4}\n",
    );
}

#[test]
fn an_exception_has_no_base_to_make() {
    check(
        "class L(list):
    def reset(self):
        super().__init__(7)
class E(Exception):
    pass
e = E('old')
try:
    L.reset(e)
except TypeError:
    print('TypeError')
print(e, e.args)
",
        "TypeError\nold ('old',)\n",
    );
}

#[test]
fn a_class_method_after_the_base_comes_after_it() {
    check(
        "class Mix:
    @classmethod
    def fromkeys(cls, k, v):
        return 'mixin'
class D(dict, Mix):
    @classmethod
    def make(cls):
        return super().fromkeys([1], 5)
class M(Mix, dict):
    pass
print(D.make(), D.fromkeys([2]), M.fromkeys([3], 4))
",
        "{1: 5} {2: None} mixin\n",
    );
}
