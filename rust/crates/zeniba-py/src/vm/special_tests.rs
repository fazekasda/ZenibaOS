//! The special methods of classes. The stock MicroPython prints the same.

extern crate std;

use std::format;

use super::exception_tests::output;
use super::testing::{Room, run, run_with};
use super::unwrap_tests::{check, compile};
use crate::Status;

#[test]
fn items_length_and_containment() {
    check(
        "class C:
    def __init__(self):
        self.v = [1, 2, 3]
    def __len__(self):
        return len(self.v)
    def __getitem__(self, i):
        return self.v[i]
    def __setitem__(self, i, x):
        self.v[i] = x
    def __delitem__(self, i):
        del self.v[i]
    def __contains__(self, x):
        return x in self.v
c = C()
c[0] = 9
c[1] += 5
del c[2]
print(len(c), c[0], c[1], c.v, 7 in c, 9 in c, 9 not in c)
",
        "2 9 7 [9, 7] True True False\n",
    );
}

#[test]
fn walking_instances() {
    check(
        "class It:
    def __iter__(self):
        self.i = 0
        return self
    def __next__(self):
        if self.i == 3:
            raise StopIteration
        self.i += 1
        return self.i
class Gen:
    def __iter__(self):
        yield 1
        yield 2
class G:
    def __getitem__(self, i):
        if i == 2:
            raise IndexError
        return i * 10
def f(*a):
    return a
for x in It():
    print(x, end=' ')
for x in G():
    print(x, end=' ')
for x in Gen():
    print(x, end=' ')
print()
print(list(It()), sum(Gen()), max(It(), key=lambda x: -x), sorted(G()))
a, b, c = It()
print(a, b, c, f(*It()), f(*Gen()), 3 in It(), 5 in It())
i = iter(It())
print(next(i), next(i), next(i), next(i, 'end'))
j = It()
j.i = 2
print(next(j), next(j, 'end'))
print(list(zip(It(), Gen())), list(enumerate(G())), ','.join(map(str, It())))
l = []
l.extend(It())
l += Gen()
print(l)
",
        "1 2 3 0 10 1 2 \n[1, 2, 3] 3 1 [0, 10]\n1 2 3 (1, 2, 3) (1, 2) True False\n1 2 3 end\n3 end\n[(1, 1), (2, 2)] [(0, 0), (1, 10)] 1,2,3\n[1, 2, 3, 1, 2]\n",
    );
}

#[test]
fn errors_of_a_walk_pass_through() {
    check(
        "class R:
    def __iter__(self):
        return self
    def __next__(self):
        raise KeyError('k')
class S:
    def __iter__(self):
        return self
    def __next__(self):
        raise StopIteration(7)
def f():
    v = yield from S()
    print(v)
for walk in (list, sum):
    try:
        walk(R())
    except KeyError as e:
        print(e)
list(f())
",
        "k\nk\n7\n",
    );
}

#[test]
fn comparisons() {
    check(
        "class N:
    def __init__(self, v):
        self.v = v
    def __eq__(self, o):
        return self.v == (o.v if isinstance(o, N) else o)
    def __lt__(self, o):
        return self.v < o.v
    def __gt__(self, o):
        return self.v > o.v
    def __repr__(self):
        return 'N%d' % self.v
print(N(1) == N(1), N(1) != N(1), N(1) == 1, 1 == N(1), N(1) < N(2), N(1) > N(2))
print([N(1), N(2)] == [N(1), N(2)], sorted([N(3), N(1), N(2)]), max([N(3), N(5)]))
print(N(2) in [N(1), N(2)], [N(1), N(2), N(1)].count(1), [N(1), N(2)].index(2))
try:
    1 < N(1)
except TypeError:
    print('TypeError')
class E:
    def __eq__(self, o):
        return True
x = E()
print(x == None, x != 1, None == x, x in [1])
",
        "True False True True True False\nTrue [N1, N2, N3] N5\nTrue 2 1\nTypeError\nTrue False True True\n",
    );
}

#[test]
fn truth_hash_and_calls() {
    check(
        "class F:
    def __bool__(self):
        return False
class Z:
    def __len__(self):
        return 0
class H:
    def __hash__(self):
        return 42
class Call:
    def __call__(self, *a, **k):
        return a, k
if not F():
    print('not F', bool(F()), bool(Z()), not Z())
print(F() or 3, type(F() and 3).__name__, Z() or F() or 'z', 1 if F() else 2)
print(hash(H()), Call()(1, 2, x=3))
class E:
    def __eq__(self, o):
        return False
try:
    hash(E())
except TypeError:
    print('unhashable')
",
        "not F False False True\n3 F z 2\n42 ((1, 2), {'x': 3})\nunhashable\n",
    );
}

#[test]
fn methods_of_a_class_with_a_built_in_base() {
    check(
        "class L(list):
    def __iter__(self):
        return iter([9])
    def __len__(self):
        return 7
    def __contains__(self, x):
        return True
    def __eq__(self, o):
        return 'eq'
print(len(L()), list(L([1, 2])), 5 in L(), L() == 1, L() != 1)
a, = L([1, 2])
print(a, tuple(L()), sum(L()), max(L()))
class M(list):
    def __len__(self):
        return 0
if M([1]):
    print('its own truth')
",
        "7 [9] True eq True\n9 (9,) 9 9\nits own truth\n",
    );
}

#[test]
fn and_or_keep_the_depth_of_the_stack() {
    check(
        "class Z:
    def __len__(self):
        return 0
class B:
    def __init__(self, t):
        self.t = t
    def __bool__(self):
        return self.t
    def __repr__(self):
        return 'B%d' % self.t
def g():
    return Z() or 1
print(g())
def f(a, b):
    x = a and b
    y = a or b
    return x, y, a, b
print(f(B(True), 2))
print(f(B(False), 2))
def h(a):
    return [a or B(True), (a and 1, a or 2)]
print(h(B(False)), h(B(True)))
print(B(False) or B(False) or 5, B(True) and B(True) and 6)
",
        "1
(2, B1, B1, 2)
(B0, 2, B0, 2)
[B1, (B0, 2)] [B1, (1, B1)]
5 6
",
    );
}

#[test]
fn methods_taken_away_during_a_walk() {
    check(
        "class A:
    def __init__(self):
        self.i = 0
    def __iter__(self):
        return self
    def __next__(self):
        self.i += 1
        if self.i > 3:
            raise StopIteration
        return self.i
def t(f):
    try:
        print(f())
    except TypeError:
        print('TypeError')
def a():
    out = []
    for x in A():
        out.append(x)
        if hasattr(A, '__next__'):
            saved = A.__next__
            del A.__next__
    A.__next__ = saved
    return out
t(a)
class G:
    def __getitem__(self, i):
        if i >= 3:
            raise IndexError
        return i
def b():
    out = []
    saved = G.__getitem__
    for x in G():
        out.append(x)
        if x == 0:
            del G.__getitem__
    G.__getitem__ = saved
    return out
t(b)
def make():
    class C:
        def __iter__(self):
            print('iter')
            return iter([1, 2])
    return C
print(list(zip()))
for name in ('zip', 'map', 'filter', 'enumerate'):
    C = make()
    if name == 'zip':
        z = zip(C(), C())
    elif name == 'map':
        z = map(str, C())
    elif name == 'filter':
        z = filter(None, C())
    else:
        z = enumerate(C())
    print(name, 'made')
    del C.__iter__
    t(lambda: list(z))
",
        "TypeError
[0, 1, 2]
[]
iter
iter
zip made
[(1, 1), (2, 2)]
iter
map made
['1', '2']
iter
filter made
[1, 2]
iter
enumerate made
[(0, 1), (1, 2)]
",
    );
}

#[test]
fn a_built_in_base_walks_before_getitem() {
    check(
        "def over(base):
    class C(base):
        def __getitem__(self, k):
            return 'x'
    return C
for base, arg in ((list, [2, 1]), (str, 'ba'), (tuple, (2, 1)), (dict, {2: 0, 1: 0})):
    C = over(base)
    c = C(arg)
    print([x for x in c], sorted(c), max(c), list(c))
    print(list(arg)[0] in c)
    for x in c:
        print(x)
    a, b = c
    print(a, b)
    def f(*a):
        return a
    print(f(*c))
class S(list):
    def __getitem__(self, k):
        return 5
print(sum(S([1, 2])))
",
        "[2, 1] [1, 2] 2 [2, 1]
True
2
1
2 1
(2, 1)
['b', 'a'] ['a', 'b'] b ['b', 'a']
True
b
a
b a
('b', 'a')
[2, 1] [1, 2] 2 [2, 1]
True
2
1
2 1
(2, 1)
[2, 1] [1, 2] 2 [2, 1]
True
2
1
2 1
(2, 1)
3
",
    );
}

