//! The special methods of classes. The stock MicroPython prints the same.

use super::unwrap_tests::check;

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
