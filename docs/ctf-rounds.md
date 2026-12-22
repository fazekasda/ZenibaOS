# CTF phone rounds

The rounds `lease`, `cache` and `route` of the Model Citizens CTF live in [`apps/ctf/rounds.py`](../apps/ctf/rounds.py). This page describes their facts and every random draw, so that a page in another language can make the same rounds. Nothing here has run on a badge.

All data is invented. Addresses come from private ranges and from the ranges reserved for documentation (RFC 5737 and RFC 7042), and names end in `.example`.

## Common rules

A round is a function of its ID and its seed, an integer from 0 to 2^32 - 1. All arithmetic is on unsigned 32-bit integers. `^` is exclusive or and `floor` rounds down.

```text
fnv(s)        h = 0x811C9DC5; for each byte c of s: h = ((h ^ c) * 0x01000193) mod 2^32
mix(z)        z = ((z ^ (z >> 16)) * 0x21F0AAAD) mod 2^32
              z = ((z ^ (z >> 15)) * 0x735A2D97) mod 2^32
              return z ^ (z >> 15)
start         state = fnv(id + "." + seed as 8 lowercase hex digits)
next()        state = (state + 0x9E3779B9) mod 2^32; return mix(state)
below(n)      floor(next() * n / 2^32), for 1 <= n <= 65536
other(n, t)   v = below(n - 1); return v + 1 if v >= t, else v
shuffle(a)    for i from len(a) - 1 down to 1: swap a[i] and a[below(i + 1)]; return a
```

`other(n, t)` is a number from 0 to n - 1 that is not `t`. It makes one draw. In JavaScript the product in `below` stays under 2^53, so a normal division and `Math.floor` are exact. The multiplications in `fnv` and `mix` need `Math.imul`.

Each round below starts a new stream and draws in the order of its numbered steps. Within a step, draws go from left to right. Lists count from 0. A step that says "repeat" continues the same stream.

`code(id, seed, answer)` does not use the stream:

```text
h = mix(fnv("code." + id + "." + seed as 8 hex digits + "." + answer joined with "-"))
character k, for k from 0 to 5, is "UDAB"[(h >> (2 * k)) & 3]
```

For example, `code("cache", 7, [1, 1, 0])` hashes the text `code.cache.00000007.1-1-0` and is `UABUDD`.

The examples below are the rounds of seed 7. Their answers are `[3, 5, 7, 0]` for `lease`, `[1, 1, 0]` for `cache` and `[2, 3, 2]` for `route`.

The name lists, in this order:

| List | Entries |
| --- | --- |
| `PHONES` | Fern, Juno, Moss, Pico, Rune, Sage, Vega, Wren |
| `PARCELS` | book, clock, kite, lamp, map, radio, scarf, teapot |
| `DESKS` | Attic, Bridge, Cellar, Garden, Harbor, Library, Market, Tower |

## Lease

Two phones join a network at the same moment. One carries the missing parcel. Eight cards show their DHCP messages out of order, each with only a part of the message. The answer is the numbers of the four cards of the parcel's phone in the order discover, offer, request, acknowledgement.

```json
{
  "phone": {"name": "Rune", "mac": "00:00:5e:00:53:0d"},
  "other": {"name": "Pico", "mac": "00:00:5e:00:53:87"},
  "cards": [
    {"type": "ACK", "xid": "0f559aba", "ip": "192.168.132.100"},
    {"type": "DISCOVER", "xid": "affbb4e8", "mac": "00:00:5e:00:53:87"}
  ]
}
```

The example shows two of the eight cards. `phone` carries the parcel. `type` is `DISCOVER`, `OFFER`, `REQUEST` or `ACK`. `xid` is the transaction ID in 8 lowercase hex digits. Only a discover card has `mac`. The others have `ip`, the address that is offered, requested or leased. The number of a card is its place in `cards`, from 0 to 7.

Draws:

1. `names = shuffle(PHONES)`. `phone` is `names[0]` and `other` is `names[1]`.
2. `m0 = below(256)`, `m1 = other(256, m0)`. The MAC addresses are `00:00:5e:00:53:` and this number in 2 lowercase hex digits.
3. `h0 = below(65536)`, `l0 = below(65536)`, `h1 = below(65536)`, `l1 = other(65536, l0)`. The transaction IDs are `h0` and `l0`, and `h1` and `l1`, each number in 4 lowercase hex digits.
4. `net = below(256)`, `a0 = below(190)`, `a1 = other(190, a0)`. The addresses are `192.168.net.(10 + a0)` and `192.168.net.(10 + a1)`.
5. `order` starts as the list 0 to 7. Repeat `shuffle(order)` on the same list, without sorting it again, until the numbers 0, 1, 2 and 3 do not stand in rising order from left to right.

