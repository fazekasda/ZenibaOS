# SPDX-License-Identifier: Apache-2.0
#
# Tests for apps/ctf/ranges.py, relay.py and zones.py. No unittest, so the same
# file runs on CPython and on MicroPython's unix port:
#
#   python3 tests/ctf/test_live_rules.py [PAIRS [DIRECTORY OF THE MODULES]]
#   micropython tests/ctf/test_live_rules.py
#
# The solvers use only what a player sees: replies, datagrams and DNS messages.
# The DNS client here is written apart from zones.py. With REQUIRE_DNSPYTHON
# set, dnspython has to check the replies as well.
import gc
import sys

HERE = __file__.rsplit("/", 1)[0] if "/" in __file__ else "."
MICROPYTHON = sys.implementation.name == "micropython"
PAIRS = int(sys.argv[1]) if len(sys.argv) > 1 else 300
APP = sys.argv[2] if len(sys.argv) > 2 else HERE + "/../../apps/ctf"
sys.path.insert(0, APP)
import ranges
import relay
import rounds
import zones

DNS = None
if not MICROPYTHON:
    import os
    try:
        import dns.message
        import dns.query
        import dns.rcode
        DNS = sys.modules["dns"]
    except ImportError:
        assert not os.environ.get("REQUIRE_DNSPYTHON"), "dnspython is missing"


def secret(n):
    r = rounds.Stream("test", n)
    return bytes([r.below(256) for _ in range(16)])


# Some seeds at the ends, and each with its own secret.
CASES = [(n * 0x9E3779B1 & 0xFFFFFFFF, secret(n)) for n in range(PAIRS - 1)] + [(0xFFFFFFFF, secret(PAIRS))]


# ---- Partial Delivery ----

def ask(round_, method="GET", **headers):
    """One request. The header if_match is "if-match"."""
    sent = {name.replace("_", "-"): value for name, value in headers.items()}
    status, body, content_type, pairs = round_.reply(method, sent.get)
    got = dict(pairs)
    assert content_type == ranges.TYPE and len(pairs) <= 8 and len(got) == len(pairs)
    assert sum([len(n) + len(v) for n, v in pairs]) <= 512
    assert got["ETag"][0] == got["ETag"][-1] == '"' and got["Cache-Control"] == "no-store"
    assert type(body) is bytes and (method == "HEAD" or len(body) <= 512)
    return status, body, got


def marks(manifest):
    return "".join([line[-1] for line in manifest.decode().split("\n")[:-1]])


def solve_ranges(round_, how="if_match"):
    while True:
        status, body, got = ask(round_, "HEAD")
        assert status == 200 and got["Accept-Ranges"] == "bytes"
        size, tag, data = len(body), got["ETag"], b""  # the length is what HEAD says
        while len(data) < size:
            headers = {"range": "bytes=%d-%d" % (len(data), len(data) + 511), how: tag}
            status, body, got = ask(round_, **headers)
            if status in (412, 400):
                break
            assert status == 206 and got["ETag"] == tag, status
            assert got["Content-Range"] == "bytes %d-%d/%d" % (len(data), len(data) + len(body) - 1, size)
            data += body
        else:
            assert len(data) == size
            return data


def careless(round_):
    """Parts one after another, whatever the ETag says."""
    data = b""
    while True:
        status, body, _ = ask(round_, range="bytes=%d-%d" % (len(data), len(data) + 511))
        if status == 416:
            return data
        data += body


def test_ranges_solved_and_shortcuts_fail():
    for seed, key in CASES:
        round_ = ranges.Round(seed, key)
        manifest = solve_ranges(round_)
        lines = manifest.split(b"\n")
        assert 3000 <= len(manifest) <= 3800 and len(lines) == 17 and lines[16] == b""
        assert not [c for c in manifest if not (c == 10 or 32 <= c < 127)]
        answer = marks(manifest)
        assert len(answer) == 16 and round_.check(answer) and round_.check(" %s %s\n" % (answer[:8].lower(), answer[8:]))
        mixed = careless(ranges.Round(seed, key))
        assert len(mixed) == len(manifest) and not round_.check(marks(mixed))
        # The whole first edition: each part from a new round.
        first = b"".join([ask(ranges.Round(seed, key), range="bytes=%d-%d" % (n, n + 511))[1]
                          for n in range(0, len(manifest), 512)])
        assert len(first) == len(manifest) and not round_.check(marks(first))
        assert not [1 for a, b in zip(marks(first), answer) if a == b]
        for n in (1, 8, 15):
            assert not round_.check(marks(first)[:n] + answer[n:])