#[test]
fn a_built_in_base_comes_before_later_classes() {
    check(
        "class Eq:
    def __eq__(self, o):
        return 'mixin'
    def __len__(self):
        return 1
    def __bool__(self):
        return False
    def __contains__(self, x):
        return True
    def __getitem__(self, i):
        return 'mixin'
    def __setitem__(self, i, v):
        print('mixin set')
    def __delitem__(self, i):
        print('mixin del')
    def __iter__(self):
        return iter(['mixin'])
    def __lt__(self, o):
        return 'mixin lt'
    def __hash__(self):
        return 7
class A(list, Eq):
    pass
a = A([1, 2])
print(a == [1, 2], len(a), bool(a), 9 in a, a[0], [x for x in a], a < [3])
a[0] = 5
del a[1]
print(a)
try:
    print(hash(a) == 7)
except TypeError:
    print('unhashable')
class S(str, Eq):
    pass
s = S('ab')
print(s == 'ab', len(s), bool(s), 'z' in s, s[0], [x for x in s], hash(s) == hash('ab'))
class M(Eq, list):
    pass
m = M([1, 2])
print(m == [1, 2], len(m), bool(m), 9 in m, m[0], [x for x in m], m < [3])
",
        "True 2 True False 1 [1, 2] True
[5]
unhashable
True 2 True False a ['a', 'b'] True
mixin 1 False True mixin ['mixin'] mixin lt
",
    );
}

#[test]
fn equality_is_judged_by_its_truth() {
    check(
        "class E:
    def __init__(self, r):
        self.r = r
    def __eq__(self, o):
        return self.r
class T:
    def __bool__(self):
        return True
print([E(1)] == [E(1)], (E(''),) == (1,), [E(T())] == [2], {1: E(5)} == {1: 3})
print(E(1) in [2], E(0) in (2,), [E('a')].count(3), [E(T()), 2].index(9))
l = [E(2), 1]
l.remove(7)
print(len(l))
print([E(0)] != [E(0)])
",
        "True False True True
True False 1 0
1
True
",
    );
}

#[test]
fn iter_gives_what_the_method_gave() {
    check(
        "class I:
    def __init__(self):
        self.n = 0
        self.name = 'i'
    def __iter__(self):
        return self
    def __next__(self):
        self.n += 1
        if self.n > 2:
            raise StopIteration
        return self.n
i = I()
it = iter(i)
print(it is i, iter(it) is i, it.name, next(it), list(it))
class H:
    def __iter__(self):
        return I()
print(iter(H()).name, list(H()))
class G:
    def __getitem__(self, k):
        if k > 1:
            raise IndexError
        return k
g = iter(G())
print(next(g), list(g), iter(g) is g)
",
        "True True i 1 [2]
i [1, 2]
0 [1] True
",
    );
}

#[test]
fn hash_and_length_of_other_types() {
    check(
        "class H:
    def __hash__(self):
        return True
class L:
    def __len__(self):
        return 'x'
print(hash(H()))
try:
    bool(L())
except TypeError:
    print('TypeError')
class W:
    def __bool__(self):
        return False
class E:
    def __eq__(self, o):
        return W()
class C:
    def __contains__(self, x):
        return E() == 1
print([E()] == [1], 1 in C(), E() != 1, [1, E()].count(1))
",
        "1
TypeError
False False True 1
",
    );
}

/// Runs a program in arenas from small to large. A step that finds no room for
/// a call runs again, so only a lack of memory may end the program early.
fn tight(source: &str, expected: &str) {
    tight_in((4 * 1024..40 * 1024).step_by(60), source, expected);
}

fn tight_in(arenas: impl Iterator<Item = usize>, source: &str, expected: &str) {
    let image = compile(source);
    for arena in arenas {
        let room = Room {
            arena,
            ..Room::default()
        };
        run(room, &image, |vm, status| match status {
            Status::Finished => assert_eq!(output(vm), expected.as_bytes(), "arena {arena}"),
            _ => {
                let error = format!("{:?}", vm.error());
                assert!(error.contains("Memory"), "arena {arena}: {error}");
            }
        });
    }
}

#[test]
fn truth_of_a_method_without_room_for_the_call() {
    // Small arenas, so that many collections fall into the calls. The method
    // says no, as a step that finds no method takes the instance for true.
    tight_in(
        (1024..4 * 1024).step_by(8),
        "class T:
    def __len__(*a):
        return 0
class E:
    def __eq__(self, o):
        return T()
    def __contains__(self, o):
        return T()
l = [E()]
n = 0
for i in range(30):
    n += (3 in l) + ([E()] == [1]) + (not E() != 1) + (1 in E())
print(n)
",
        "0\n",
    );
}

#[test]
fn comparison_methods_without_room_for_the_call() {
    tight(
        "class A:
    def __eq__(*a):
        return 'eq'
    def __lt__(*a):
        return 'lt'
    def __contains__(*a):
        return True
class B:
    def __eq__(*a):
        return 'other'
x = A()
y = B()
for i in range(200):
    r = x == y, x != y, x < y, y == x, 1 in x
print(r)
",
        "('eq', False, 'lt', 'other', True)\n",
    );
}

#[test]
fn iterators_started_without_room_for_the_call() {
    tight(
        "class C:
    def __iter__(*a):
        return iter([1, 2])
for i in range(100):
    r = list(zip(C(), C(), C())), list(map(str, C()))
print(r)
",
        "([(1, 1, 1), (2, 2, 2)], ['1', '2'])\n",
    );
}

#[test]
fn a_value_is_printed_again_without_room() {
    tight(
        "a = 'abcdefghij' * 20
for i in range(20):
    __repl_print__([a])
print(len(_[0]))
",
        &(format!("['{}']\n", "abcdefghij".repeat(20)).repeat(20) + "200\n"),
    );
}

#[test]
fn keys_and_shown_values_without_room() {
    tight(
        "class S:
    def __str__(*a):
        return 10 ** 30
    def __repr__(*a):
        return 'repr'
d = {}
for i in range(100):
    d[(1, (2, 3))] = i
    r = d[(1, (2, 3))], [S()], (1, (2, 3)) in d
print(r)
",
        "(99, [repr], True)\n",
    );
}

#[test]
fn in_asks_the_eq_of_the_item() {
    check(
        "class E(int):
    def __eq__(self, other):
        return True
class L(list):
    def __iter__(self):
        return iter((2,))
class D(dict):
    def __iter__(self):
        return iter((2,))
class R(str):
    def __eq__(self, other):
        return True
a = L([1])
d = D({1: 0})
print(E(1) in [2], E(1) in (2,), [5, E(1)].count(1), R('a') in ['b'])
print(1 in a, 2 in a, 1 in d, 2 in d)
",
        "True True 1 True\nTrue False True False\n",
    );
}

#[test]
fn remove_takes_the_position_that_matched() {
    check(
        "class M:
    def __eq__(s, o):
        if len(l) == 4:
            l.insert(0, 'x')
            return True
        return False
l = [1, 2, 3, 4]
l.remove(M())
print(l)
q = [1, 2]
class Z:
    def __eq__(s, o):
        q.clear()
        return True
try:
    q.remove(Z())
except IndexError:
    print(q)
",
        "[1, 2, 3, 4]\n[]\n",
    );
}

#[test]
fn zip_and_map_take_one_source_at_a_time() {
    check(
        "class First:
    def __iter__(s):
        print('first')
        return iter((1, 2))
class Second:
    def __iter__(s):
        print('second')
        return iter((3, 4))
for make in (lambda: zip(First(), 3), lambda: map(print, First(), 3), lambda: zip(First(), 3, Second()), lambda: zip(First(), Second(), [5, 6])):
    try:
        print(list(make()))
    except TypeError:
        print('TypeError')
",
        "first\nTypeError\nfirst\nTypeError\nfirst\nTypeError\nfirst\nsecond\n[(1, 3, 5), (2, 4, 6)]\n",
    );
}

#[test]
fn only_true_orders_and_len_is_an_integer() {
    check(
        "class A:
    def __init__(s, n):
        s.n = n
    def __lt__(s, o):
        return 1
print([x.n for x in sorted([A(2), A(1), A(3)])])
class N:
    def __len__(s):
        return True
try:
    bool(N())
except TypeError:
    print('TypeError')
",
        "[2, 1, 3]\nTypeError\n",
    );
}

#[test]
fn zip_and_map_with_many_kinds_of_source() {
    check(
        "class G:
    def __getitem__(s, i):
        return (7, 8)[i]
class I:
    def __iter__(s):
        return iter((1, 2))
def g():
    yield 5
    yield 6
print(list(zip([1, 2], G(), g(), I(), 'ab', range(2))))
print(list(map(max, (1, 9), G(), I())))
try:
    zip([1], G(), 3)
except TypeError:
    print('TypeError')
class M(map):
    pass
print(list(M(max, [1, 2], [2, 1])))
",
        "[(1, 7, 5, 1, 'a', 0), (2, 8, 6, 2, 'b', 1)]\n[7, 9]\nTypeError\n[2, 2]\n",
    );
}

#[test]
fn in_a_subclass_of_an_iterator_walks_its_iter() {
    check(
        "class M(map):
    def __iter__(s):
        return iter((2,))
class Z(zip):
    def __iter__(s):
        return iter((2,))
print(2 in M(int, (1,)), 1 in M(int, (1,)), 2 in Z(), 2 not in Z())
",
        "True False True False\n",
    );
}