In `order`, 0 to 3 are the discover, offer, request and acknowledgement of `phone`, and 4 to 7 those of `other`. Card i shows message `order[i]`.

To solve it, find the discover card with the MAC address of `phone`, then the card of each type with the same transaction ID. The addresses alone connect the last three cards but not the discover card, so the transaction ID is needed.

## Cache

A phone looks up the address of a desk and stores the answer. The record then changes twice. The answer says which address the phone uses for each of three deliveries, as numbers of `options`.

```json
{
  "name": "desk.example",
  "options": ["192.0.2.107", "198.51.100.108", "203.0.113.75"],
  "cached": {"at": 900, "address": "198.51.100.108"},
  "ttl": 25,
  "changes": [
    {"at": 955, "address": "203.0.113.75"},
    {"at": 960, "address": "192.0.2.107"}
  ],
  "parcels": [
    {"name": "lamp", "at": 951},
    {"name": "kite", "at": 967},
    {"name": "teapot", "at": 988}
  ]
}
```

Every `at` is a time of day in minutes after midnight, so 900 is 15:00. `ttl` is in minutes and holds for every answer. `changes` and `parcels` are in the order of time.

The rules, which a page has to show with the facts:

- At `cached.at` the phone asks, gets `cached.address` and stores it. The record has this address until the first change.
- A change holds from its minute on.
- The phone uses a stored answer while its age is less than `ttl`. At the minute when the age is exactly `ttl`, and later, the answer has expired.
- The phone only asks for a delivery. If the stored answer has expired by then, it asks at that minute, uses what the record says and stores it for another full `ttl`.

No generated delivery falls on the minute of a change or an expiry, and an answer that is stored again never expires at the minute of a delivery. The rules still define those minutes for a page with a timeline.

Draws:

1. `n0 = 1 + below(254)`, `n1 = 1 + below(254)`, `n2 = 1 + below(254)`. `options` is `192.0.2.n0`, `198.51.100.n1`, `203.0.113.n2`.
2. `role = shuffle([0, 1, 2])`. The first lookup gets `options[role[0]]`. The record changes to `options[role[1]]` and then to `options[role[2]]`.
3. `names = shuffle(PARCELS)`. The parcels are `names[0]`, `names[1]` and `names[2]`.
4. `start = 480 + 5 * below(85)`. This is `cached.at`.
5. `ttl = 20 + 5 * below(4)`.
6. `first = start + 5 + 5 * below(14)`, `second = first + 5 + 5 * below(18)`. These are the times of the changes.
7. `slot` starts at -1. For i = 0, 1, 2: `slot = slot + 1 + below(13)`, and parcel i has `at = start + 5 * slot + i + 1`.
8. Work out the answer. Keep the round if both of these hold, and otherwise repeat from step 5:
   - The three numbers are not all the same.
   - At least one delivery with `at - start >= ttl` uses another address than the record has at that minute.

To solve it, go through the deliveries in order and keep the stored address and the minute it was stored.

The second condition of step 8 makes the round need both halves of the rule. A player who uses the first answer until it expires, and then reads the record for every delivery, is wrong in every round. So is a player who always reads the record.

The three deliveries never use three different addresses. For that, each delivery would have to use the stored first answer or ask at its own minute, so none after the first expiry could use an address other than the record's, and the second condition discards such a round.

About 7% of the draws are kept, so a round takes 14 on average. Each repetition uses 6 draws and depends only on the state of the generator. A walk through all 2^32 states found at most 270 rejected draws in a row, so the loop ends for every seed.

## Route

A router has three overlapping routes and a default route. The answer says which desk gets each of three parcels, as numbers of `routes`.

```json
{
  "routes": [
    {"prefix": "10.86.132.96/27", "desk": "Market", "metric": 30},
    {"prefix": "0.0.0.0/0", "desk": "Attic", "metric": 4},
    {"prefix": "10.86.128.0/17", "desk": "Tower", "metric": 20},
    {"prefix": "10.86.0.0/15", "desk": "Library", "metric": 10}
  ],
  "parcels": [
    {"name": "lamp", "address": "10.86.196.118"},
    {"name": "map", "address": "10.87.132.118"},
    {"name": "kite", "address": "10.86.134.110"}
  ]
}
```

