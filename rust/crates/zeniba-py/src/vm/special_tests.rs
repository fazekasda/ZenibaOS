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
    let image = compile(source);
    for arena in (4 * 1024..40 * 1024).step_by(60) {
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
    tight(
        "class T:
    def __len__(*a):
        return 1
class E:
    def __eq__(self, o):
        return T()
    def __contains__(self, o):
        return T()
l = [E()]
n = 0
for i in range(200):
    n += (3 in l) + ([E()] == [1]) + (not E() != 1) + (1 in E())
print(n)
",
        "800\n",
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
            assert!(
                matches!(status, Status::Finished | Status::Failed),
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
