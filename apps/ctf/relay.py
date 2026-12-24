# SPDX-License-Identifier: Apache-2.0
#
# The expert round Relay Desk: the rules of a numbered stream of datagrams with
# copies, reordering and one missing part. docs/ctf-live-rounds.md is the
# contract. Pure: no firmware module, no clock and no randomness of its own.

import rounds

HINT = (
    "Say HELLO with your seed and keep every datagram. Put the parts in the order of their numbers, "
    "not of arrival, and drop the copies. HELLO again if some are lost. One number never comes: ask for that one."
)
LESSON = (
    "UDP may lose, repeat and reorder datagrams, and it does not send again by itself. Sequence "
    "numbers let the receiver sort the parts, drop copies and ask for what is missing."
)

ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
PARTS = 12
END = b"END 12\n"


def parse(data):
    """("hello", seed), ("again", seed, n) or None. The seed and n are ints."""
    if len(data) > 24:  # "AGAIN 01234567 12\r\n" has 19
        return None
    if data.endswith(b"\n"):
        data = data[:-1]
        if data.endswith(b"\r"):
            data = data[:-1]
    words = data.split(b" ")
    if len(words) == 2 and words[0] == b"HELLO":
        n = None
    elif len(words) == 3 and words[0] == b"AGAIN" and 0 < len(words[2]) <= 2:
        n = 0
        for c in words[2]:
            if not 48 <= c <= 57:
                return None
            n = n * 10 + c - 48
    else:
        return None
    if len(words[1]) != 8:
        return None
    seed = 0
    for c in words[1]:
        if 48 <= c <= 57:
            seed = seed << 4 | c - 48
        elif 97 <= c <= 102:
            seed = seed << 4 | c - 87
        else:
            return None
    return ("hello", seed) if n is None else ("again", seed, n)


class Round:
    def __init__(self, seed, secret):
        r = rounds.Stream("relay." + "".join(["%02x" % b for b in secret]), seed)
        self._text = "".join([ALPHABET[r.below(32)] for _ in range(3 * PARTS)])
        missing = 2 + r.below(PARTS - 2)  # never the first or the last
        sent = [n for n in range(1, PARTS + 1) if n != missing]
        base = sorted(sent + r.shuffle(list(sent))[:2])
        while True:
            # Sorting by place + 0..3 moves nothing more than 3 places. The
            # low 4 bits only break ties.
            keys = [(i + r.below(4) << 4 | r.below(16), i) for i in range(len(base))]
            order = [base[i] for _, i in sorted(keys)]
            firsts = [n for i, n in enumerate(order) if n not in order[:i]]
            # A player who goes by arrival has to be wrong.
            if firsts != sorted(firsts):
                break
        self._order = bytes(order)

    def _datagram(self, n):
        return ("%d/%d %s\n" % (n, PARTS, self._text[3 * n - 3:3 * n])).encode()

    def part(self, n):
        """The answer to AGAIN: the part that the stream leaves out, "SENT n"
        for one that is in it, or None for a number outside of 1 to 12."""
        if type(n) is not int or not 1 <= n <= PARTS:
            return None
        return ("SENT %d\n" % n).encode() if n in self._order else self._datagram(n)

    def stream(self):
        """The datagrams of one stream, in the order of sending."""
        return [self._datagram(n) for n in self._order] + [END]

    def check(self, text):
        if len(text) > 200 or [c for c in text if c > "\x7f"]:
            return False
        return "".join(text.split()).upper() == self._text
