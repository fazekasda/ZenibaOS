# SPDX-License-Identifier: Apache-2.0
#
# The three phone rounds of the Model Citizens CTF: lease, cache and route.
# docs/ctf-rounds.md describes every draw and fact, so that a page in another
# language can make the same rounds. Change both together.
#
# A round is a function of its ID and a 32-bit seed. make() returns the facts
# without the answer, and solve() works from those facts alone. Everything is
# on integers and gives the same result on CPython and MicroPython.

PHONE = ("lease", "cache", "route")

M32 = 0xFFFFFFFF

PHONES = ("Fern", "Juno", "Moss", "Pico", "Rune", "Sage", "Vega", "Wren")
PARCELS = ("book", "clock", "kite", "lamp", "map", "radio", "scarf", "teapot")
DESKS = ("Attic", "Bridge", "Cellar", "Garden", "Harbor", "Library", "Market", "Tower")
STEPS = ("DISCOVER", "OFFER", "REQUEST", "ACK")
MAC = "00:00:5e:00:53:%02x"  # RFC 7042: for documentation
NETS = ("192.0.2.", "198.51.100.", "203.0.113.")  # RFC 5737: for documentation

HINTS = {
    "lease": "A phone discovers, a server offers, the phone requests, the server acknowledges. "
    "Only the discover card shows a MAC address. Its transaction ID, the xid, leads to the other three.",
    "cache": "Take the deliveries in order. While the stored answer is younger than its TTL, the phone does not "
    "look at the record. The first delivery after that stores what the record says at its minute, for another full TTL.",
    "route": "Find every route whose range holds the address. The default route holds them all. "
    "The narrowest range, which has the longest prefix, wins. The metric only decides between equal prefixes.",
}
LESSONS = {
    "lease": "DHCP leases an address in four messages: discover, offer, request and acknowledgement. "
    "The client picks a transaction ID, so phones that join at the same time can tell their replies apart.",
    "cache": "A DNS answer may be reused until its TTL runs out. A correct change to the record therefore "
    "appears late wherever the old answer is still stored. Lower the TTL well before a planned move.",
    "route": "A router uses the most specific route that matches, the one with the longest prefix. "
    "A default route matches everything with length 0, so it only gets what no other route wants, however cheap it is.",
}


def fnv(s):
    h = 0x811C9DC5
    for c in s.encode():
        h = ((h ^ c) * 0x01000193) & M32
    return h


def mix(z):
    z = ((z ^ (z >> 16)) * 0x21F0AAAD) & M32
    z = ((z ^ (z >> 15)) * 0x735A2D97) & M32
    return z ^ (z >> 15)


class Stream:
    def __init__(self, id, seed):
        self.state = fnv("%s.%08x" % (id, seed))

    def next(self):
        self.state = (self.state + 0x9E3779B9) & M32
        return mix(self.state)

    def below(self, n):
        return (self.next() * n) >> 32

    def other(self, n, taken):
        """A number below n that is not `taken`."""
        v = self.below(n - 1)
        return v + 1 if v >= taken else v

    def shuffle(self, a):
        for i in range(len(a) - 1, 0, -1):
            j = self.below(i + 1)
            a[i], a[j] = a[j], a[i]
        return a


def make_lease(r):
    names = r.shuffle(list(PHONES))
    mac = r.below(256)
    macs = (mac, r.other(256, mac))
    high, low = r.below(65536), r.below(65536)
    xids = ("%04x%04x" % (high, low), "%04x%04x" % (r.below(65536), r.other(65536, low)))
    net, host = r.below(256), r.below(190)
    hosts = (host, r.other(190, host))
    # Numbers 0 to 3 are the messages of the parcel's phone, 4 to 7 the others.
    order = list(range(8))
    while True:
        r.shuffle(order)
        at = [order.index(n) for n in range(4)]
        if not at[0] < at[1] < at[2] < at[3]:
            break
    cards = []
    for n in order:
        who, step = n >> 2, n & 3
        card = {"type": STEPS[step], "xid": xids[who]}
        if step:
            card["ip"] = "192.168.%d.%d" % (net, 10 + hosts[who])
        else:
            card["mac"] = MAC % macs[who]
        cards.append(card)
    return {
        "phone": {"name": names[0], "mac": MAC % macs[0]},
        "other": {"name": names[1], "mac": MAC % macs[1]},
        "cards": cards,
    }