def test_ranges_edition_changes_after_2_to_4_parts():
    seen = set()
    for seed, key in CASES:
        round_ = ranges.Round(seed, key)
        tag = ask(round_, "HEAD")[2]["ETag"]
        # None of these counts.
        for _ in range(3):
            assert ask(round_, "HEAD")[0] == 200
            assert ask(round_)[0] == 400
            assert ask(round_, range="bytes=9999-")[0] == 416
            assert ask(round_, range="bytes=0-1", if_match='"x"')[0] == 412
            assert ask(round_, range="bytes=0-1", if_none_match=tag)[0] == 304
        count = 0
        while ask(round_, "HEAD")[2]["ETag"] == tag:
            assert ask(round_, range="bytes=0-0")[2]["ETag"] == tag
            count += 1
            assert count <= 4
        seen.add(count)
        new = ask(round_, "HEAD")[2]["ETag"]
        for _ in range(8):
            assert ask(round_, range="bytes=0-0")[2]["ETag"] == new
    assert seen == {2, 3, 4}


def test_ranges_requests():
    round_ = ranges.Round(5, secret(5))
    whole = ask(round_, "HEAD")[1]
    size = len(whole)

    def get(expect, **headers):
        status, body, got = ask(ranges.Round(5, secret(5)), **headers)
        assert status == expect, (headers, status)
        return body, got

    for text, first, last in (
        ("bytes=0-0", 0, 0), ("bytes=0-", 0, 511), ("bytes=219-220", 219, 220), ("bytes=100-4000", 100, 611),
        ("bytes=-1", size - 1, size - 1), ("bytes=-700", size - 700, size - 189), ("bytes=-99999", 0, 511),
        ("Bytes= 3-4 ,", 3, 4), ("bytes=%d-%d" % (size - 1, size + 9), size - 1, size - 1),
        ("bytes=0-" + "9" * 90, 0, 511),
    ):
        body, got = get(206, range=text)
        assert body == whole[first:last + 1], text
        assert got["Content-Range"] == "bytes %d-%d/%d" % (first, last, size), text
    for text in ("bytes=%d-" % size, "bytes=99999-100000", "bytes=-0", "bytes=%s-" % ("9" * 90)):
        assert get(416, range=text)[1]["Content-Range"] == "bytes */%d" % size
    for text in ("", "bytes", "bytes=", "bytes=-", "bytes=1", "bytes=2-1", "bytes=a-b", "bytes=+1-2",
                 "bytes=1 -2", "bytes=1-2-3", "bytes=0-1,3-4", "items=0-1", "bytes=\xb2-", "bytes=0-" + "9" * 10000):
        get(400, range=text)
    tag = ask(round_, "HEAD")[2]["ETag"]
    get(206, range="bytes=0-1", if_match=tag)
    get(206, range="bytes=0-1", if_match="*")
    get(206, range="bytes=0-1", if_match='"a", %s' % tag)
    get(206, range="bytes=0-1", if_range=tag)
    get(206, range="bytes=0-1", if_none_match='"a"')
    get(412, range="bytes=0-1", if_match="W/" + tag)
    get(412, range="bytes=0-1", if_match="")
    get(412, range="bytes=0-1", if_match=tag * 200)
    get(412, range="bytes=0-1", if_match='"a", ' * 250 + tag)  # too long to be read
    get(304, range="bytes=0-1", if_none_match="W/" + tag)
    get(400, range="bytes=0-1", if_range="W/" + tag)
    get(400, range="bytes=0-1", if_range="Wed, 23 Dec 2026 10:00:00 GMT")
    get(400, if_match='"a"')  # a refused request has no preconditions
    assert ask(round_, "HEAD", if_match='"a"')[0] == 412
    assert ask(round_, "HEAD", range="bytes=0-1")[:2] == (200, whole)
    for method in ("PUT", "POST"):
        status, _, got = ask(round_, method, range="bytes=0-1")
        assert status == 405 and got["Allow"] == "GET, HEAD"