A route matches an address if the first bits of both are the same, as many as the number after the slash says. The matching route with the largest number wins. The metric plays no part, because no two routes have the same prefix length. The default route always has the lowest metric and is never the answer for all three parcels.

Draws:

1. `desks = shuffle(DESKS)`. Route i goes to `desks[i]`.
2. `names = shuffle(PARCELS)`. The parcels are `names[0]`, `names[1]` and `names[2]`.
3. `len1 = 12 + below(4)`, `len2 = 17 + below(6)`, `len3 = 24 + below(5)`. With `len0 = 0` these are the prefix lengths of levels 0 to 3. Level 0 is the default route.
4. `high = below(65536)`, `low = below(256)`. `base` is the address `10.x.y.z` with `high = 256 * x + y` and `z = low`.
5. `metric0 = 1 + below(9)`. Then `shuffle([10, 20, 30])` gives the metrics of levels 1, 2 and 3.
6. `levels = shuffle([0, 1, 2, 3])`. Route i has level `levels[i]`. Its prefix is `base` with all bits after the first `len` set to 0, and for level 0 it is `0.0.0.0/0`.
7. For each of the three parcels in turn:
   1. `level = below(4)`.
   2. `host = 1 + below(2^(32 - len3) - 2)`. The address is the network of level 3 plus `host`.
   3. If `level` is less than 3, change one bit of the address. `from = max(8, len of level)` and `p = from + below(len of level + 1 - from)`, where "len of level + 1" is the length of the next level. Invert bit p, counted from 0 at the left, which is the bit with the value 2^(31 - p).
8. Keep the parcels if at least one level is 2 or 3, the three levels are not all the same and the three addresses differ. Otherwise repeat step 7 for all three parcels.

The parcel then belongs to the route with its level. In JavaScript, use `>>> 0` after each bit operation on an address, and treat a shift by 32 for the default route as a case of its own.

A prefix ruler for a page can show the 32 bits of the address above those of each network and mark the first `len` bits. The badge shows the last address of each range instead.

## Python interface

| Call | Notes |
| --- | --- |
| `make(id, seed)` | `ValueError` for an unknown ID or a seed that is not an integer in range |
| `solve(id, facts)` | A list. Expects facts of the shapes above. |
| `check(id, seed, code)`, `check_answer(id, seed, answer)` | `False` for anything malformed. An answer is a list or a tuple of integers. `True` and `1.0` do not count as 1, and a code has to be in upper case. |
| `hint(id)`, `lesson(id)` | `KeyError` for an unknown ID |
| `cards(id, seed)` | Three pages for each round. The first asks the question. For `route` it also has the parcels. |
| `picks(id, seed)` | Label n starts with the number n, as the cards do |

Numbers start at 0 on the badge, in the facts and in the answer. A page that lets a player tap cards does not need to show them.

`lease` has 1,680 possible answers and there are 4,096 codes, so in about a third of its rounds some wrong answer has the same code as the right one. For `cache` this happens in under 1% of the rounds and for `route` in under 2%. A page has to compare the answer itself and may not decide by the code.

## Test vectors

[`tests/ctf/vectors.json`](../tests/ctf/vectors.json) is a list of objects with `id`, `seed`, `facts`, `answer` and `code`. `seed` is a JSON integer. There are 52 seeds for each round: 0 to 24, 24 values from all over the range, 2^31 - 1, 2^31 and 2^32 - 1. The order of the keys in `facts` has no meaning.

After an intended change of the rounds, write the vectors again and change this page with them:

```sh
nix develop -c python3 tests/ctf/test_rounds.py --write
```

## Tests

`nix flake check` runs the check `ctf-rounds-tests`. It needs no badge and builds on its own:

```sh
nix build -L .#checks.x86_64-linux.ctf-rounds-tests
```

It runs [`test_rounds.py`](../tests/ctf/test_rounds.py) on CPython with 2,000 seeds a round and on the pinned MicroPython with 150. The test has its own description of the three rules, tries every possible answer against it and requires exactly one, the one that `solve` returns. It also reads the facts back from the badge's cards and requires them to be complete. [`test_rounds_mutants.py`](../tests/ctf/test_rounds_mutants.py) then plants defects such as "the lowest metric wins", one at a time, and requires the right test to fail.