def solve_lease(facts):
    cards = facts["cards"]
    for card in cards:
        if card.get("mac") == facts["phone"]["mac"]:
            xid = card["xid"]
    answer = []
    for step in STEPS:
        for n, card in enumerate(cards):
            if card["type"] == step and card["xid"] == xid:
                answer.append(n)
    return answer


def record(facts, minute):
    """What the DNS record says at a minute. A change counts from its minute."""
    address = facts["cached"]["address"]
    for change in facts["changes"]:
        if change["at"] <= minute:
            address = change["address"]
    return address


def make_cache(r):
    options = [net + str(1 + r.below(254)) for net in NETS]
    role = r.shuffle([0, 1, 2])
    names = r.shuffle(list(PARCELS))
    start = 480 + 5 * r.below(85)
    facts = {
        "name": "desk.example",
        "options": options,
        "cached": {"at": start, "address": options[role[0]]},
    }
    while True:
        facts["ttl"] = 20 + 5 * r.below(4)
        first = start + 5 + 5 * r.below(14)
        second = first + 5 + 5 * r.below(18)
        facts["changes"] = [
            {"at": first, "address": options[role[1]]},
            {"at": second, "address": options[role[2]]},
        ]
        # Changes and the TTL are multiples of 5 minutes. Delivery i comes
        # i + 1 minutes after one, so none falls on a change or an expiry.
        parcels = []
        slot = -1
        for i in range(3):
            slot += 1 + r.below(13)
            parcels.append({"name": names[i], "at": start + 5 * slot + i + 1})
        facts["parcels"] = parcels
        used = [options[n] for n in solve_cache(facts)]
        # Some delivery after the first expiry has to use an answer that was
        # stored again and is out of date. Reading the record is wrong there.
        again = [i for i in range(3) if parcels[i]["at"] - start >= facts["ttl"]]
        late = [i for i in again if used[i] != record(facts, parcels[i]["at"])]
        if late and not used[0] == used[1] == used[2]:
            return facts


def solve_cache(facts):
    since, address = facts["cached"]["at"], facts["cached"]["address"]
    answer = []
    for parcel in facts["parcels"]:
        if parcel["at"] - since >= facts["ttl"]:
            since = parcel["at"]
            address = record(facts, since)
        answer.append(facts["options"].index(address))
    return answer


def dotted(value):
    return "%d.%d.%d.%d" % (value >> 24, value >> 16 & 255, value >> 8 & 255, value & 255)


def prefix(text):
    """The network address as an integer, and the prefix length."""
    address, length = text.split("/")
    value = 0
    for part in address.split("."):
        value = value << 8 | int(part)
    return value, int(length)


def make_route(r):
    desks = r.shuffle(list(DESKS))
    names = r.shuffle(list(PARCELS))
    # Level 0 is the default route. Each level lies inside the one before.
    lengths = (0, 12 + r.below(4), 17 + r.below(6), 24 + r.below(5))
    base = 10 << 24 | r.below(65536) << 8
    base |= r.below(256)
    metrics = [1 + r.below(9)] + r.shuffle([10, 20, 30])
    routes = []
    for i, level in enumerate(r.shuffle([0, 1, 2, 3])):
        spare = 32 - lengths[level]
        network = base >> spare << spare if level else 0
        routes.append({
            "prefix": "%s/%d" % (dotted(network), lengths[level]),
            "desk": desks[i],
            "metric": metrics[level],
        })
    spare = 32 - lengths[3]
    base = base >> spare << spare
    while True:
        levels = []
        parcels = []
        for i in range(3):
            level = r.below(4)
            address = base | 1 + r.below((1 << spare) - 2)
            if level < 3:
                # One changed bit leaves the next level but not this one. The
                # first 8 bits stay, so that the address is always private.
                low = max(8, lengths[level])
                address ^= 1 << (31 - low - r.below(lengths[level + 1] - low))
            levels.append(level)
            parcels.append({"name": names[i], "address": dotted(address)})
        a, b, c = [parcel["address"] for parcel in parcels]
        if max(levels) > 1 and min(levels) < max(levels) and a != b and b != c and a != c:
            return {"routes": routes, "parcels": parcels}


def solve_route(facts):
    routes = [prefix(route["prefix"]) for route in facts["routes"]]
    answer = []
    for parcel in facts["parcels"]:
        address = prefix(parcel["address"] + "/32")[0]
        best = -1
        for n, (network, length) in enumerate(routes):
            if (address ^ network) >> (32 - length) == 0 and length > best:
                best = length
                desk = n
        answer.append(desk)
    return answer