# ---- Relay Desk ----

def solve_relay(round_, seed, lose):
    """Says HELLO until it has the dispatch. `lose` drops datagrams."""
    assert relay.parse(b"HELLO %08x\n" % seed) == ("hello", seed)
    got = {}
    for _ in range(40):
        stream = round_.stream()
        assert stream[-1] == b"END 12\n"
        for datagram in stream[:-1]:
            if not lose():
                head, text = datagram.decode().split()
                n, total = head.split("/")
                got[int(n)] = text
                assert total == "12"
        for n in range(1, 13):
            if n not in got:
                assert relay.parse(b"AGAIN %08x %d" % (seed, n)) == ("again", seed, n)
                reply = round_.part(n)
                if reply != b"SENT %d\n" % n and not lose():
                    head, text = reply.decode().split()
                    assert head == "%d/12" % n
                    got[n] = text
        if len(got) == 12:
            return "".join([got[n] for n in range(1, 13)])
    raise AssertionError("not solved")


def test_relay_solved_and_shortcuts_fail():
    for seed, key in CASES:
        round_ = relay.Round(seed, key)
        r = rounds.Stream("loss", seed)
        answer = solve_relay(round_, seed, lambda: not r.below(3))
        assert answer == solve_relay(round_, seed, lambda: False)
        assert len(answer) == 36 and round_.check(answer) and round_.check(answer.lower() + " \n")
        stream = round_.stream()
        assert stream == round_.stream() == relay.Round(seed, key).stream() and len(stream) == 14
        assert max([len(d) for d in stream]) <= 512
        order = [int(d.split(b"/")[0]) for d in stream[:-1]]
        unique = sorted(set(order))
        missing = [n for n in range(1, 13) if n not in unique]
        assert len(order) == 13 and len(unique) == 11 and 2 <= missing[0] <= 11
        assert sorted([order.count(n) for n in unique]) == [1] * 9 + [2] * 2
        # Where each would stand without the reordering.
        for place, n in enumerate(order):
            homes = [i for i, m in enumerate(sorted(order)) if m == n]
            assert min([abs(place - i) for i in homes]) <= 3, (order, n)
        arrived = []
        for d in stream[:-1]:
            if d not in arrived:
                arrived.append(d)
        texts = [d.split()[1].decode() for d in arrived]
        assert not round_.check("".join(texts))  # nothing asked again
        lost = round_.part(missing[0]).split()[1].decode()
        assert not round_.check("".join(texts) + lost)  # by arrival
        inserted = texts[:missing[0] - 1] + [lost] + texts[missing[0] - 1:]
        assert not round_.check("".join(inserted))
        # AGAIN alone gives one part and eleven times SENT.
        replies = [round_.part(n) for n in range(1, 13)]
        given = [reply for reply in replies if not reply.startswith(b"SENT ")]
        assert given == [round_.part(missing[0])] and given[0].startswith(b"%d/12 " % missing[0])
        assert [reply for n, reply in enumerate(replies, 1) if n != missing[0]] == [
            b"SENT %d\n" % n for n in unique]
        assert not round_.check(given[0].split()[1].decode())
    for n in (0, 13, -1, True, 1.0, "1", None):
        assert round_.part(n) is None