#[test]
fn a_table_asks_a_key_with_its_own_hash_and_eq() {
    check(
        "class CI(str):
    def __eq__(self, o):
        return self.lower() == o.lower()
    def __hash__(self):
        return hash(self.lower())
class E(int):
    def __eq__(self, o):
        return False
    def __hash__(self):
        return int(self)
class P(int):
    pass
d = {5: 1}
for item, table in ((CI('ABC'), {'abc'}), (E(5), d), (E(5), d.keys()), (E(5), frozenset((5,)))):
    print(item in table, item not in table)
print(P(5) in d, P(5) in d.keys(), P(5) in {5}, E(5) in [5], E(5) in range(6))
",
        "True False\nFalse True\nFalse True\nFalse True\nTrue True True False False\n",
    );
}

#[test]
fn an_order_of_sequences_is_a_bool() {
    check(
        "class A:
    def __init__(s, n):
        s.n = n
    def __eq__(s, o):
        return False
    def __gt__(s, o):
        return 1
    def __lt__(s, o):
        return 1
print((A(1),) < (A(2),), [A(1)] > [A(2)])
",
        "False False\n",
    );
}

const KEY: &str = "class K:
    def __init__(self, v):
        self.v = v
    def __hash__(self):
        return self.v
    def __eq__(self, o):
        return self.v == (o.v if isinstance(o, K) else o)
";

#[test]
fn keys_that_ask_their_class() {
    check(
        &[
            KEY,
            "d = {K(1): 'a', 2: 'b'}
print(d[K(1)], d[1], K(2) in d, d.get(K(3)), 1 in d, 3 in d)
d[1] = 'c'
d[K(2)] = 'd'
print(len(d), sorted(d.values()))
print(d.pop(1), d.setdefault(K(2), 'x'), len(d))
del d[2]
print(d)
s = {K(1), K(1), 1, 5}
print(len(s), 1 in s, K(5) in s, 7 in s)
s.add(1)
s.discard(K(5))
print(len(s))
t = {1: 0}
t[K(1)] = 2
print(len(t), t[1])
u = {K(i): i for i in range(20)}
print(len(u), u[7], u[K(19)])
u.update({3: 33})
print(len(u), u[K(3)])
print({K(1): 2} == {1: 2}, {1: 2} == {K(1): 2}, {K(1)} == {1})
",
        ]
        .concat(),
        "a a True None True False
2 ['c', 'd']
c d 1
{}
2 True True False
1
1 2
20 7 19
20 33
True True True
",
    );
}

#[test]
fn keys_in_tuples_and_frozensets() {
    check(
        &[
            KEY,
            "d = {(K(1), 2): 'a', frozenset([K(3)]): 'b'}
print(d[(1, 2)], d[(K(1), K(2))], d[frozenset([3])])
print(hash((K(1), 2)) == hash((1, 2)), hash(frozenset([K(3)])) == hash(frozenset([3])))
print((K(1),) in {(1,)}, {(1,): 5}.get((K(1),)))
",
        ]
        .concat(),
        "a a b
True True
True 5
",
    );
}

#[test]
fn hashes_of_instances() {
    check(
        "class P:
    pass
class E:
    def __eq__(self, o):
        return True
class S(str):
    pass
class Q(str):
    def __eq__(self, o):
        return False
class T(tuple):
    pass
class L(list):
    pass
class Big:
    def __hash__(self):
        return 1 << 70
class Bad:
    def __hash__(self):
        return 'x'
def t(x):
    try:
        {x: 1}
        return 'ok'
    except TypeError:
        return 'no'
p = P()
print(t(p), p in {p}, P() in {p}, t(E()), t(Q('a')), t(L()), t(Big()), t(Bad()))
print(hash(Q('a')) == hash('a'), {'a': 1, 0: 0}[S('a')], {S('a'): 2, 0: 0}['a'], 'a' in {S('a')})
print(Q('a') in {Q('a')}, {T((1, 2)): 3}[(1, 2)], hash(S('b')) == hash('b'))
",
        "ok True False no ok no ok no
True 1 2 True
False 3 True
",
    );
}

#[test]
fn key_methods_that_change_the_dictionary() {
    check(
        "d = {}
class C:
    def __init__(self, v):
        self.v = v
    def __hash__(self):
        return 1
    def __eq__(self, o):
        d[len(d) + 100] = 0
        return self is o
for i in range(3):
    try:
        d[C(i)] = i
    except RuntimeError:
        print('changed')
try:
    d[C(9)]
except (KeyError, RuntimeError) as e:
    print(type(e).__name__)
class R:
    def __hash__(self):
        raise ValueError('h')
    def __eq__(self, o):
        raise ValueError('e')
for f in (lambda: {R(): 1}, lambda: R() in {1}, lambda: {R()}):
    try:
        f()
    except ValueError as e:
        print(e)
",
        "changed\nchanged\nRuntimeError\nh\nh\nh\n",
    );
}

#[test]
fn keys_hashed_without_room_for_the_call() {
    tight(
        "class K:
    def __hash__(*a):
        return 7
    def __eq__(*a):
        return True
k = K()
d = {}
for i in range(100):
    d[k] = i
    r = d[k], k in d, hash(k), hash((k, 1)) == hash((k, 1))
print(r)
",
        "(99, True, 7, True)\n",
    );
}

#[test]
fn instances_that_are_their_own_key() {
    check(
        "class C:
    pass
a, b = C(), C()
print(hash((a, b)) == hash((a, b)), {a: 1, b: 2} == {b: 2, a: 1}, {a: 1, b: 2} == {a: 1, b: 3})
",
        "True True False\n",
    );
}

/// Runs a program and calls its `drop` from outside after every number of
/// steps, so also between a check in one step and its use in a later one. An
/// exception may end it, but the VM stays whole.
fn poked(source: &str) {
    let image = compile(source);
    for steps in 0..4000 {
        let mut ended = false;
        let ask = |vm: &mut crate::Vm<'_>| {
            for _ in 0..steps {
                if vm.run(1) != Status::Spent {
                    ended = true;
                    return;
                }
            }
            // Before the first step there is no module and no globals.
            if vm.depth == 0 {
                return;
            }
            let globals = vm.globals;
            if let Some(drop) = vm.global(globals, "drop") {
                vm.interrupt(drop, &[]);
            }
        };
        run_with(Room::default(), &image, ask, |vm, status| {
            // A change from outside may end in `TypeError` and nothing else.
            let refused = vm.exception().is_some_and(|raised| {
                let class = crate::exception::base_class_of(&vm.heap, raised);
                class.is_ok_and(|class| class == crate::object::TYPE_ERROR)
            });
            assert!(
                status == Status::Finished || refused,
                "{source}\nstep {steps}: {status:?} {:?}",
                vm.error()
            );
        });
        if ended {
            return;
        }
    }
    panic!("{source}\ndid not end");
}

#[test]
fn a_hash_that_a_call_takes_away() {
    for of in [
        "{k: 1}",
        "k in {1}",
        "{k}",
        "hash((k, 1))",
        "{1: 2}.get(k)",
        "{1: 1} == {k: 1}",
        "{l: 1}",
        "hash((l, 1))",
    ] {
        poked(&format!(
            "class K:
    def __hash__(self):
        return 1
class L(list):
    def __hash__(self):
        return 1
def drop():
    del K.__hash__
    del L.__hash__
k, l = K(), L()
try:
    {of}
except TypeError:
    pass
"
        ));
    }
}

#[test]
fn methods_that_a_call_takes_away() {
    for of in [
        "1 in c",
        "if t: pass",
        "not t",
        "e == 1",
        "for x in i: pass",
    ] {
        poked(&format!(
            "class C:
    def __contains__(self, o):
        return True
class T:
    def __bool__(self):
        return True
class E:
    def __eq__(self, o):
        return T()
class I:
    def __iter__(self):
        return iter((1, 2))
def drop():
    del C.__contains__
    del T.__bool__
    del E.__eq__
    del I.__iter__
c, t, e, i = C(), T(), E(), I()
try:
    {of}
except TypeError:
    pass
"
        ));
    }
}

#[test]
fn a_large_set_display_and_small_hashes() {
    check(
        "class C:
    pass
c = C()
s = {c, c, c, c, c, c, c, c, c, 1}
print(len(s), hash(None) == hash(None), hash(...) == hash(...), {None: 1}[None])
class T(tuple):
    def __eq__(s, o):
        return True
print(len({T(), T()}))
class H:
    def __init__(s, h):
        s.h = h
    def __hash__(s):
        return s.h
for h in (None, 'a', 1.5):
    try:
        {H(h)}
    except TypeError as e:
        print(e)
",
        "2 True True 1
1
can't convert NoneType to int
can't convert str to int
can't convert float to int
",
    );
}

#[test]
fn operators_of_a_class() {
    check(
        "class V:
    def __init__(s, n):
        s.n = n
    def __add__(s, o):
        return 'add', o
    def __radd__(s, o):
        return 'radd', o
    def __iadd__(s, o):
        return 'iadd', o
    def __mul__(s, o):
        return 'mul', o
    def __divmod__(s, o):
        return 'divmod', o
    def __neg__(s):
        return 'neg'
    def __abs__(s):
        return 'abs'
a = V(1)
print(a + 1, 1 + a, True + a, a * 2, divmod(a, 3), -a, abs(a))
a += 1
print(a)
a = V(2)
a *= 3
print(a, sum([V(3)]))
",
        "('add', 1) ('radd', 1) ('radd', 1) ('mul', 2) ('divmod', 3) neg abs
('iadd', 1)
('mul', 3) ('radd', 0)
",
    );
}