MAKE = {"lease": make_lease, "cache": make_cache, "route": make_route}
SOLVE = {"lease": solve_lease, "cache": solve_cache, "route": solve_route}


def known(id, seed):
    return type(id) is str and id in PHONE and type(seed) is int and 0 <= seed <= M32


def make(id, seed):
    if not known(id, seed):
        raise ValueError("no such round")
    return MAKE[id](Stream(id, seed))


def solve(id, facts):
    """The answer. make() uses this too, but only to discard a dull round."""
    return SOLVE[id](facts)


def code(id, seed, answer):
    h = mix(fnv("code.%s.%08x.%s" % (id, seed, "-".join([str(n) for n in answer]))))
    return "".join(["UDAB"[h >> 2 * k & 3] for k in range(6)])


encode = code  # check() has an argument of the same name


def check(id, seed, code):
    if not known(id, seed) or type(code) is not str:
        return False
    return code == encode(id, seed, solve(id, make(id, seed)))


def check_answer(id, seed, answer):
    # "is", because a class can bring its own == through a metaclass.
    if not known(id, seed) or type(answer) is not list and type(answer) is not tuple:
        return False
    # True == 1 and 1.0 == 1, but neither is an answer.
    if [n for n in answer if type(n) is not int]:
        return False
    return list(answer) == solve(id, make(id, seed))


def hint(id):
    return HINTS[id]


def lesson(id):
    return LESSONS[id]


def clock(minute):
    return "%02d:%02d" % divmod(minute, 60)


def cards(id, seed, facts=None):
    facts = facts or make(id, seed)
    if id == "lease":
        phone = facts["phone"]
        pages = [[
            phone["name"] + "'s phone carries the",
            "missing parcel. Its MAC:",
            "  " + phone["mac"],
            facts["other"]["name"] + "'s phone joins too.",
            "Each join keeps one xid.",
            "Pick the four cards of",
            phone["name"] + "'s phone in the",
            "order they were sent.",
        ], [], []]
        words = {"DISCOVER": "from", "OFFER": "offers", "REQUEST": "wants", "ACK": "leases"}
        for n, card in enumerate(facts["cards"]):
            pages[1 + n // 4] += [
                "%d %s xid %s" % (n, card["type"], card["xid"]),
                "  %s %s" % (words[card["type"]], card.get("mac") or card["ip"]),
            ]
        return pages
    if id == "cache":
        cached = facts["cached"]
        story = [
            clock(cached["at"]) + " phone asks and gets",
            "  " + cached["address"],
            "  TTL %d min" % facts["ttl"],
        ]
        for change in facts["changes"]:
            story += [clock(change["at"]) + " record changes to", "  " + change["address"]]
        times = ["Deliveries:"]
        times += ["  %s at %s" % (parcel["name"], clock(parcel["at"])) for parcel in facts["parcels"]]
        times.append("Addresses:")
        times += ["  %d %s" % (n, address) for n, address in enumerate(facts["options"])]
        return [[
            "Which " + facts["name"] + " address",
            "does the phone use for",
            "each delivery? It keeps an",
            "answer until its age is",
            "the TTL. From that minute",
            "the next delivery asks",
            "again and keeps the new",
            "answer for a full TTL.",
        ], story, times]
    pages = [["A router sends each parcel", "to one desk. Which one?"], [], []]
    pages[0] += ["  %s to %s" % (parcel["name"], parcel["address"]) for parcel in facts["parcels"]]
    pages[0].append("A lower metric is cheaper.")
    for n, route in enumerate(facts["routes"]):
        network, length = prefix(route["prefix"])
        pages[1 + n // 2] += [
            "%d %s, metric %d" % (n, route["desk"], route["metric"]),
            "  " + route["prefix"],
            "  up to " + dotted(network | M32 >> length),
        ]
    return pages


def picks(id, seed, facts=None):
    facts = facts or make(id, seed)
    if id == "lease":
        labels = ["%d %s %s" % (n, card["type"], card["xid"]) for n, card in enumerate(facts["cards"])]
        return [("Card %d of 4" % n, labels) for n in range(1, 5)]
    if id == "cache":
        labels = ["%d %s" % (n, address) for n, address in enumerate(facts["options"])]
        return [("%s at %s" % (parcel["name"], clock(parcel["at"])), labels) for parcel in facts["parcels"]]
    labels = ["%d %s" % (n, route["desk"]) for n, route in enumerate(facts["routes"])]
    return [("%s to %s" % (parcel["name"], parcel["address"]), labels) for parcel in facts["parcels"]]