def test_relay_parse():
    assert relay.parse(b"HELLO 0000000a") == ("hello", 10)
    assert relay.parse(b"AGAIN ffffffff 12\r\n") == ("again", 0xFFFFFFFF, 12)
    for data in (b"", b"\n", b"HELLO", b"HELLO ", b"HELLO 0000000A", b"hello 0000000a", b"HELLO 0000000a ",
                 b"HELLO  0000000a", b"HELLO 0000000a\n\n", b"HELLO 0000000a\r", b"HELLO 000000a",
                 b"AGAIN 0000000a", b"AGAIN 0000000a x", b"AGAIN 0000000a -1", b"AGAIN 0000000a 100",
                 b"HELLO 0000000a 1", b"\xff" * 512):
        assert relay.parse(data) is None, data


# ---- Split Jurisdiction: a client ----

def query(name, qtype, ident=0x1234, flags=0x0100, klass=1, extra=b""):
    wire = b"".join([bytes((len(label),)) + label.encode() for label in name.split(".") if label])
    head = [ident >> 8, ident & 255, flags >> 8, flags & 255, 0, 1, 0, 0, 0, 0, 0, 1 if extra else 0]
    return bytes(head) + wire + bytes((0, qtype >> 8, qtype & 255, klass >> 8, klass & 255)) + extra


def word(data, at):
    return data[at] << 8 | data[at + 1]


def read_name(data, at):
    labels, end = [], None
    for _ in range(64):
        length = data[at]
        if length >= 192:
            end = end or at + 2
            at = word(data, at) & 0x3FFF
        elif length:
            labels.append(data[at + 1:at + 1 + length].decode())
            at += 1 + length
        else:
            return ".".join(labels), end or at + 1
    raise AssertionError("a name without end")


def parse(data):
    at = 12
    for _ in range(word(data, 4)):
        at = read_name(data, at)[1] + 4
    sections = []
    for count in (word(data, 6), word(data, 8), word(data, 10)):
        records = []
        for _ in range(count):
            owner, at = read_name(data, at)
            kind, length, start = word(data, at), word(data, at + 8), at + 10
            at = start + length
            if kind in (zones.NS, zones.CNAME):
                value = read_name(data, start)[0]
            elif kind == zones.A:
                value = "%d.%d.%d.%d" % tuple(data[start:at])
            elif kind == zones.TXT:
                value = data[start + 1:at].decode()
            elif kind == zones.SRV:
                value = (word(data, start), word(data, start + 4), read_name(data, start + 6)[0])
            else:
                value = data[start:at]
            records.append((owner, kind, value))
        sections.append(records)
    assert at == len(data), "bytes left over"
    return data[3] & 15, bool(data[2] & 4), sections[0], sections[1], sections[2]


LARGEST = [0]


def dns_ask(find, server, name, qtype, **more):
    data = query(name, qtype, **more)
    reply = zones.answer(server, data, find)
    assert reply is not None and reply[:2] == data[:2] and reply[2] & 0x80 and not reply[2] & 2
    assert len(reply) <= 512
    LARGEST[0] = max(LARGEST[0], len(reply))
    if DNS is not None:
        theirs = dns.message.from_wire(reply)
        if reply[5]:
            assert dns.message.from_wire(data).is_response(theirs), name
    return parse(reply)


def solve_zones(find, first, lowest=True):
    """From the first question to the texts of the desk that was chosen."""
    servers = {5300: 0, 5301: 1}
    name, server = first, 0
    for _ in range(8):
        rcode, aa, answer, authority, additional = dns_ask(find, server, name, zones.SRV)
        assert rcode == 0, (name, rcode)
        if not answer and authority and authority[0][1] == zones.NS:
            assert not aa
            host = authority[0][2]
            glue = {kind: value for owner, kind, value in additional if owner == host}
            assert glue[zones.A] == "192.168.4.1"
            server = servers[int(glue[zones.TXT].split("=")[1])]
        elif answer[0][1] == zones.CNAME:
            name, server = answer[0][2], 0
        else:
            break
    records = sorted([value for _, kind, value in answer if kind == zones.SRV])
    assert len(records) == 2 and records[0][0] != records[1][0]
    priority, port, target = records[0 if lowest else 1]
    assert port == 80 and dns_ask(find, server, target, zones.A)[2][0][2] == "192.168.4.1"
    path = dns_ask(find, server, target, zones.TXT)[2][0][2]
    assert path.startswith("path=/zones/")
    return path.split("/")[-1]


