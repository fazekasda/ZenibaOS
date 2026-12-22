# SPDX-License-Identifier: Apache-2.0
#
# Tests for apps/ctf/rounds.py. They use no unittest, so the same file runs on
# CPython and on MicroPython's unix port, from any directory:
#
#   python3 tests/ctf/test_rounds.py [SEEDS [DIRECTORY OF rounds.py]]
#   micropython tests/ctf/test_rounds.py
#
# "python3 tests/ctf/test_rounds.py --write" rewrites vectors.json. Do that
# only for an intended change of the rounds, together with docs/ctf-rounds.md.
#
# The rules are written a second time here, in a slower and different way:
# every possible answer is tried against a description of what is right.
import gc
import json
import sys

HERE = __file__.rsplit("/", 1)[0] if "/" in __file__ else "."
VECTORS = HERE + "/vectors.json"
MICROPYTHON = sys.implementation.name == "micropython"
ARGS = [arg for arg in sys.argv[1:] if arg != "--write"]
COUNT = int(ARGS[0]) if ARGS else 150 if MICROPYTHON else 2000
APP = ARGS[1] if len(ARGS) > 1 else HERE + "/../../apps/ctf"
sys.path.insert(0, APP)
import rounds

TOP = 0xFFFFFFFF
# Small seeds, large ones and some from all over the range.
SEEDS = [n * 0x9E3779B1 & TOP if n % 2 else n // 2 for n in range(COUNT - 1)] + [TOP]
FEW = SEEDS[:20] + [TOP]
TYPES = ["DISCOVER", "OFFER", "REQUEST", "ACK"]


# The second description of the rules.

def lease_fits(facts, answer, xids=True):
    """Whether these cards are one exchange of the parcel's phone. Without
    `xids`, the addresses alone have to connect them."""
    cards = [facts["cards"][n] for n in answer]
    if [card["type"] for card in cards] != TYPES or cards[0]["mac"] != facts["phone"]["mac"]:
        return False
    if xids and [card["xid"] for card in cards] != [cards[0]["xid"]] * 4:
        return False
    return cards[1]["ip"] == cards[2]["ip"] == cards[3]["ip"]


def cache_history(facts, late=0):
    """The address the phone would use at each minute, one minute at a time.
    `late` moves every expiry and change by that many minutes."""
    changes = {change["at"] + late: change["address"] for change in facts["changes"]}
    asked = [parcel["at"] for parcel in facts["parcels"]]
    published = stored = facts["cached"]["address"]
    left = facts["ttl"] + late
    used = {}
    for minute in range(facts["cached"]["at"], max(asked) + 1):
        if minute in changes:
            published = changes[minute]
        if minute in asked:
            if left <= 0:
                stored, left = published, facts["ttl"] + late
            used[minute] = stored
        left -= 1
    return [used[minute] for minute in asked]


def bits(address):
    return "".join(["{:08b}".format(int(part)) for part in address.split(".")])


def route_fits(facts, parcel, desk):
    """Whether no other matching route is more specific than this one."""
    address = bits(parcel["address"])
    match = []
    for route in facts["routes"]:
        network, length = route["prefix"].split("/")
        start = bits(network)[:int(length)]
        match.append(len(start) if address.startswith(start) else -1)
    return match[desk] >= 0 and match.count(match[desk]) == 1 and match[desk] == max(match)


def tuples(n, size):
    out = [()]
    for _ in range(size):
        out = [head + (k,) for head in out for k in range(n)]
    return out


# Every answer of the right shape: 1,680, 27 and 64.
ANSWERS = {
    "lease": [t for t in tuples(8, 4) if len(set(t)) == 4],
    "cache": tuples(3, 3),
    "route": tuples(4, 3),
}


def right_answers(id, facts):
    if id == "lease":
        return [t for t in ANSWERS[id] if lease_fits(facts, t)]
    if id == "cache":
        used = cache_history(facts)
        return [t for t in ANSWERS[id] if [facts["options"][n] for n in t] == used]
    fits = [[route_fits(facts, parcel, n) for n in range(4)] for parcel in facts["parcels"]]
    return [t for t in ANSWERS[id] if fits[0][t[0]] and fits[1][t[1]] and fits[2][t[2]]]


# The facts as the badge shows them, read back from the text alone. The result
# has the shape of make(), so that a wrong name or metric shows as well.

def minutes(text):
    return int(text[:2]) * 60 + int(text[3:])


def read_cards(id, pages):
    if id == "lease":
        lines = [line for page in pages[1:] for line in page]
        cards = []
        for n in range(0, len(lines), 2):
            number, kind, word, xid = lines[n].split()
            assert int(number) == len(cards) and word == "xid"
            word, value = lines[n + 1].split()
            assert word == {"DISCOVER": "from", "OFFER": "offers", "REQUEST": "wants", "ACK": "leases"}[kind]
            cards.append({"type": kind, "xid": xid, "mac" if kind == "DISCOVER" else "ip": value})
        question = pages[0]
        name, other = question[0].split("'")[0], question[3].split("'")[0]
        assert question[0] == name + "'s phone carries the" and question[6] == name + "'s phone in the"
        mac = question[2].strip()
        macs = [card["mac"] for card in cards if "mac" in card and card["mac"] != mac]
        return {"phone": {"name": name, "mac": mac}, "other": {"name": other, "mac": macs[0]}, "cards": cards}
    if id == "cache":
        story, times = pages[1:]
        assert times[0] == "Deliveries:" and times[4] == "Addresses:"
        moves = [{"at": minutes(story[n][:5]), "address": story[n + 1].strip()} for n in (3, 5)]
        assert [line.split()[0] for line in times[5:]] == ["0", "1", "2"]
        return {
            "name": pages[0][0].split()[1],
            "cached": {"at": minutes(story[0][:5]), "address": story[1].strip()},
            "ttl": int(story[2].split()[1]),
            "changes": moves,
            "parcels": [{"name": line.split()[0], "at": minutes(line.split()[2])} for line in times[1:4]],
            "options": [line.split()[1] for line in times[5:]],
        }
    lines = pages[1] + pages[2]
    routes = []
    for n in range(0, len(lines), 3):
        number, desk, word, metric = lines[n].split()
        assert number == str(len(routes)) and desk[-1] == "," and word == "metric"
        routes.append({"prefix": lines[n + 1].strip(), "desk": desk[:-1], "metric": int(metric)})
        # The last address of the range has the same network bits, then ones.
        length = int(routes[-1]["prefix"].split("/")[1])
        first, last = bits(routes[-1]["prefix"].split("/")[0]), bits(lines[n + 2].split()[2])
        assert first == first[:length] + "0" * (32 - length)
        assert last == first[:length] + "1" * (32 - length)
    parcels = [{"name": line.split()[0], "address": line.split()[2]} for line in pages[0][2:5]]
    return {"routes": routes, "parcels": parcels}


def shape(value):
    """The types in the facts, with the key names."""
    if type(value) is dict:
        assert all([type(key) is str for key in value])
        return {key: shape(value[key]) for key in value}
    if type(value) is list:
        return [shape(item) for item in value]
    assert type(value) in (int, str), value
    return type(value)


def plain(text, most):
    assert type(text) is str and 1 <= len(text) <= most, text
    assert all([32 <= ord(ch) < 127 for ch in text]), text


def test_every_seed_has_one_answer_and_solve_finds_it():
    for id in rounds.PHONE:
        for seed in SEEDS:
            # Only the published form of the facts reaches either solver.
            facts = json.loads(json.dumps(rounds.make(id, seed)))
            before = json.dumps(facts)
            answer = rounds.solve(id, facts)
            assert json.dumps(facts) == before
            assert type(answer) is list
            assert right_answers(id, facts) == [tuple(answer)], (id, seed)


def test_facts_have_the_documented_shape_and_nothing_else():
    def named(value):
        return {"name": str, value: int if value == "at" else str}

    first = {"type": str, "xid": str, "mac": str}
    rest = {"type": str, "xid": str, "ip": str}
    for seed in SEEDS:
        facts = rounds.make("lease", seed)
        assert set(facts) == {"phone", "other", "cards"} and len(facts["cards"]) == 8
        assert shape(facts["phone"]) == shape(facts["other"]) == named("mac")
        for card in facts["cards"]:
            assert shape(card) == (first if card["type"] == "DISCOVER" else rest)
        assert shape(rounds.make("cache", seed)) == {
            "name": str,
            "ttl": int,
            "options": [str] * 3,
            "cached": {"at": int, "address": str},
            "changes": [{"at": int, "address": str}] * 2,
            "parcels": [named("at")] * 3,
        }
        assert shape(rounds.make("route", seed)) == {
            "routes": [{"prefix": str, "desk": str, "metric": int}] * 4,
            "parcels": [named("address")] * 3,
        }


def test_the_answer_follows_the_facts_when_they_move():
    # A solver that knew the generator's order would not notice.
    for seed in SEEDS[:200]:
        for id, key in (("lease", "cards"), ("cache", "options"), ("route", "routes")):
            facts = rounds.make(id, seed)
            items = facts[key]
            before = [items[n] for n in rounds.solve(id, facts)]
            turn = 1 + seed % (len(items) - 1)
            facts[key] = items = items[turn:] + items[:turn]
            assert [items[n] for n in rounds.solve(id, facts)] == before
        facts = rounds.make("lease", seed)
        ours = rounds.solve("lease", facts)
        facts["phone"], facts["other"] = facts["other"], facts["phone"]
        theirs = rounds.solve("lease", facts)
        assert sorted(ours + theirs) == list(range(8))


def test_values_are_synthetic_and_distinct():
    for seed in SEEDS:
        facts = rounds.make("lease", seed)
        assert facts["phone"]["name"] != facts["other"]["name"]
        assert facts["phone"]["mac"] != facts["other"]["mac"]
        assert len({card["xid"] for card in facts["cards"]}) == 2
        assert len({card["ip"] for card in facts["cards"] if "ip" in card}) == 2
        for card in facts["cards"]:
            assert len(card["xid"]) == 8 and int(card["xid"], 16) >= 0
            if "mac" in card:
                assert card["mac"].startswith("00:00:5e:00:53:") and len(card["mac"]) == 17
            else:
                parts = card["ip"].split(".")
                assert parts[:2] == ["192", "168"] and 10 <= int(parts[3]) <= 199
        facts = rounds.make("cache", seed)
        for net, address in zip(("192.0.2.", "198.51.100.", "203.0.113."), facts["options"]):
            assert address.startswith(net) and 1 <= int(address[len(net):]) <= 254
        assert sorted([facts["cached"]["address"]] + [c["address"] for c in facts["changes"]]) == sorted(facts["options"])
        assert len({parcel["name"] for parcel in facts["parcels"]}) == 3
        facts = rounds.make("route", seed)
        assert len({route["desk"] for route in facts["routes"]}) == 4
        assert len({route["metric"] for route in facts["routes"]}) == 4
        assert len({parcel["name"] for parcel in facts["parcels"]}) == 3
        assert len({parcel["address"] for parcel in facts["parcels"]}) == 3
        for parcel in facts["parcels"]:
            assert parcel["address"].startswith("10.") and len(bits(parcel["address"])) == 32
        nets = sorted([(int(route["prefix"].split("/")[1]), route["prefix"].split("/")[0]) for route in facts["routes"]])
        assert nets[0] == (0, "0.0.0.0")
        for (length, outer), (longer, inner) in zip(nets, nets[1:]):
            assert longer > length and bits(inner).startswith(bits(outer)[:length])
        assert 12 <= nets[1][0] <= 15 and 17 <= nets[2][0] <= 22 and 24 <= nets[3][0] <= 28


def test_no_delivery_falls_on_an_expiry_or_a_change():
    for seed in SEEDS:
        facts = rounds.make("cache", seed)
        at = [parcel["at"] for parcel in facts["parcels"]]
        moves = [change["at"] for change in facts["changes"]]
        assert facts["cached"]["at"] < at[0] < at[1] < at[2] < 24 * 60
        assert facts["cached"]["at"] < moves[0] < moves[1]
        assert 20 <= facts["ttl"] <= 35
        assert not set(at) & set(moves)
        # A phone that is one minute late with both would answer the same.
        assert cache_history(facts, 1) == cache_history(facts), seed


def test_shortcuts_fail():
    for seed in SEEDS:
        if seed in FEW:
            # Without the transaction IDs the other phone's cards fit as well.
            facts = rounds.make("lease", seed)
            assert len([t for t in ANSWERS["lease"] if lease_fits(facts, t, False)]) == 2
        facts = rounds.make("cache", seed)
        now = []
        for parcel in facts["parcels"]:
            address = facts["cached"]["address"]
            for change in facts["changes"]:
                if parcel["at"] >= change["at"]:
                    address = change["address"]
            now.append(address)
        assert now != cache_history(facts), seed
        facts = rounds.make("route", seed)
        # The default route is always the cheapest, and never right for all.
        cheap = min(facts["routes"], key=lambda route: route["metric"])
        assert cheap["prefix"] == "0.0.0.0/0"
        assert rounds.solve("route", facts) != [facts["routes"].index(cheap)] * 3
        # At least one parcel has two routes to choose from besides it.
        most = 0
        for parcel in facts["parcels"]:
            matching = 0
            for route in facts["routes"]:
                network, length = route["prefix"].split("/")
                matching += bits(parcel["address"]).startswith(bits(network)[:int(length)])
            most = max(most, matching)
        assert most >= 3


def test_an_answer_stored_again_matters():
    # A player who uses the first answer until it expires, and from then on
    # reads the record for every delivery, is wrong in every round.
    for seed in SEEDS:
        facts = rounds.make("cache", seed)
        expiry = facts["cached"]["at"] + facts["ttl"]
        guess = []
        for parcel in facts["parcels"]:
            address = facts["cached"]["address"]
            for change in facts["changes"]:
                if expiry <= parcel["at"] and change["at"] <= parcel["at"]:
                    address = change["address"]
            guess.append(address)
        assert guess != cache_history(facts), seed


def test_no_round_is_degenerate():
    for id in rounds.PHONE:
        seen = {}
        orders = {}
        for seed in SEEDS:
            facts = rounds.make(id, seed)
            answer = tuple(rounds.solve(id, facts))
            seen[answer] = seen.get(answer, 0) + 1
            if id == "cache":
                # The same answer as first, second or third address in time.
                times = [facts["cached"]["address"]] + [change["address"] for change in facts["changes"]]
                order = tuple([times.index(facts["options"][n]) for n in answer])
                orders[order] = orders.get(order, 0) + 1
            if id == "lease":
                assert list(answer) != sorted(answer), seed
            else:
                assert len(set(answer)) > 1, (id, seed)
        # No answer is a good guess, and each number comes up in each place.
        # The 10 allows for chance in a small sample.
        assert max(seen.values()) <= len(SEEDS) // 7 + 10, (id, max(seen.values()))
        if orders:
            assert max(orders.values()) <= len(SEEDS) * 2 // 5 + 10, orders
        for place in range(len(ANSWERS[id][0])):
            assert {answer[place] for answer in seen} == {answer[place] for answer in ANSWERS[id]}


def cache_facts(ttl, changes, at):
    options = ["192.0.2.1", "198.51.100.2", "203.0.113.3"]
    return {
        "name": "desk.example",
        "ttl": ttl,
        "options": options,
        "cached": {"at": 600, "address": options[0]},
        "changes": [{"at": minute, "address": options[n + 1]} for n, minute in enumerate(changes)],
        "parcels": [{"name": "map", "at": minute} for minute in at],
    }


def test_cache_instants():
    for ttl, changes, at, answer in (
        (30, (610, 700), (629, 630, 631), [0, 1, 1]),  # an answer lasts less than its TTL
        (30, (630, 700), (629, 630, 631), [0, 1, 1]),  # a change counts from its minute
        (30, (631, 700), (630, 631, 659), [0, 0, 0]),  # an old answer is stored again
        (30, (631, 700), (630, 659, 660), [0, 0, 1]),  # for a full TTL from the delivery
        (30, (610, 620), (615, 625, 640), [0, 0, 2]),  # the change in between is never seen
        (10, (605, 612), (611, 620, 621), [1, 1, 2]),
    ):
        facts = cache_facts(ttl, changes, at)
        assert rounds.solve("cache", facts) == answer, (changes, at, rounds.solve("cache", facts))
        assert right_answers("cache", facts) == [tuple(answer)]


def test_route_ranges():
    prefixes = ["10.8.0.0/13", "10.9.64.0/18", "0.0.0.0/0", "10.9.80.64/27"]
    for metrics in ((1, 2, 3, 4), (4, 3, 2, 1)):
        facts = {
            "routes": [{"prefix": p, "desk": "Attic", "metric": m} for p, m in zip(prefixes, metrics)],
            "parcels": [],
        }
        for address, desk in (
            ("10.9.80.64", 3), ("10.9.80.95", 3), ("10.9.80.96", 1), ("10.9.80.63", 1),
            ("10.9.127.255", 1), ("10.9.128.0", 0), ("10.15.255.255", 0), ("10.16.0.0", 2),
            ("10.7.255.255", 2), ("0.0.0.0", 2), ("255.255.255.255", 2),
        ):
            facts["parcels"] = [{"name": "map", "address": address}] * 3
            assert rounds.solve("route", facts) == [desk] * 3, address
            assert right_answers("route", facts) == [(desk,) * 3]


def test_generator():
    # The published FNV-1a results for these strings.
    for text, value in (("", 0x811C9DC5), ("a", 0xE40C292C), ("foobar", 0xBF9CF968)):
        assert rounds.fnv(text) == value
    for n in (1, 2, 3, 7, 256, 65536):
        stream = rounds.Stream("lease", 5)
        twin = rounds.Stream("lease", 5)
        for _ in range(50):
            value = stream.below(n)
            assert 0 <= value < n and value == twin.next() * n // 2 ** 32
    stream = rounds.Stream("lease", 5)
    assert sorted(stream.shuffle(list(range(20)))) == list(range(20))
    seen = {stream.other(5, 2) for _ in range(200)}
    assert seen == {0, 1, 3, 4}


def test_wrong_answers_are_refused():
    for id in rounds.PHONE:
        for seed in FEW[:3] + [TOP]:
            answer = rounds.solve(id, rounds.make(id, seed))
            accepted = [t for t in ANSWERS[id] if rounds.check_answer(id, seed, t)]
            assert accepted == [tuple(answer)]
            assert rounds.check_answer(id, seed, answer)
            for wrong in ([], answer[:-1], answer + [0], answer + answer, answer[1:] + answer[:1] + [9]):
                assert rounds.check_answer(id, seed, wrong) is False


def test_one_code_is_accepted():
    codes = ["".join(["UDAB"[n] for n in t]) for t in tuples(4, 6)]
    for id in rounds.PHONE:
        for seed in FEW[-1:] if MICROPYTHON else FEW[-3:]:
            right = rounds.code(id, seed, rounds.solve(id, rounds.make(id, seed)))
            assert [code for code in codes if rounds.check(id, seed, code)] == [right]
        for seed in FEW:
            right = rounds.code(id, seed, rounds.solve(id, rounds.make(id, seed)))
            assert len(right) == 6 and rounds.check(id, seed, right) is True
            for wrong in (right.lower(), right + "U", right[:-1], " " + right, right + "\n", ""):
                assert rounds.check(id, seed, wrong) is False


def test_codes_differ_between_rounds():
    # A code belongs to its challenge and seed. Few of the 4,096 codes repeat.
    for a, b in (("lease", "cache"), ("cache", "route")):
        assert rounds.code(a, 1, [0, 1, 2]) != rounds.code(b, 1, [0, 1, 2])
    assert len({rounds.code("cache", seed, [0, 1, 2]) for seed in range(100)}) > 90


class Rude:
    def __eq__(self, other):
        raise RuntimeError("compared")

    def __hash__(self):
        raise RuntimeError("hashed")

    def __len__(self):
        raise RuntimeError("measured")


def rude_class():
    """An object whose class raises when compared, where a class can do that."""
    try:
        class Meta(type):
            def __eq__(self, other):
                raise RuntimeError("class compared")

            def __hash__(self):
                raise RuntimeError("class hashed")

        return [Meta("RudeClass", (), {})()]
    except TypeError:
        assert MICROPYTHON
        return []


def test_malformed_input_is_refused():
    junk = [None, True, False, -1, 0.0, 1.5, 2 ** 32, 2 ** 70, float("nan"), "", "0", "lease ", chr(0x20AC), b"lease",
            b"UDABUD", bytearray(4), (), [], [None] * 4, ["0", "1", "2", "3"], [[0], [1], [2]], [Rude()] * 3, {}, {"a": 1},
            {1, 2}, object(), Rude(), Rude, len, iter([1]), range(4), "U" * 5000, [0] * 5000] + rude_class()
    for id in rounds.PHONE:
        right = rounds.solve(id, rounds.make(id, 1))
        press = rounds.code(id, 1, right)
        assert rounds.check(id, 1, press) is True and rounds.check_answer(id, 1, right) is True
        for bad in junk:
            assert rounds.check(id, 1, bad) is False
            assert rounds.check_answer(id, 1, bad) is False
            if bad is not None:
                assert rounds.check(bad, 1, press) is False
                assert rounds.check_answer(bad, 1, right) is False
            assert rounds.check(id, bad, press) is False
            assert rounds.check_answer(id, bad, right) is False
            assert rounds.check(bad, bad, bad) is False
            assert rounds.check_answer(bad, bad, bad) is False
            assert rounds.check_answer(id, 1, right[:-1] + [bad]) is (bad is right[-1])
        # Equal to the right numbers, but not integers.
        assert rounds.check_answer(id, 1, [float(n) for n in right]) is False
        assert rounds.check_answer(id, 1, [n == 1 if n < 2 else n for n in right]) is (min(right) > 1)
    for bad in ((None, 1), ("zones", 1), ("lease", -1), ("lease", 2 ** 32), ("lease", "1"), ("lease", True)):
        try:
            rounds.make(*bad)
        except ValueError:
            continue
        assert False, bad


def test_cards_show_everything_needed():
    for id in rounds.PHONE:
        for seed in SEEDS:
            pages = rounds.cards(id, seed)
            assert type(pages) is list and len(pages) == 3
            for page in pages:
                assert type(page) is list and 1 <= len(page) <= 8
                for line in page:
                    plain(line, 26)
            facts = read_cards(id, pages)
            assert facts == rounds.make(id, seed), (id, seed)
            answer = tuple(rounds.solve(id, rounds.make(id, seed)))
            if id == "lease" and seed not in FEW:
                assert lease_fits(facts, answer)
            else:
                assert right_answers(id, facts) == [answer], (id, seed)


def test_longest_card_lines():
    # The widest values each round can draw, whether or not a seed has them.
    kept = dict(rounds.MAKE)
    name = max(rounds.PHONES, key=len)
    parcel = max(rounds.PARCELS, key=len)
    phone = {"name": name, "mac": "00:00:5e:00:53:ff"}
    cards = [{"type": "REQUEST", "xid": "ffffffff", "ip": "192.168.255.199"}] * 7
    lease = {"phone": phone, "other": phone, "cards": cards + [{"type": "DISCOVER", "xid": "ffffffff", "mac": phone["mac"]}]}
    cache = cache_facts(35, (1000, 1001), (1002, 1003, 1004))
    cache["options"] = [net + "254" for net in rounds.NETS]
    cache["cached"]["address"] = cache["changes"][0]["address"] = cache["changes"][1]["address"] = "198.51.100.254"
    for item in cache["parcels"]:
        item["name"] = parcel
    desk = max(rounds.DESKS, key=len)
    route = {
        "routes": [{"prefix": "10.255.255.240/28", "desk": desk, "metric": 30}] * 4,
        "parcels": [{"name": parcel, "address": "10.255.255.255"}] * 3,
    }
    try:
        for id, facts in (("lease", lease), ("cache", cache), ("route", route)):
            rounds.MAKE[id] = lambda stream: facts
            for page in rounds.cards(id, 0):
                assert len(page) <= 8
                for line in page:
                    plain(line, 26)
            for prompt, labels in rounds.picks(id, 0):
                for line in [prompt] + labels:
                    plain(line, 26)
    finally:
        rounds.MAKE.update(kept)


def test_picks():
    for id in rounds.PHONE:
        for seed in SEEDS[:300]:
            facts = rounds.make(id, seed)
            picks = rounds.picks(id, seed)
            assert len(picks) == len(ANSWERS[id][0])
            for place, (prompt, labels) in enumerate(picks):
                plain(prompt, 26)
                key = {"lease": "cards", "cache": "options", "route": "routes"}[id]
                assert len(labels) == len(facts[key])
                for n, label in enumerate(labels):
                    plain(label, 26)
                    item = facts[key][n]
                    text = item if id == "cache" else item["desk"] if id == "route" else item["type"] + " " + item["xid"]
                    assert label == "%d %s" % (n, text)
                if id == "route":
                    parcel = facts["parcels"][place]
                    assert prompt == parcel["name"] + " to " + parcel["address"]
                elif id == "cache":
                    parcel = facts["parcels"][place]
                    assert prompt[:-5] == parcel["name"] + " at " and minutes(prompt[-5:]) == parcel["at"]
                else:
                    assert prompt == "Card %d of 4" % (place + 1)


def test_texts():
    assert rounds.PHONE == ("lease", "cache", "route")
    texts = [call(id) for id in rounds.PHONE for call in (rounds.hint, rounds.lesson)]
    for text in texts:
        plain(text, 240)
    assert len(set(texts)) == 6


def test_vectors():
    with open(VECTORS) as file:
        vectors = json.load(file)
    for id in rounds.PHONE:
        seeds = [v["seed"] for v in vectors if v["id"] == id]
        assert len(seeds) == len(set(seeds)) >= 50 and 0 in seeds and TOP in seeds
    for v in vectors:
        assert set(v) == {"id", "seed", "facts", "answer", "code"}
        id, seed = v["id"], v["seed"]
        assert rounds.make(id, seed) == v["facts"], (id, seed)
        assert rounds.solve(id, v["facts"]) == v["answer"]
        assert right_answers(id, v["facts"]) == [tuple(v["answer"])]
        assert rounds.code(id, seed, v["answer"]) == v["code"]
        assert rounds.check(id, seed, v["code"]) and rounds.check_answer(id, seed, v["answer"])


def test_size():
    with open(APP + "/rounds.py", "rb") as file:
        source = file.read()
    assert len(source) < 64 * 1024 and max(source) < 128
    if MICROPYTHON:
        # Pointers are twice as wide here as on the badge.
        for id in rounds.PHONE:
            gc.collect()
            before = gc.mem_alloc()
            kept = rounds.make(id, 3), rounds.cards(id, 3), rounds.picks(id, 3)
            gc.collect()
            assert gc.mem_alloc() - before < 16 * 1024, (id, gc.mem_alloc() - before)
            del kept


def write():
    seeds = list(range(25)) + [n * 0x9E3779B1 & TOP for n in range(1, 25)] + [0x7FFFFFFF, 0x80000000, TOP]
    lines = []
    for id in rounds.PHONE:
        for seed in seeds:
            facts = rounds.make(id, seed)
            answer = rounds.solve(id, facts)
            vector = {"id": id, "seed": seed, "facts": facts, "answer": answer, "code": rounds.code(id, seed, answer)}
            lines.append(json.dumps(vector, separators=(",", ":")))
    with open(VECTORS, "w") as file:
        file.write("[\n" + ",\n".join(lines) + "\n]\n")


def main():
    names = [name for name in sorted(globals()) if name.startswith("test_")]
    failed = 0
    for name in names:
        try:
            globals()[name]()
            print("ok", name)
        except Exception as error:
            print("FAIL", name, repr(error)[:300])
            failed += 1
    print("rounds: %d of %d tests failed, %d seeds a round" % (failed, len(names), len(SEEDS)))
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    if "--write" in sys.argv:
        write()
    else:
        main()
