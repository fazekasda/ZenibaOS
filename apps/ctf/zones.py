# SPDX-License-Identifier: Apache-2.0
#
# The expert round Split Jurisdiction: a small DNS with two servers, a
# referral, an alias and two service records. docs/ctf-live-rounds.md is the
# contract; the messages are those of RFC 1035, SRV of RFC 2782. Pure: no
# firmware module, no clock and no randomness of its own.
#
# A name is a tuple of its labels as bytes, lowercased for comparing. A reply
# repeats the question byte for byte. The only compression is a pointer to the
# name of the question.

import rounds

HINT = (
    "Read every section of a reply, not only the answer. A referral says whom to ask next, an alias "
    "which name to ask about. An SRV record names a host, and the lowest priority number goes first."
)
LESSON = (
    "DNS answers can point further: a referral hands a subdomain to another server, a CNAME renames "
    "the question, and SRV records say which hosts offer a service. Try the lowest priority first."
)

ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
STARTS = ("amber", "birch", "cedar", "coral", "ember", "fern", "hazel", "iron",
          "lark", "maple", "olive", "pearl", "quill", "river", "slate", "wren")
ENDS = ("bay", "brook", "court", "cove", "field", "ford", "gate", "hill",
        "mill", "moor", "point", "port", "ridge", "stead", "vale", "yard")
ADDRESS = bytes((192, 168, 4, 1))
PORT_TEXT = b"port=5301"
HTTP = 80
TTL = 30

A, NS, CNAME, SOA, TXT, SRV, DS, ANY = 1, 2, 5, 6, 16, 33, 43, 255
NOERROR, FORMERR, NXDOMAIN, NOTIMP, REFUSED = 0, 1, 3, 4, 5
POINTER = b"\xc0\x0c"  # to the name of the question
TOP = (b"example",)
SERVICE = (b"_parcel", b"_tcp")


def u16(n):
    return bytes((n >> 8, n & 255))


def wire(name):
    return b"".join([bytes((len(label),)) + label for label in name]) + b"\0"


def txt(text):
    return bytes((len(text),)) + text


def soa(zone):
    numbers = b"".join([u16(n >> 16) + u16(n & 0xFFFF) for n in (1, 3600, 600, 86400, TTL)])
    return zone, SOA, wire((b"ns",) + zone) + wire((b"hostmaster",) + zone) + numbers


class Round:
    def __init__(self, seed, secret):
        r = rounds.Stream("zones." + "".join(["%02x" % b for b in secret]), seed)

        def letters(n):
            return "".join([ALPHABET[r.below(32)] for _ in range(n)])

        self._word = (STARTS[r.below(16)] + ENDS[r.below(16)]).encode()
        first, second = letters(4), letters(4)
        while second == first:
            second = letters(4)
        self._targets = (b"desk-" + first.lower().encode(), b"desk-" + second.lower().encode())
        right, wrong = letters(8), letters(8)
        while wrong == right:
            wrong = letters(8)
        self._codes = (right.lower(), wrong.lower())
        low = 5 * (1 + r.below(8))
        self._priorities = (low, low + 5 * (1 + r.below(8)))
        self._swap = r.below(2)  # whether the second desk comes first
        self._receipt = letters(8)
        self.name = "_parcel._tcp.%08x.example" % seed

    def page(self, code):
        """The text of /zones/CODE, or None for a code of another round."""
        if code == self._codes[0]:
            return "This is the desk of the parcel. Your receipt is %s\n" % self._receipt
        if code == self._codes[1]:
            return "This is the desk to try second. Is there one with a lower priority number?\n"
        return None

    def check(self, text):
        if len(text) > 200 or [c for c in text if c > "\x7f"]:
            return False
        return "".join(text.split()).upper() == self._receipt


def split_label(label):
    """(word, seed) of "SEED" or "WORD-SEED"; the word is None for the former
    and both are None for any other label."""
    if len(label) != 8 and not (len(label) > 9 and label[-9] == 45):
        return None, None
    seed = 0
    for c in label[-8:]:
        if 48 <= c <= 57:
            seed = seed << 4 | c - 48
        elif 97 <= c <= 102:
            seed = seed << 4 | c - 87
        else:
            return None, None
    return (label[:-9] if len(label) > 8 else None), seed


def read_question(data):
    """(name, end of the name) or None. A first question has nothing to point
    back to, so a compression pointer is refused."""
    name = []
    at = 12
    while at < len(data) and at - 12 < 255:
        length = data[at]
        if not length:
            if at + 5 > len(data) or at - 11 > 255:
                return None
            return tuple(name), at + 1
        if length > 63:
            return None
        name.append(data[at + 1:at + 1 + length].lower())
        at += 1 + length
    return None