def session(seed, key):
    round_ = zones.Round(seed, key)
    return round_, lambda asked: round_ if asked == seed else None


def test_zones_solved_and_shortcuts_fail():
    orders, receipts = set(), []
    for seed, key in CASES:
        round_, find = session(seed, key)
        assert round_.name == "_parcel._tcp.%08x.example" % seed
        text = round_.page(solve_zones(find, round_.name))
        receipt = text.split()[-1]
        assert len(receipt) == 8 and round_.check(receipt) and round_.check(" %s " % receipt.lower())
        wrong = round_.page(solve_zones(find, round_.name, lowest=False))
        assert "try second" in wrong and receipt not in wrong
        assert not round_.check(wrong.split()[-1]) and not round_.check(wrong)
        if receipts:
            assert not round_.check(receipts[-1])
            assert round_.page(last) is None
        receipts.append(receipt)
        last = solve_zones(find, round_.name)
        target = dns_ask(find, 1, round_.name, zones.CNAME)[2][0][2]
        answers = dns_ask(find, 0, target, zones.SRV)[2]
        orders.add(answers[0][2][0] < answers[1][2][0])
    assert orders == {True, False} and len(set(receipts)) == len(CASES)


def test_zones_table():
    seed = 0x00C0FFEE
    round_, find = session(seed, secret(1))
    zone = "00c0ffee.example"
    far = dns_ask(find, 1, round_.name, zones.SRV)[2][0][2]
    word_zone = far[len("_parcel._tcp."):]
    assert len(word_zone.split("-")[0]) == 8, word_zone
    spelled = query("_PARCEL._Tcp.00C0FFEE.Example", zones.SRV)
    assert zones.answer(1, spelled, find)[12:len(spelled)] == spelled[12:]
    assert parse(zones.answer(1, spelled, find))[2][0][2] == far

    def expect(server, name, qtype, rcode, soa_of=None, **more):
        got, aa, answer, authority, additional = dns_ask(find, server, name, qtype, **more)
        assert got == rcode, (server, name, qtype, got)
        if soa_of is not None:
            assert not answer and aa and [(o.lower(), k) for o, k, _ in authority] == [(soa_of, zones.SOA)]
        return answer, authority, additional

    for server in (0, 1):
        expect(server, "parcel.test", zones.A, 5)
        expect(server, "", zones.A, 5)
        expect(server, round_.name, zones.SRV, 5, klass=3)
        for name in ("11111111.example", "_parcel._tcp.11111111.example"):
            expect(server, name, zones.SRV, 3, "example")
        expect(server, round_.name, zones.SRV, 4, flags=0x1000)
        expect(server, round_.name, zones.SRV, 4, flags=0x2800)
        expect(server, round_.name, zones.SRV, 4, flags=0x0800)  # opcode 1
        expect(server, round_.name, zones.SRV, 5, klass=0x0101)
        # AA and TC of a question are not echoed. dns_ask() looks at TC.
        for name in (round_.name, "parcel.test"):
            reply = zones.answer(server, query(name, zones.SRV, flags=0x0700), find)
            assert not reply[2] & 2 and bool(reply[2] & 4) == (server == 1 and name == round_.name)
    expect(0, "amberbay-11111111.example", zones.SRV, 3, "example")
    expect(0, "nothing.example", zones.A, 3, "example")
    expect(0, "x-" + zone, zones.A, 3, "example")
    expect(0, "no." + word_zone, zones.A, 3, "example")
    expect(1, "no." + zone, zones.A, 3, zone)
    expect(1, far, zones.SRV, 5)
    expect(1, "example", zones.SOA, 5)
    expect(1, round_.name, zones.CNAME, 0)
    expect(1, round_.name, zones.A, 0)  # the alias answers every type
    expect(1, "_tcp." + zone, zones.A, 0, zone)
    expect(1, zone, zones.A, 0, zone)
    expect(1, "ns." + zone, zones.SRV, 0, zone)
    expect(0, "example", zones.A, 0, "example")
    expect(0, word_zone, zones.SRV, 0, "example")
    expect(0, "_tcp." + word_zone, zones.SRV, 0, "example")
    expect(0, far, zones.TXT, 0, "example")
    expect(0, zone, zones.DS, 0, "example")
    assert len(expect(0, "example", zones.NS, 0)[2]) == 1
    assert len(expect(0, "example", zones.SOA, 0)[0]) == 1
    assert len(expect(1, zone, zones.ANY, 0)[0]) == 2
    assert expect(1, "ns." + zone, zones.TXT, 0)[0][0][2] == "port=5301"
    assert expect(0, "ns.example", zones.A, 0)[0][0][2] == "192.168.4.1"
    # EDNS is ignored: no OPT comes back.
    opt = bytes((0, 0, 41, 4, 208, 0, 0, 0, 0, 0, 0))
    answer, _, additional = expect(0, far, zones.SRV, 0, extra=opt)
    assert len(answer) == 2 and [k for _, k, _ in additional] == [zones.A, zones.A]

    good = query(round_.name, zones.SRV)
    assert zones.answer(0, good[:11], find) is None
    assert zones.answer(0, b"", find) is None
    assert zones.answer(0, good[:2] + b"\x81" + good[3:], find) is None
    for bad in (
        good[:12], good[:-1], good[:20],
        good[:5] + b"\0" + good[6:], good[:5] + b"\2" + good[6:], good[:4] + b"\1" + good[5:],
        good[:12] + b"\xc0\x0c\0\1\0\1", good[:12] + b"\x40ab\0\0\1\0\1",
        good[:12] + b"\x40" + b"a" * 64 + b"\0\0\1\0\1",  # no label is that long
        good[:12] + (b"\x3f" + b"a" * 63) * 4 + b"\0\0\1\0\1",
    ):
        reply = zones.answer(0, bad, find)
        assert reply[3] == 1 and len(reply) == 12, bad
    # The longest names there are, with a dot inside a label.
    for end in (b"\7example\0", b"\x0800c0ffee\7example\0"):
        room = 255 - len(end)
        labels = b""
        while room > 1:
            n = min(63, room - 1)
            labels += bytes((n,)) + b"." * n
            room -= n + 1
        data = good[:12] + labels + end + b"\0\x21\0\1"
        for server in (0, 1):
            reply = zones.answer(server, data, find)
            assert len(reply) <= 512 and reply[12:len(data)] == data[12:]
            LARGEST[0] = max(LARGEST[0], len(reply))
            parse(reply)