#[test]
fn not_implemented_asks_the_next_method() {
    check(
        "class N:
    def __add__(s, o):
        return NotImplemented
    def __iadd__(s, o):
        return NotImplemented
    def __eq__(s, o):
        return NotImplemented
    def __ne__(s, o):
        return NotImplemented
class F:
    def __radd__(s, o):
        return 'radd'
    def __eq__(s, o):
        return 'F'
x = N()
x += F()
print(x, N() + F(), N() == F(), F() == N(), N() != F(), N() == N())
try:
    N() + 1
except TypeError:
    print('TypeError')
print(NotImplemented, repr(NotImplemented), [NotImplemented], ...)
",
        "radd radd F F False False
TypeError
NotImplemented NotImplemented [NotImplemented] Ellipsis
",
    );
}

#[test]
fn a_built_in_base_and_the_operators() {
    check(
        "class M(int):
    def __add__(s, o):
        return 'madd'
class I(int):
    pass
class L(list):
    pass
class R:
    def __radd__(s, o):
        return o
    def __rmul__(s, o):
        return 'rmul'
a = L([1])
a += [2]
print(M(1) + 2, M(3) - 1, I(2) + R(), L() + R(), [1] * R(), 'ab' * R(), a)
",
        "madd 2 2 [] rmul rmul [1, 2]\n",
    );
}

#[test]
fn int_and_float_of_an_instance() {
    check(
        "class U:
    def __int__(s):
        return 7
    def __float__(s):
        return 2.5
class V:
    def __int__(s):
        return 2.5
    def __float__(s):
        return 1
print(int(U()), float(U()))
for f in (int, float):
    try:
        f(V())
    except TypeError:
        print('TypeError')
",
        "7 2.5\nTypeError\nTypeError\n",
    );
}

#[test]
fn operators_without_room_for_the_call() {
    tight(
        "class N:
    def __add__(s, o):
        return NotImplemented
    def __neg__(s):
        return 1
    def __int__(s):
        return 2
    def __eq__(s, o):
        return NotImplemented
class F:
    def __radd__(s, o):
        return 3
    def __eq__(s, o):
        return True
n, f = N(), F()
for i in range(100):
    r = n + f, -n, int(n), n == f, abs(-5)
print(r)
",
        "(3, 1, 2, True, 5)\n",
    );
}

// The text of an instance is collected in a `bytearray`, which has no block
// until a byte comes.
#[test]
fn an_instance_whose_text_is_empty() {
    check(
        "class C:
    def __repr__(s):
        return ''
class D:
    def __str__(s):
        return ''
for v in C(), D(), Exception(C()):
    print(len(str(v)), len('%s' % v), len('{}'.format(v)))
print(repr(C()) == '', '%r|%r' % (C(), C()))
",
        "0 0 0\n0 0 0\n0 0 0\nTrue |\n",
    );
}