def message(data, rcode, question=b"", name=None, answer=(), authority=(), additional=(), aa=False):
    out = [data[:2], bytes((0x80 | data[2] & 0x79 | (4 if aa else 0), rcode)),
           u16(1 if question else 0), u16(len(answer)), u16(len(authority)), u16(len(additional)), question]
    for section in (answer, authority, additional):
        for owner, kind, rdata in section:
            out += [POINTER if owner == name else wire(owner), u16(kind), u16(1),
                    u16(0), u16(TTL), u16(len(rdata)), rdata]
    return b"".join(out)


def lookup(server, name, find):
    """What a name under .example is to a server:
    (rcode, zone of the SOA, records of the name, records of a referral).
    The records are None for a name the server does not have."""
    if len(name) == 1:
        if server:
            return REFUSED, None, None, None
        ns = (b"ns",) + TOP
        return NOERROR, TOP, [soa(TOP), (TOP, NS, wire(ns))], None
    zone = name[-2:]
    word, seed = split_label(name[-2])
    rest = name[:-2]
    if server and (seed is None or word is not None):
        return REFUSED, None, None, None
    if seed is None:
        if name == (b"ns",) + TOP:
            return NOERROR, TOP, [(name, A, ADDRESS)], None
        return NXDOMAIN, TOP, None, None
    round_ = find(seed)
    if round_ is None:
        return NXDOMAIN, TOP, None, None
    ns = (b"ns",) + zone
    if word is None:
        if not server:
            return NOERROR, TOP, [], [(zone, NS, wire(ns))]
        if not rest:
            return NOERROR, zone, [soa(zone), (zone, NS, wire(ns))], None
        if rest == (b"ns",):
            return NOERROR, zone, [(name, A, ADDRESS), (name, TXT, txt(PORT_TEXT))], None
        if rest == SERVICE:
            target = SERVICE + (round_._word + b"-" + name[-2],) + TOP
            return NOERROR, zone, [(name, CNAME, wire(target))], None
        if rest == SERVICE[1:]:
            return NOERROR, zone, [], None
        return NXDOMAIN, zone, None, None
    if word == round_._word:
        if not rest or rest == SERVICE[1:]:
            return NOERROR, TOP, [], None
        if rest == SERVICE:
            records = []
            for i in (1, 0) if round_._swap else (0, 1):
                # RFC 2782: the target is not compressed. Weight 0.
                records.append((name, SRV, u16(round_._priorities[i]) + u16(0) + u16(HTTP)
                                + wire((round_._targets[i],) + zone)))
            return NOERROR, TOP, records, None
        if len(rest) == 1 and rest[0] in round_._targets:
            path = b"path=/zones/" + round_._codes[round_._targets.index(rest[0])].encode()
            return NOERROR, TOP, [(name, A, ADDRESS), (name, TXT, txt(path))], None
    return NXDOMAIN, TOP, None, None


def answer(server, data, find):
    """The reply to one DNS message, or None for no reply. server is 0 for
    port 5300 and 1 for port 5301."""
    if len(data) < 12 or data[2] & 0x80:
        return None
    if data[2] & 0x78:
        return message(data, NOTIMP)
    question = read_question(data) if data[4] == 0 and data[5] == 1 else None
    if question is None:
        return message(data, FORMERR)
    name, end = question
    question = data[12:end + 4]
    qtype = data[end] << 8 | data[end + 1]
    if data[end + 2] or data[end + 3] != 1 or name[-1:] != TOP:
        return message(data, REFUSED, question)
    rcode, zone, records, referral = lookup(server, name, find)
    if rcode == REFUSED:
        return message(data, REFUSED, question)
    if referral and not (qtype == DS and len(name) == 2):
        ns = (b"ns", name[-2]) + TOP
        glue = ((ns, A, ADDRESS), (ns, TXT, txt(PORT_TEXT)))
        return message(data, NOERROR, question, name, authority=referral, additional=glue)
    found = [r for r in records or () if qtype == r[1] or qtype == ANY or r[1] == CNAME]
    if not found:
        return message(data, rcode, question, name, authority=(soa(zone),), aa=True)
    glue = []
    for _, kind, rdata in found:
        if kind == NS:
            glue.append(((b"ns",) + name, A, ADDRESS))
        elif kind == SRV:
            host = rdata[7:7 + rdata[6]]
            glue.append(((host,) + name[-2:], A, ADDRESS))
    return message(data, rcode, question, name, answer=found, additional=glue, aa=True)
