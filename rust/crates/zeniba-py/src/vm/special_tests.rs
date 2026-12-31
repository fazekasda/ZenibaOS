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

#[test]
fn keys_that_ask_their_class_are_not_taken_yet() {
    check(
        "class H:
    def __hash__(self):
        return 1
try:
    {H(): 1}
except NotImplementedError:
    print('not yet')
",
        "not yet\n",
    );
}
