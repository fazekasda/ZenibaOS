# SPDX-License-Identifier: Apache-2.0
#
# The expert round Partial Delivery: the rules of one manifest that is fetched
# in parts and changes edition on the way. docs/ctf-live-rounds.md is the
# contract, RFC 9110 the meaning of the headers. Pure: no firmware module, no
# clock and no randomness of its own.
#
# The manifest is never kept. Every line has the same length, so a part is made
# of the one to three lines that hold it. A Round keeps two strings of 16
# marks, two ETags, 16 bytes of word choices, a parcel name and three small
# numbers: less than 1 KB. A HEAD builds the whole manifest (3,520 bytes) for
# its caller to measure, and keeps none of it.

import rounds

HINT = (
    "Ask for the manifest in parts with a Range header, at most 512 bytes each. Look at the ETag "
    "of every reply: all your parts must share one. If-Match makes the desk tell you when it has changed."
)
LESSON = (
    "A range request fetches part of a resource. A strong ETag names one exact version of it. With "
    "If-Match a client learns that the version changed and starts again instead of gluing two together."
)

ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
LINES, WIDTH = 16, 220
SIZE = LINES * WIDTH
PART = 512  # the longest body of a 206
HEADER = 100  # the longest Range that is read
TAGS = 1024  # the longest list of entity tags that is read
TYPE = "text/plain; charset=us-ascii"
VERBS = ("was booked in at", "was weighed at", "was sorted at", "was stamped at",
         "was held at", "was sent on from", "was scanned at", "was shelved at")
NOTES = (
    " Read me: the answer is the 16 marks at the ends of these 16 lines, in order.",
    " Take all the marks from one edition. The ETag header names the edition.",
    " If the ETag changes, drop what you have and start again.",
)
ONE_PART = "This desk hands out parts of at most 512 bytes. Ask with a header like Range: bytes=0-511\n"
BAD_RANGE = "Ask for one range of bytes, like Range: bytes=0-511\n"
BEHIND = "That range is behind the end of the manifest.\n"
CHANGED = "The manifest has changed. Look at the ETag and start again.\n"


def number(text):
    """A decimal number, at most 10**9, or None."""
    if not text or [c for c in text if c not in "0123456789"]:
        return None
    text = text.lstrip("0")
    return 1000000000 if len(text) > 9 else int(text or "0")


def parse_range(text):
    """(first, last) within the manifest, () for a range that cannot be
    satisfied, or None for anything but one range of bytes."""
    if len(text) > HEADER:
        return None
    unit, equals, spec = text.strip(" \t").partition("=")
    if not equals or unit.lower() != "bytes":
        return None
    specs = [part.strip(" \t") for part in spec.split(",")]
    specs = [part for part in specs if part]  # RFC 9110 5.6.1: empty elements
    if len(specs) != 1:
        return None
    first, dash, last = specs[0].partition("-")
    if not dash:
        return None
    if not first:
        length = number(last)
        if length is None:
            return None
        return (max(SIZE - length, 0), SIZE - 1) if length else ()
    start = number(first)
    end = number(last) if last else 1000000000
    if start is None or end is None or end < start:
        return None
    if start >= SIZE:
        return ()
    return start, min(end, SIZE - 1)


def names(value, tag, weak):
    """Whether an If-Match or If-None-Match value names the tag."""
    if len(value) > TAGS:
        return False
    if value.strip(" \t") == "*":
        return True
    for item in value.split(","):
        item = item.strip(" \t")
        if weak and item.startswith("W/"):
            item = item[2:]
        if item == tag:
            return True
    return False


class Round:
    def __init__(self, seed, secret):
        r = rounds.Stream("ranges." + "".join(["%02x" % b for b in secret]), seed)
        self._parcel = rounds.PARCELS[r.below(len(rounds.PARCELS))]
        self._words = bytes([r.below(64) for _ in range(LINES)])
        first = [r.below(32) for _ in range(LINES)]
        second = [r.other(32, mark) for mark in first]  # no line keeps its mark
        self._marks = tuple("".join([ALPHABET[n] for n in marks]) for marks in (first, second))
        # Never a raw number of the stream: mix() can be run backwards.
        tags = []
        while len(tags) < 2:
            tag = '"%s"' % "".join([ALPHABET[r.below(32)] for _ in range(12)])
            if tag not in tags:
                tags.append(tag)
        self._tags = tuple(tags)
        self._change = 2 + r.below(3)  # partial replies of the first edition
        self._parts = 0
        self._edition = 0

    def _line(self, edition, n):
        word = self._words[n]
        text = "%02d/16 the %s %s the %s desk, checked by %s.%s" % (
            n + 1, self._parcel, VERBS[word & 7], rounds.DESKS[word >> 3],
            rounds.PHONES[(word + n) & 7], NOTES[n] if n < len(NOTES) else "")
        return "%s %s mark %s\n" % (text, "." * (WIDTH - len(text) - 9), self._marks[edition][n])

    def _bytes(self, first, last):
        top = first // WIDTH
        text = "".join([self._line(self._edition, n) for n in range(top, last // WIDTH + 1)])
        return text[first - top * WIDTH:last + 1 - top * WIDTH].encode()

    def _answer(self, status, body, extra=()):
        headers = (("ETag", self._tags[self._edition]), ("Accept-Ranges", "bytes"),
                   ("Cache-Control", "no-store"))
        return status, body, TYPE, headers + extra

    def reply(self, method, headers):
        """(status, body, content_type, headers). For HEAD the body is the
        whole manifest: the caller declares its length and sends none of it."""
        if method != "GET" and method != "HEAD":
            return self._answer(405, b"Use GET or HEAD.\n", (("Allow", "GET, HEAD"),))
        tag = self._tags[self._edition]
        span = None
        if method == "GET":
            wanted = headers("range")
            condition = headers("if-range")
            # A stale If-Range drops the Range (RFC 9110 13.1.5).
            if wanted is None or condition is not None and condition.strip(" \t") != tag:
                return self._answer(400, ONE_PART.encode())
            span = parse_range(wanted)
            if span is None:
                return self._answer(400, BAD_RANGE.encode())
        # The preconditions, in the order of RFC 9110 13.2.2.
        condition = headers("if-match")
        if condition is not None and not names(condition, tag, False):
            return self._answer(412, CHANGED.encode())
        condition = headers("if-none-match")
        if condition is not None and names(condition, tag, True):
            return self._answer(304, b"")
        if method == "HEAD":
            return self._answer(200, self._bytes(0, SIZE - 1))
        if not span:
            return self._answer(416, BEHIND.encode(), (("Content-Range", "bytes */%d" % SIZE),))
        first, last = span
        last = min(last, first + PART - 1)
        reply = self._answer(206, self._bytes(first, last),
                             (("Content-Range", "bytes %d-%d/%d" % (first, last, SIZE)),))
        self._parts += 1
        if self._parts >= self._change:
            self._edition = 1
        return reply

    def check(self, text):
        """Whether these are the marks of the second edition. The first can
        never be had whole."""
        if len(text) > 200 or [c for c in text if c > "\x7f"]:
            return False
        return "".join(text.split()).upper() == self._marks[1]