def test_dnspython_client():
    """A real client over UDP on this machine."""
    if DNS is None:
        return
    import socket
    import threading
    round_, find = session(7, secret(7))
    sockets = []
    for server in (0, 1):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        sockets.append(s)

        def serve(s=s, server=server):
            while True:
                data, address = s.recvfrom(513)
                if data == b"stop":
                    return
                s.sendto(zones.answer(server, data, find), address)

        threading.Thread(target=serve, daemon=True).start()

    def udp(server, name, kind, **more):
        q = dns.message.make_query(name, kind, **more)
        return dns.query.udp(q, "127.0.0.1", port=sockets[server].getsockname()[1], timeout=5)

    referral = udp(0, round_.name, "SRV", use_edns=0)
    assert referral.authority[0].to_text().split()[-2:] == ["NS", "ns.00000007.example."]
    assert sorted([r.rdtype.name for r in referral.additional]) == ["A", "TXT"]
    target = udp(1, round_.name, "SRV").answer[0][0].target.to_text()
    records = sorted(udp(0, target, "SRV").answer[0], key=lambda r: r.priority)
    path = udp(0, records[0].target, "TXT").answer[0][0].strings[0]
    assert round_.check(round_.page(path.decode().split("/")[-1]).split()[-1])
    assert udp(0, "gone.example", "A").rcode() == dns.rcode.NXDOMAIN
    for s in sockets:
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"stop", s.getsockname())