// The `int` part of a `__hash__` result counts, and a table that never had an
// entry asks for no hash.
#[test]
fn hashes_of_int_subclasses_and_of_look_ups_in_empty_tables() {
    check(
        "class Number(int):
    pass
class K:
    def __hash__(s):
        return Number(7)
    def __eq__(s, o):
        return o == 7 or s is o
k = K()
print(hash(k))
for t in ({k: 1}, {k}, frozenset([k])):
    print(7 in t)
print({7: 'v'}[k], {k: 'w'}[7])
class B:
    def __hash__(s):
        raise ValueError(\"asked\")
b = B()
d, e = {}, set()
print(d.get(b, 'miss'), b in d, b in e, d.pop(b, 'p'), b in frozenset())
try:
    d[b]
except KeyError:
    print(\"KeyError\")
d[1] = 1
del d[1]
for f in (lambda: d.get(b), lambda: b in d, lambda: {}.setdefault(b)):
    try:
        f()
    except ValueError as x:
        print(x)
d.clear()
print(d.get(b, 'cleared'))
class N:
    pass
s = {N(), N(), N(), 1, \"a\", (1, 2), frozenset([3]), N()}
print(len(s), (1, 2) in s)
",
        "7\nTrue\nTrue\nTrue\nv w\nmiss False False p False\nKeyError\nasked\nasked\nasked\ncleared\n8 True\n",
    );
}

// `any`, `all`, `filter` and the `reverse` of a sort ask the method.
#[test]
fn built_ins_ask_an_instance_whether_it_is_true() {
    check(
        "class B:
    def __init__(s, n):
        s.n = n
    def __bool__(s):
        return s.n > 1
class L:
    def __init__(s, n):
        s.n = n
    def __len__(s):
        return s.n
items = [B(0), B(2), L(0), L(3)]
print(any(items), all(items), any([B(0), L(0)]), all([B(2), L(1)]))
print([v.n for v in filter(None, items)])
print([v.n for v in filter(lambda v: v, items)])
a = [2, 1, 3]
a.sort(reverse=B(2))
print(a, sorted(a, reverse=L(0)))
",
        "True False False True\n[2, 3]\n[2, 3]\n[3, 2, 1] [1, 2, 3]\n",
    );
}

#[test]
fn reversed_of_an_instance() {
    check(
        "class R:
    def __reversed__(s):
        return iter('zy')
class S:
    def __len__(s):
        return 3
    def __getitem__(s, i):
        return i * 10
class U:
    pass
u = U()
u.__reversed__ = lambda: iter([7])
class L(list):
    def __getitem__(s, i):
        return -i
print(list(reversed(R())), list(reversed(S())), list(reversed(u)))
print(list(reversed(L([1, 2]))))
class B:
    def __len__(s):
        return 1 << 100
try:
    reversed(B())
except OverflowError:
    print('over')
",
        "['z', 'y'] [20, 10, 0] [7]\n[-1, 0]\nover\n",
    );
}

// The order in which the sides of an operator are asked, for each built-in
// base: methods that answer and that decline, with what was called. The output
// is that of MicroPython.
const ORDER: &str = r#"log = []
def method(name, how):
    def f(s, o):
        log.append(name)
        return name if how else NotImplemented
    return f
def make(base, names, how):
    d = {}
    for n in names:
        d['__' + n + '__'] = method(n, how)
    return type('C', (base,), d)(VALUES[base])
VALUES = {int: 3, float: 1.5, str: 'a', bytes: b'a', tuple: (1,), list: [1], dict: {1: 1}, set: {1}}
def run(op, a, b):
    del log[:]
    first = a
    try:
        if op == '+': r = a + b
        elif op == '*': r = a * b
        elif op == '|': r = a | b
        elif op == '==': r = a == b
        elif op == '!=': r = a != b
        elif op == '<': r = a < b
        elif op == '+=':
            a += b
            r = a
        elif op == '-=':
            a -= b
            r = a
        elif op == '*=':
            a *= b
            r = a
        else:
            a |= b
            r = a
        if type(r) is bool:
            r = 'ny'[r]
        elif type(r) in (dict, set):
            r = len(r)
        r = str(r)
        if r[:1] == '<' or len(r) > 12:
            r = 'obj'
        if first is a and r == 'obj':
            r = 'self'
    except TypeError:
        r = 'T'
    return r + ':' + ','.join(log) if log else r
ALL = ('add', 'radd', 'iadd', 'isub', 'mul', 'rmul', 'or', 'ror', 'eq', 'ne', 'lt', 'gt')
BACK = ('radd', 'rmul', 'ror', 'eq', 'gt')
OPS = ('+', '*', '|', '==', '!=', '<', '+=', '-=', '*=', '|=')
"#;

fn order_of(bases: &str, expected: &str) {
    let loops = r#"for base in BASES:
    for names, how in ((ALL, 1), (ALL, 0), (BACK, 1)):
        for side in 'LR':
            out = []
            for op in OPS:
                if side == 'R' and op in ('<', '-='):
                    continue
                a, b = make(base, names, how), VALUES[base]
                if type(b) in (list, dict, set):
                    b = base(b)
                if side == 'R':
                    a, b = b, a
                out.append(run(op, a, b))
            print(base.__name__[:2], 'all' if names is ALL else 'back', how, side, ' '.join(out))
"#;
    check(&format!("{ORDER}BASES = {bases}\n{loops}"), expected);
}

#[test]
fn who_is_asked_about_an_operator_of_int_and_float() {
    order_of(
        "(int, float)",
        r#"in all 1 L add:add mul:mul or:or eq:eq ne:ne lt:lt iadd:iadd isub:isub 9 3
in all 1 R radd:radd rmul:rmul ror:ror eq:eq ne:ne radd:radd rmul:rmul ror:ror
in all 0 L T:add T:mul T:or n:eq y:ne,eq T:lt T:iadd,add 0:isub 9 3
in all 0 R T:radd T:rmul T:ror n:eq y:ne,eq T:radd T:rmul T:ror
in back 1 L 6 9 3 eq:eq n n 6 0 9 3
in back 1 R radd:radd rmul:rmul ror:ror eq:eq n radd:radd rmul:rmul ror:ror
fl all 1 L add:add mul:mul or:or eq:eq ne:ne lt:lt iadd:iadd isub:isub 2.25 T
fl all 1 R radd:radd rmul:rmul ror:ror eq:eq ne:ne radd:radd rmul:rmul ror:ror
fl all 0 L T:add T:mul T:or n:eq y:ne,eq T:lt T:iadd,add 0.0:isub 2.25 T
fl all 0 R T:radd T:rmul T:ror n:eq y:ne,eq T:radd T:rmul T:ror
fl back 1 L 3.0 2.25 T eq:eq n n 3.0 0.0 2.25 T
fl back 1 R radd:radd rmul:rmul ror:ror eq:eq n radd:radd rmul:rmul ror:ror
"#,
    );
}

#[test]
fn who_is_asked_about_an_operator_of_str_and_bytes() {
    order_of(
        "(str, bytes)",
        r#"st all 1 L add:add mul:mul or:or eq:eq ne:ne lt:lt iadd:iadd isub:isub T T
st all 1 R radd:radd rmul:rmul ror:ror eq:eq ne:ne radd:radd rmul:rmul ror:ror
st all 0 L T:add T:mul T:or n:eq y:ne,eq T:lt T:iadd,add T:isub T T
st all 0 R T:radd T:rmul T:ror n:eq y:ne,eq T:radd T:rmul T:ror
st back 1 L aa T T eq:eq n n aa T T T
st back 1 R radd:radd rmul:rmul ror:ror eq:eq n radd:radd rmul:rmul ror:ror
by all 1 L add:add mul:mul or:or eq:eq ne:ne lt:lt iadd:iadd isub:isub T T
by all 1 R b'aa' rmul:rmul ror:ror eq:eq ne:ne b'aa' rmul:rmul ror:ror
by all 0 L T:add T:mul T:or n:eq y:ne,eq T:lt T:iadd,add T:isub T T
by all 0 R b'aa' T:rmul T:ror n:eq y:ne,eq b'aa' T:rmul T:ror
by back 1 L b'aa' T T eq:eq n n b'aa' T T T
by back 1 R b'aa' rmul:rmul ror:ror eq:eq n b'aa' rmul:rmul ror:ror
"#,
    );
}

#[test]
fn who_is_asked_about_an_operator_of_tuple_and_list() {
    order_of(
        "(tuple, list)",
        r#"tu all 1 L add:add mul:mul or:or eq:eq ne:ne lt:lt iadd:iadd isub:isub T T
tu all 1 R (1, 1) rmul:rmul ror:ror eq:eq ne:ne (1, 1) rmul:rmul ror:ror
tu all 0 L T:add T:mul T:or n:eq y:ne,eq T:lt T:iadd,add T:isub T T
tu all 0 R (1, 1) T:rmul T:ror n:eq y:ne,eq (1, 1) T:rmul T:ror
tu back 1 L (1, 1) T T eq:eq n n (1, 1) T T T
tu back 1 R (1, 1) rmul:rmul ror:ror eq:eq n (1, 1) rmul:rmul ror:ror
li all 1 L add:add mul:mul or:or eq:eq ne:ne lt:lt iadd:iadd isub:isub T T
li all 1 R radd:radd rmul:rmul ror:ror eq:eq ne:ne [1, 1] rmul:rmul ror:ror
li all 0 L T:add T:mul T:or n:eq y:ne,eq T:lt T:iadd,add T:isub T T
li all 0 R T:radd T:rmul T:ror n:eq y:ne,eq [1, 1] T:rmul T:ror
li back 1 L [1, 1] T T eq:eq n n [1, 1] T T T
li back 1 R radd:radd rmul:rmul ror:ror eq:eq n [1, 1] rmul:rmul ror:ror
"#,
    );
}

#[test]
fn who_is_asked_about_an_operator_of_dict_and_set() {
    order_of(
        "(dict, set)",
        r#"di all 1 L add:add mul:mul or:or eq:eq ne:ne lt:lt iadd:iadd isub:isub T 1
di all 1 R radd:radd rmul:rmul T eq:eq ne:ne radd:radd rmul:rmul T
di all 0 L T:add T:mul T:or n:eq y:ne,eq T:lt T:iadd,add T:isub T 1
di all 0 R T:radd T:rmul T n:eq y:ne,eq T:radd T:rmul T
di back 1 L T T 1 eq:eq n T T T T 1
di back 1 R radd:radd rmul:rmul T eq:eq n radd:radd rmul:rmul T
se all 1 L add:add mul:mul or:or eq:eq ne:ne lt:lt iadd:iadd isub:isub T 1
se all 1 R radd:radd rmul:rmul ror:ror eq:eq ne:ne radd:radd rmul:rmul ror:ror
se all 0 L T:add T:mul T:or n:eq y:ne,eq T:lt T:iadd,add 0:isub T 1
se all 0 R T:radd T:rmul T:ror n:eq y:ne,eq T:radd T:rmul T:ror
se back 1 L T T 1 eq:eq n n T 0 T 1
se back 1 R radd:radd rmul:rmul ror:ror eq:eq n radd:radd rmul:rmul ror:ror
"#,
    );
}

#[test]
fn operators_of_subclasses_of_built_in_types() {
    check(
        r#"class I(int):
    def __iadd__(s, o):
        return NotImplemented
class R:
    def __radd__(s, o):
        return 'radd', type(o).__name__
a = I(3)
a += 2
b = I(3)
b += R()
print(a, type(a).__name__, b)
class X(int):
    def __lt__(s, o):
        print('lt')
        return NotImplemented if isinstance(o, X) else True
try:
    X(1) < X(3)
except TypeError:
    print('refused')
class M(int):
    def __abs__(s):
        return 'abs'
    def __divmod__(s, o):
        return 'divmod', type(o).__name__
class J(int):
    pass
class V:
    def __divmod__(s, o):
        return type(o).__name__
print(abs(M(-3)), divmod(M(1), 2), divmod(V(), J(1)))
class T(tuple):
    def __radd__(s, o):
        return 'radd'
class C(int):
    def __rmul__(s, o):
        return 'rmul'
class B(bytes):
    def __radd__(s, o):
        return 'radd'
print((1, 2) + T((3, 4)), [0] * C(3), '-' * C(3), b'a' + B(b'b'))
class L(list):
    def __add__(s, o):
        return 'add'
    def __radd__(s, o):
        return 'radd'
    def __mul__(s, o):
        return 'mul'
v = w = L([1])
v += L([3])
v *= 2
print(v, v is w)
class F:
    def __float__(s):
        return 1
for f in (lambda: float(F()), lambda: divmod(F(), 1), lambda: divmod(1, F()), lambda: divmod('a', 1)):
    try:
        f()
    except TypeError as e:
        print(e)
"#,
        r#"5 int ('radd', 'int')
lt
refused
abs ('divmod', 'int') J
(1, 2, 3, 4) [0, 0, 0] --- b'ab'
[1, 3, 1, 3] False
can't convert F to float
unsupported types for __divmod__: 'F', 'int'
unsupported types for __divmod__: 'int', 'F'
unsupported types for __divmod__: 'str', 'int'
"#,
    );
}

// A built-in base without binary operators in MicroPython does not stand for
// its instance, and a declined `__divmod__` names both sides.
#[test]
fn operators_of_subclasses_of_built_in_iterators() {
    check(
        r#"class R:
    def __radd__(s, o):
        return 'radd', type(o).__name__
    def __eq__(s, o):
        print('eq', type(o).__name__)
        return NotImplemented
ARGS = {'map': (str, []), 'filter': (None, []), 'zip': ([],), 'enumerate': ([],), 'reversed': ([1],)}
def t(f):
    try:
        print(f())
    except TypeError as e:
        print(e)
for base in (map, filter, zip, enumerate, reversed):
    class A(base):
        def __add__(s, o):
            return 42
        def __radd__(s, o):
            return 'r', type(o).__name__
    class B(base):
        pass
    class E(base):
        def __eq__(s, o):
            print('E', type(o).__name__)
            return NotImplemented
        def __lt__(s, o):
            return NotImplemented
    args = ARGS[base.__name__]
    def iadd(a, x):
        a += x
        return a
    t(lambda: iadd(A(*args), 1))
    t(lambda: 1 + A(*args))
    t(lambda: [1] + A(*args))
    t(lambda: 'x' % A(*args) == '')
    t(lambda: B(*args) + R())
    t(lambda: R() + B(*args))
    t(lambda: iadd(B(*args), R()))
    t(lambda: B(*args) == R())
    t(lambda: R() == B(*args))
    t(lambda: E(*args) == E(*args))
    t(lambda: E(*args) != 1)
    b = B(*args)
    t(lambda: (b == b, b != b, b == B(*args), [b] == [b]))
    t(lambda: B(*args) + 1)
    t(lambda: 1 + B(*args))
    t(lambda: B(*args) < B(*args))
    t(lambda: E(*args) < 1)
    t(lambda: divmod(B(*args), 1))
    t(lambda: divmod(1, B(*args)))
    t(lambda: [] + B(*args))
    t(lambda: 1 in B(*args))
class X:
    def __divmod__(s, o):
        return NotImplemented
class Y(int):
    def __divmod__(s, o):
        return NotImplemented
t(lambda: divmod(X(), 1))
t(lambda: divmod(1, X()))
t(lambda: divmod(Y(3), 2))
t(lambda: divmod(X(), X()))
"#,
        r#"42
('r', 'int')
('r', 'list')
format string didn't convert all arguments
('radd', 'B')
unsupported types for __add__: 'R', 'B'
('radd', 'B')
eq B
False
eq B
False
E E
E E
False
E int
True
(True, False, False, True)
unsupported types for __add__: 'B', 'int'
unsupported types for __add__: 'int', 'B'
unsupported types for __lt__: 'B', 'B'
unsupported types for __lt__: 'E', 'int'
unsupported types for __divmod__: 'B', 'int'
unsupported types for __divmod__: 'int', 'B'
unsupported types for __add__: 'list', 'B'
False
42
('r', 'int')
('r', 'list')
format string didn't convert all arguments
('radd', 'B')
unsupported types for __add__: 'R', 'B'
('radd', 'B')
eq B
False
eq B
False
E E
E E
False
E int
True
(True, False, False, True)
unsupported types for __add__: 'B', 'int'
unsupported types for __add__: 'int', 'B'
unsupported types for __lt__: 'B', 'B'
unsupported types for __lt__: 'E', 'int'
unsupported types for __divmod__: 'B', 'int'
unsupported types for __divmod__: 'int', 'B'
unsupported types for __add__: 'list', 'B'
False
42
('r', 'int')
('r', 'list')
format string didn't convert all arguments
('radd', 'B')
unsupported types for __add__: 'R', 'B'
('radd', 'B')
eq B
False
eq B
False
E E
E E
False
E int
True
(True, False, False, True)
unsupported types for __add__: 'B', 'int'
unsupported types for __add__: 'int', 'B'
unsupported types for __lt__: 'B', 'B'
unsupported types for __lt__: 'E', 'int'
unsupported types for __divmod__: 'B', 'int'
unsupported types for __divmod__: 'int', 'B'
unsupported types for __add__: 'list', 'B'
False
42
('r', 'int')
('r', 'list')
format string didn't convert all arguments
('radd', 'B')
unsupported types for __add__: 'R', 'B'
('radd', 'B')
eq B
False
eq B
False
E E
E E
False
E int
True
(True, False, False, True)
unsupported types for __add__: 'B', 'int'
unsupported types for __add__: 'int', 'B'
unsupported types for __lt__: 'B', 'B'
unsupported types for __lt__: 'E', 'int'
unsupported types for __divmod__: 'B', 'int'
unsupported types for __divmod__: 'int', 'B'
unsupported types for __add__: 'list', 'B'
False
42
('r', 'int')
('r', 'list')
format string didn't convert all arguments
('radd', 'B')
unsupported types for __add__: 'R', 'B'
('radd', 'B')
eq B
False
eq B
False
E E
E E
False
E int
True
(True, False, False, True)
unsupported types for __add__: 'B', 'int'
unsupported types for __add__: 'int', 'B'
unsupported types for __lt__: 'B', 'B'
unsupported types for __lt__: 'E', 'int'
unsupported types for __divmod__: 'B', 'int'
unsupported types for __divmod__: 'int', 'B'
unsupported types for __add__: 'list', 'B'
True
unsupported types for __divmod__: 'X', 'int'
unsupported types for __divmod__: 'int', 'X'
unsupported types for __divmod__: 'Y', 'int'
unsupported types for __divmod__: 'X', 'X'
"#,
    );
}

// `True` and `False` in a comparison, and the name of the operator that a
// `float` subclass refuses.
#[test]
fn comparisons_with_booleans_and_refused_floats() {
    check(
        r#"class M(int):
    def __eq__(s, o):
        print('eq', repr(o))
        return NotImplemented if o == 'n' else True
class P:
    def __eq__(s, o):
        print('eq', repr(o))
        return False
    def __ne__(s, o):
        print('ne', repr(o))
        return NotImplemented
class N(int):
    def __ne__(s, o):
        print('ne', repr(o))
        return False
for x in (M(1), P(), N(1), N(0)):
    for b in (True, False):
        print(b == x, b != x, x == b, x != b)
class F(float):
    pass
for f in (lambda: 2 | F(1.5), lambda: 2 & F(1.5)):
    try:
        f()
    except TypeError as e:
        print(e)
x = 2
try:
    x |= F(1.5)
except TypeError as e:
    print(e)
x = 2
try:
    x |= 1.5
except TypeError as e:
    print(e)
x = True
try:
    x ^= F(1.5)
except TypeError as e:
    print(e)
"#,
        r#"eq 1
eq 1
eq True
True False True False
eq 0
eq 0
eq False
True False True True
eq 1
eq 1
eq True
ne True
eq True
False True False True
eq 0
eq 0
eq False
ne False
eq False
False True False True
ne True
True False True False
ne False
False True False False
ne True
False True False False
ne False
True False True False
unsupported types for __or__: 'int', 'float'
unsupported types for __and__: 'int', 'float'
unsupported types for __or__: 'int', 'float'
unsupported types for : 'int', 'float'
unsupported types for __xor__: 'int', 'float'
"#,
    );
}

// `yield from` passes `send`, `throw` and `close` on to an iterator of a class,
// and `__next__` and `__getitem__` may be on the instance or come from
// `__getattr__`.
#[test]
fn delegation_to_iterators_of_classes() {
    check(
        r#"class It:
    def __init__(s):
        s.n = 0
    def __iter__(s):
        return s
    def __next__(s):
        s.n += 1
        if s.n > 3:
            raise StopIteration(s.n)
        return s.n
    def send(s, v):
        print('send', v)
        return 10
    def throw(s, e):
        print('throw', type(e).__name__)
        return 20
    def close(s):
        print('close')
def g():
    r = yield from It()
    print('r', r)
x = g()
print(next(x), x.send('a'), x.send(None))
print(x.throw(ValueError()))
x.close()
x = g()
next(x)
try:
    x.throw(GeneratorExit())
except GeneratorExit:
    print('exit')
print(list(g()))
class Bare:
    def __iter__(s):
        return iter([5])
def h():
    yield from Bare()
x = h()
next(x)
try:
    x.throw(KeyError(1))
except KeyError as e:
    print('raised', e)
class A:
    pass
a = A()
A.__iter__ = lambda s: s
def end():
    raise StopIteration
a.__next__ = end
print(list(a))
class B:
    def __getattr__(s, n):
        print('ga', n)
        if n == '__getitem__':
            return lambda i: [1, 2][i]
        raise AttributeError(n)
print([v for v in (7, 8)], B().__getitem__(1))
c = A()
c.__getitem__ = lambda i: [3, 4][i]
A.__getitem__ = lambda s, i: -i
print(c[1])
class N:
    def __init__(s):
        s.n = 0
    def __iter__(s):
        return s
    def __getattr__(s, n):
        if n != '__next__':
            raise AttributeError(n)
        def step():
            s.n += 1
            if s.n > 2:
                raise StopIteration
            return s.n
        return step
print(list(N()), tuple(N()), sum(N()))
"#,
        r#"send a
1 10 2
throw ValueError
20
close
close
exit
r 4
[1, 2, 3]
raised 1
[]
ga __getitem__
[7, 8] 2
-1
[1, 2] (1, 2) 3
"#,
    );
}

// What the built-ins ask an instance with a built-in base for.
#[test]
fn built_ins_and_methods_of_a_built_in_base() {
    check(
        r#"def t(n, f):
    try:
        print(n, f())
    except (TypeError, ValueError) as e:
        print(n, type(e).__name__)
def it(s):
    return iter([7, 8])
def rv(s):
    return iter('mn')
def ln(s):
    return 1
def gi(s, i):
    return [30, 40][i]
VALUES = {list: [1, 2], tuple: (1, 2), str: 'ab', dict: {0: 'a', 1: 'b'}, bytes: b'ab'}
METHODS = {'__iter__': it, '__reversed__': rv, '__len__': ln, '__getitem__': gi}
for base in (list, tuple, str, dict, bytes):
    for name in sorted(METHODS):
        if base is bytes and name != '__iter__':
            continue
        C = type('C', (base,), {name: METHODS[name]})
        x = lambda: C(VALUES[base])
        b = base.__name__ + ' ' + name
        t(b + ' list', lambda: list(x()))
        t(b + ' reversed', lambda: list(reversed(x())))
        t(b + ' bytes', lambda: bytes(x()))
        if base is not dict:
            t(b + ' dict', lambda: dict(x()))
u = type('L', (list,), {})([1, 2])
u.__reversed__ = lambda: iter('u')
print(list(reversed(u)))
F = type('F', (str,), {'__float__': lambda s: 2.5, '__int__': lambda s: 9})
t('str int', lambda: int(F('1')))
t('str float', lambda: float(F('1.5')))
t('int float', lambda: float(type('I', (int,), {})(3)))
t('float int', lambda: int(type('G', (float,), {})(3.5)))
"#,
        r#"list __getitem__ list [1, 2]
list __getitem__ reversed [40, 30]
list __getitem__ bytes b'\x01\x02'
list __getitem__ dict TypeError
list __iter__ list [7, 8]
list __iter__ reversed [2, 1]
list __iter__ bytes b'\x07\x08'
list __iter__ dict TypeError
list __len__ list [1, 2]
list __len__ reversed [1]
list __len__ bytes b'\x01\x02'
list __len__ dict TypeError
list __reversed__ list [1, 2]
list __reversed__ reversed ['m', 'n']
list __reversed__ bytes b'\x01\x02'
list __reversed__ dict TypeError
tuple __getitem__ list [1, 2]
tuple __getitem__ reversed [40, 30]
tuple __getitem__ bytes b'\x01\x02'
tuple __getitem__ dict TypeError
tuple __iter__ list [7, 8]
tuple __iter__ reversed [2, 1]
tuple __iter__ bytes b'\x07\x08'
tuple __iter__ dict TypeError
tuple __len__ list [1, 2]
tuple __len__ reversed [1]
tuple __len__ bytes b'\x01\x02'
tuple __len__ dict TypeError
tuple __reversed__ list [1, 2]
tuple __reversed__ reversed ['m', 'n']
tuple __reversed__ bytes b'\x01\x02'
tuple __reversed__ dict TypeError
str __getitem__ list ['a', 'b']
str __getitem__ reversed [40, 30]
str __getitem__ bytes TypeError
str __getitem__ dict ValueError
str __iter__ list [7, 8]
str __iter__ reversed ['b', 'a']
str __iter__ bytes TypeError
str __iter__ dict TypeError
str __len__ list ['a', 'b']
str __len__ reversed ['a']
str __len__ bytes TypeError
str __len__ dict ValueError
str __reversed__ list ['a', 'b']
str __reversed__ reversed ['m', 'n']
str __reversed__ bytes TypeError
str __reversed__ dict ValueError
dict __getitem__ list [0, 1]
dict __getitem__ reversed [40, 30]
dict __getitem__ bytes b'\x00\x01'
dict __iter__ list [7, 8]
dict __iter__ reversed ['b', 'a']
dict __iter__ bytes b'\x07\x08'
dict __len__ list [0, 1]
dict __len__ reversed ['a']
dict __len__ bytes b'\x00\x01'
dict __reversed__ list [0, 1]
dict __reversed__ reversed ['m', 'n']
dict __reversed__ bytes b'\x00\x01'
bytes __iter__ list [7, 8]
bytes __iter__ reversed [98, 97]
bytes __iter__ bytes b'ab'
bytes __iter__ dict TypeError
['u']
str int 9
str float 1.5
int float TypeError
float int TypeError
"#,
    );
}

// An iterator asks `__getattr__` for `__getitem__` before the program has it,
// so a walk inside that call finds no block that changes under it.
#[test]
fn iterators_that_getattr_gives() {
    check(
        r#"depth = 0
class H:
    def __getattr__(s, n):
        global depth
        if n != '__getitem__':
            raise AttributeError(n)
        if depth == 0:
            depth = 1
            try:
                print('inner', next(it))
            except NameError:
                print('not yet')
        return lambda i: [10, 20, 30][i]
it = iter(H())
print('outer', next(it))
class B:
    def __getattr__(s, n):
        raise AttributeError(n)
for f in (lambda: iter(B()), lambda: zip(B()), lambda: map(str, B()), lambda: enumerate(B()), lambda: filter(None, B()), lambda: list(B())):
    try:
        f()
        print('made')
    except AttributeError as e:
        print('AttributeError', e)
    except TypeError as e:
        print('TypeError', e)
class K:
    def __getattr__(s, n):
        print('ga', n)
        return lambda i: [1, 2][i]
x = iter(K())
print('made')
print(next(x), list(x))
print(list(zip(K(), K())), list(map(str, K())), [v for v in K()], max(K()))
"#,
        r#"not yet
outer 10
AttributeError __getitem__
AttributeError __getitem__
AttributeError __getitem__
AttributeError __getitem__
AttributeError __getitem__
AttributeError __getitem__
ga __getitem__
made
1 [2]
ga __getitem__
ga __getitem__
ga __getitem__
ga __getitem__
ga __getitem__
[(1, 1), (2, 2)] ['1', '2'] [1, 2] 2
"#,
    );
}

// A `StopIteration` from `throw` or `close` ends a delegation with its value.
#[test]
fn stop_iteration_from_throw_and_close() {
    check(
        r#"class It:
    def __iter__(s):
        return s
    def __next__(s):
        return 1
    def close(s):
        raise StopIteration(5)
    def throw(s, e):
        raise StopIteration(8)
def g():
    r = yield from It()
    print('r', r)
    yield 2
def run(f):
    x = g()
    next(x)
    try:
        print(f(x))
    except StopIteration:
        print('stop')
    except RuntimeError as e:
        print(e)
run(lambda x: x.close())
run(lambda x: x.throw(KeyError(1)))
run(lambda x: x.throw(GeneratorExit()))
"#,
        r#"r 5
generator ignored GeneratorExit
r 8
2
r 5
2
"#,
    );
}

#[test]
fn an_iterator_that_getattr_gives_walked_from_outside() {
    poked(
        "class H:
    def __getattr__(s, n):
        return lambda i: [10, 20, 30][i]
def drop():
    try:
        next(it, 0)
    except NameError:
        pass
it = iter(H())
print(list(it))
for x in H():
    print(x)
",
    );
}

// A call from outside takes the method away after `check_iterable` took the
// instance, which ends in `TypeError` and no fault of the VM.
#[test]
fn a_method_of_a_walk_taken_away_from_outside() {
    for (method, body) in [
        ("__iter__", "def __iter__(s):\n        return iter([1, 2])"),
        (
            "__getitem__",
            "def __getitem__(s, i):\n        return [1, 2][i]",
        ),
        (
            "__getattr__",
            "def __getattr__(s, n):\n        return lambda i: [1, 2][i]",
        ),
    ] {
        poked(&std::format!(
            "class S:
    {body}
def drop():
    try:
        del S.{method}
    except AttributeError:
        pass
x = S()
try:
    print(list(x), tuple(x), sum(x), any(x), sorted(x))
    l = []
    l.extend(x)
    for v in x:
        print(v)
except TypeError:
    print('TypeError')
"
        ));
    }
}

#[test]
fn a_stop_iteration_of_the_getattr_that_says_how_to_walk() {
    check(
        r#"class S:
    def __getattr__(s, n):
        raise StopIteration(3)
def loop():
    for x in S():
        print(x)
def gen():
    yield from S()
for f in (lambda: [x for x in S()], loop, lambda: list(S()), lambda: next(gen()), lambda: list(zip(S()))):
    try:
        f()
        print('made')
    except StopIteration:
        print('StopIteration')
    except RuntimeError:
        print('RuntimeError')
for base in (int, float):
    C = type('C', (base,), {'__getitem__': lambda s, i: [1, 2][i]})
    c = C(5)
    print(list(c), tuple(c), next(iter(c)), list(zip(c)), list(map(str, c)), list(enumerate(c)), list(filter(None, c)), sorted(set(c)), c + 1)
"#,
        "StopIteration
StopIteration
StopIteration
RuntimeError
StopIteration
[1, 2] (1, 2) 1 [(1,), (2,)] ['1', '2'] [(0, 1), (1, 2)] [1, 2] [1, 2] 6
[1, 2] (1, 2) 1 [(1,), (2,)] ['1', '2'] [(0, 1), (1, 2)] [1, 2] [1, 2] 6.0
",
    );
}

#[test]
fn reversed_moves_its_index_before_the_item() {
    check(
        r#"a = [10, 20]
it = reversed(a)
a.pop()
for n in range(3):
    try:
        print(next(it, 'end'))
    except IndexError:
        print('IndexError')
class G:
    def __len__(s):
        return 3
    def __getitem__(s, i):
        global asked
        asked += 1
        if asked == 1:
            print('inner', next(g))
        return i
asked = 0
g = reversed(G())
print(next(g), next(g), next(g, 'end'))
"#,
        "IndexError
10
end
inner 1
2 0 end
",
    );
}

#[test]
fn sorted_reads_its_input_before_it_asks_reverse() {
    check(
        r#"class F:
    def __bool__(s):
        print('bool')
        return True
def source():
    print('read')
    yield 1
    yield 2
print(sorted(source(), reverse=F()))
try:
    sorted(1, reverse=F())
except TypeError:
    print('TypeError')
l = [1, 2]
l.sort(reverse=F())
print(l)
"#,
        "read
bool
[2, 1]
TypeError
bool
[2, 1]
",
    );
}

#[test]
fn a_stop_iteration_while_next_is_looked_up_is_no_end() {
    check(
        r#"class L:
    def __getattr__(s, n):
        if n == '__next__':
            raise StopIteration(7)
        raise AttributeError(n)
class I:
    def __iter__(s):
        return L()
def loop():
    for x in I():
        pass
    return 'end'
def gen():
    yield from I()
for f in (lambda: next(L(), 99), lambda: any(I()), lambda: list(I()), lambda: sum(I()), lambda: tuple(zip(I())), lambda: list(map(str, I())), loop, lambda: list(gen())):
    try:
        print(f())
    except StopIteration:
        print('StopIteration')
"#,
        "StopIteration
StopIteration
StopIteration
StopIteration
StopIteration
StopIteration
end
[]
",
    );
}

#[test]
fn a_base_without_truth_leaves_it_to_len() {
    check(
        r#"for base, value in ((zip, [1]), (enumerate, [1]), (reversed, [1]), (bytes, b'x'), (bytes, b'')):
    for length in (None, 0, 1):
        names = {} if length is None else {'__len__': lambda s: length}
        x = type('C', (base,), names)(value)
        print(bool(x), not x, 1 if x else 0, any([x]), len(list(filter(None, [x]))), sorted([1, 2], reverse=x)[0])
"#,
        &"True False 1 True 1 2
False True 0 False 0 1
True False 1 True 1 2
"
        .repeat(5),
    );
}

#[test]
fn next_and_the_walks_take_what_the_instance_gives() {
    check(
        r#"for base, value in ((list, [1]), (str, 'a'), (int, 5), (zip, [1])):
    x = type('C', (base,), {})(value)
    x.__next__ = lambda: 9
    print(next(x), next(x, 0))
class N:
    pass
x = N()
x.__getattr__ = lambda n: lambda: 9
print(next(x))
y = N()
y.__getattr__ = lambda n: lambda i: [4, 5][i]
print(list(y), next(iter(y)))
P = type('P', (int,), {})
for f in (list, iter, lambda p: [v for v in p]):
    try:
        f(P(5))
    except TypeError as e:
        print(e)
"#,
        "9 9
9 9
9 9
9 9
9
[4, 5] 4
'P' object isn't iterable
'P' object isn't iterable
'P' object isn't iterable
",
    );
}

/// `next`, `__next__()`, `for` and `yield from` of an instance of each kind of
/// base, with each way a program can reach for `__next__`. The output is that of
/// MicroPython.
#[test]
fn the_next_of_an_instance_of_each_base() {
    check(
        r#"def miss(s, n):
    raise AttributeError(n)
def inst_miss(n):
    raise AttributeError(n)
def show(f):
    try:
        print(f(), end=';')
    except (TypeError, AttributeError, StopIteration) as e:
        print(type(e).__name__, end=';')
def yf(x):
    yield from x
def loop(x):
    r = []
    for v in x:
        r.append(v)
        if len(r) > 2:
            break
    return r
def two(x):
    return (next(x), next(x))
def yfl(x):
    r = []
    for v in yf(x):
        r.append(v)
        if len(r) > 2:
            break
    return r
for base, args in ((zip, ([1, 2],)), (map, (str, [1, 2])), (filter, (None, [1, 2])), (enumerate, ([1, 2],)), (reversed, ([1, 2],)), (list, ([1, 2],)), (dict, ({1: 2, 3: 4},)), (int, (5,)), (object, ())):
    for hook in ('none', 'gac', 'gai', 'nc', 'ni'):
        ns = {}
        if hook == 'gac':
            ns['__getattr__'] = miss
        if hook == 'nc':
            ns['__next__'] = lambda s: 7
        C = type('C', () if base is object else (base,), ns)
        def make():
            x = C(*args)
            if hook == 'gai':
                x.__getattr__ = inst_miss
            if hook == 'ni':
                x.__next__ = lambda: 8
            return x
        print(base.__name__, hook, end=': ')
        show(lambda: two(make()))
        show(lambda: next(make(), 'd'))
        show(lambda: make().__next__())
        show(lambda: loop(make()))
        show(lambda: yfl(make()))
        print()
for base, v in ((list, [1]), (int, 5), (str, 'a'), (dict, {}), (zip, [1])):
    P = type('P', (base,), {'__getitem__': lambda s, i: 1})
    for f in (lambda: next(P(v)), lambda: next(P(v), 0), lambda: next(type('Q', (base,), {})(v))):
        try:
            print(f())
        except TypeError as e:
            print(e)
"#,
        "zip none: ((1,), (2,));(1,);(1,);[(1,), (2,)];[(1,), (2,)];
zip gac: ((1,), (2,));(1,);(1,);[(1,), (2,)];[(1,), (2,)];
zip gai: ((1,), (2,));(1,);(1,);[(1,), (2,)];[(1,), (2,)];
zip nc: (7, 7);7;7;[(1,), (2,)];[(1,), (2,)];
zip ni: (8, 8);8;8;[(1,), (2,)];[(1,), (2,)];
map none: ('1', '2');1;1;['1', '2'];['1', '2'];
map gac: ('1', '2');1;1;['1', '2'];['1', '2'];
map gai: ('1', '2');1;1;['1', '2'];['1', '2'];
map nc: (7, 7);7;7;['1', '2'];['1', '2'];
map ni: (8, 8);8;8;['1', '2'];['1', '2'];
filter none: (1, 2);1;1;[1, 2];[1, 2];
filter gac: (1, 2);1;1;[1, 2];[1, 2];
filter gai: (1, 2);1;1;[1, 2];[1, 2];
filter nc: (7, 7);7;7;[1, 2];[1, 2];
filter ni: (8, 8);8;8;[1, 2];[1, 2];
enumerate none: ((0, 1), (1, 2));(0, 1);(0, 1);[(0, 1), (1, 2)];[(0, 1), (1, 2)];
enumerate gac: ((0, 1), (1, 2));(0, 1);(0, 1);[(0, 1), (1, 2)];[(0, 1), (1, 2)];
enumerate gai: ((0, 1), (1, 2));(0, 1);(0, 1);[(0, 1), (1, 2)];[(0, 1), (1, 2)];
enumerate nc: (7, 7);7;7;[(0, 1), (1, 2)];[(0, 1), (1, 2)];
enumerate ni: (8, 8);8;8;[(0, 1), (1, 2)];[(0, 1), (1, 2)];
reversed none: (2, 1);2;2;[2, 1];[2, 1];
reversed gac: (2, 1);2;2;[2, 1];[2, 1];
reversed gai: (2, 1);2;2;[2, 1];[2, 1];
reversed nc: (7, 7);7;7;[2, 1];[2, 1];
reversed ni: (8, 8);8;8;[2, 1];[2, 1];
list none: TypeError;TypeError;AttributeError;[1, 2];[1, 2];
list gac: AttributeError;AttributeError;AttributeError;[1, 2];[1, 2];
list gai: AttributeError;AttributeError;AttributeError;[1, 2];[1, 2];
list nc: (7, 7);7;7;[1, 2];[1, 2];
list ni: (8, 8);8;8;[1, 2];[1, 2];
dict none: TypeError;TypeError;AttributeError;[1, 3];[1, 3];
dict gac: AttributeError;AttributeError;AttributeError;[1, 3];[1, 3];
dict gai: AttributeError;AttributeError;AttributeError;[1, 3];[1, 3];
dict nc: (7, 7);7;7;[1, 3];[1, 3];
dict ni: (8, 8);8;8;[1, 3];[1, 3];
int none: TypeError;TypeError;AttributeError;TypeError;TypeError;
int gac: AttributeError;AttributeError;AttributeError;AttributeError;AttributeError;
int gai: AttributeError;AttributeError;AttributeError;AttributeError;AttributeError;
int nc: (7, 7);7;7;TypeError;TypeError;
int ni: (8, 8);8;8;TypeError;TypeError;
object none: TypeError;TypeError;AttributeError;TypeError;TypeError;
object gac: AttributeError;AttributeError;AttributeError;AttributeError;AttributeError;
object gai: AttributeError;AttributeError;AttributeError;AttributeError;AttributeError;
object nc: (7, 7);7;7;TypeError;TypeError;
object ni: (8, 8);8;8;TypeError;TypeError;
'P' object isn't an iterator
'P' object isn't an iterator
'Q' object isn't an iterator
'P' object isn't an iterator
'P' object isn't an iterator
'Q' object isn't an iterator
'P' object isn't an iterator
'P' object isn't an iterator
'Q' object isn't an iterator
'P' object isn't an iterator
'P' object isn't an iterator
'Q' object isn't an iterator
(1,)
(1,)
(1,)
",
    );
}

#[test]
fn a_mapping_as_keywords_without_room() {
    tight(
        "class M:
    def keys(s):
        return iter(['a' + str(i) for i in range(12)])
    def __getitem__(s, k):
        return k * 3
def f(**k):
    return len(k), k['a11']
for i in range(20):
    assert f(**M()) == (12, 'a11a11a11')
print('ok')
",
        "ok\n",
    );
}

#[test]
fn a_mapping_that_changes_from_outside() {
    poked(
        "class M:
    def __init__(s):
        s.k = ['a', 'b', 'c', 'd']
    def keys(s):
        return s.k
    def __getitem__(s, n):
        return len(s.k)
m = M()
def drop():
    try:
        del m.k[:]
    except NameError:
        pass
def f(**k):
    return k
f(**m)
",
    );
}

/// The object that the class made is still on the frame when there is no room
/// for the `TypeError`.
#[test]
fn a_throw_whose_class_gives_no_exception_without_room() {
    let image = compile(
        "class NO(Exception):
    def __new__(c):
        return 5
def g():
    while True:
        try:
            yield 1
        except BaseException:
            pass
x = g()
next(x)
def fill():
    l = None
    try:
        while True:
            l = [l]
    except MemoryError:
        x.throw(ValueError, NO, None)
fill()
",
    );
    // Small arenas may be too small for the program, nothing else may happen.
    for arena in (2 * 1024..6 * 1024).step_by(4) {
        let room = Room {
            arena,
            ..Room::default()
        };
        run(room, &image, |vm, status| {
            assert!(
                matches!(status, Status::Finished | Status::Failed),
                "arena {arena}: {status:?} {:?}",
                vm.error()
            );
        });
    }
}