# ---- All three ----

def mutate(r, data):
    data = bytearray(data)
    for _ in range(1 + r.below(4)):
        how = r.below(5)
        at = r.below(len(data) + 1)
        if how == 0 and data:
            data[at % len(data)] = r.below(256)
        elif how == 1 and data:
            data[at % len(data)] ^= 1 << r.below(8)
        elif how == 2:
            data = data[:at]
        elif how == 3:
            data = data[:at] + bytes([r.below(256) for _ in range(1 + r.below(8))]) + data[at:]
        else:
            data = data[:at] + data[r.below(at + 1):]
    return bytes(data[:600])


def test_fuzz():
    r = rounds.Stream("fuzz", 1)
    round_, find = session(0x00C0FFEE, secret(1))
    far = dns_ask(find, 1, round_.name, zones.SRV)[2][0][2]
    names = [round_.name, far, "00c0ffee.example", "ns.00c0ffee.example", "example", "ns.example"]
    queries = [query(name, kind) for name in names for kind in (zones.SRV, zones.TXT, zones.NS, zones.ANY)]
    datagrams = [b"HELLO 00c0ffee\n", b"AGAIN 00c0ffee 5"]
    ranged = ranges.Round(1, secret(1))
    tag = ask(ranged, "HEAD")[2]["ETag"]
    texts = ["bytes=0-511", "bytes=-20", "bytes=3000-", tag, "W/" + tag + ', "x"', "*"]
    for n in range(4000):
        data = mutate(r, queries[n % len(queries)])
        reply = zones.answer(n % 2, data, find)
        if reply is not None:
            assert len(reply) <= 512
            LARGEST[0] = max(LARGEST[0], len(reply))
            assert reply[:2] == data[:2] and reply[2] & 0x80
            if DNS is not None and reply[5]:
                try:
                    dns.message.from_wire(reply)
                except dns.exception.DNSException as error:
                    raise AssertionError((data, reply, error))
        parsed = relay.parse(mutate(r, datagrams[n % 2]))
        assert parsed is None or parsed[0] in ("hello", "again")
        headers = {}
        for name in ("range", "if-match", "if-none-match", "if-range"):
            if r.below(3 if name == "range" else 2):
                headers[name] = "".join([chr(c) for c in mutate(r, texts[r.below(len(texts))].encode())])
        status = ranged.reply("GET", headers.get)[0]
        assert status in (206, 304, 400, 412, 416), (status, headers)
        text = "".join([chr(c) for c in mutate(r, b"ABCD EFGH 2345")])
        assert ranged.check(text) is False


def test_texts_and_check():
    for module in (ranges, relay, zones):
        for text in (module.HINT, module.LESSON):
            assert 0 < len(text) <= 240 and not [c for c in text if not " " <= c <= "~"], text
        round_ = module.Round(3, secret(3))
        for text in ("", " ", "A" * 100000, "\xdf" * 8, "ﬁ", "\0"):
            assert round_.check(text) is False


def test_secret_matters():
    for seed in (0, 9):
        first, second = ranges.Round(seed, secret(1)), ranges.Round(seed, secret(2))
        assert marks(solve_ranges(first)) != marks(solve_ranges(second))
        assert relay.Round(seed, secret(1)).stream() != relay.Round(seed, secret(2)).stream()


def test_memory():
    if not MICROPYTHON:
        return
    gc.collect()
    before = gc.mem_alloc()
    round_ = ranges.Round(1, secret(1))
    ask(round_, "HEAD")
    ask(round_, range="bytes=0-511")
    gc.collect()
    assert gc.mem_alloc() - before < 5 * 1024, gc.mem_alloc() - before


for name, test in sorted(globals().items()):
    if name.startswith("test_"):
        gc.collect()
        test()
        print("ok", name)
print("pairs", len(CASES), "largest DNS reply", LARGEST[0], "dnspython", DNS is not None)
