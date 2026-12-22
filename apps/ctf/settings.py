# SPDX-License-Identifier: Apache-2.0
#
# The CTF's settings.json (docs/ctf-settings.md). parse() returns
# (settings, None) or (None, (field, reason)). Both strings are fixed texts of
# at most 26 characters, plus a place in a list or a line number: nothing
# from the file is ever put in them.

VERSION = 1
SIZE_MAX = 2048  # bytes of a file, with its byte-order mark
MODES = ("offline", "phone", "hotspot")
CHANNELS = (1, 5, 9, 13)
CHALLENGES = ("lease", "cache", "route", "relay", "ranges", "zones")
SITE_MAX = 80
SSID_MAX = 32
SEASON_MAX = 24
DEPTH_MAX = 4  # of nested values; the settings use three
RESERVED = ("eduroam", "freifunk", "spacenet")  # anywhere in an SSID
PLACEHOLDERS = (".example", ".invalid", ".test", ".localhost")

TOP = ("version", "season", "mode", "site", "ssid", "channel", "maxPlayers", "inbox", "challenges")
INBOX = ("acceptMessages", "capacity")
CHALLENGE = ("id", "points")

DIGITS = "0123456789"
LOWER = "abcdefghijklmnopqrstuvwxyz"
ALNUM = DIGITS + LOWER + "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
HEX = DIGITS + "abcdefABCDEF"

TWICE = object()  # stands for the value of a field given more than once


def _refuse(field, reason):
    raise ValueError((field, reason))


class _Json:
    """Strict JSON (RFC 8259) from valid UTF-8 bytes.

    The badge's own json module accepts malformed files. Here every number
    that is not a plain integer reads as None, which no field accepts, so the
    error names the field. A field given twice reads as TWICE."""

    def __init__(self, raw, at):
        self.s = raw
        self.i = at

    def fail(self):
        _refuse("", "not valid JSON, line %d" % (self.s[:self.i].count(b"\n") + 1))

    def peek(self):
        # The next byte after any space, 0 at the end.
        while self.i < len(self.s) and self.s[self.i] in b" \t\r\n":
            self.i += 1
        return self.s[self.i] if self.i < len(self.s) else 0

    def take(self, c):
        if self.peek() != c:
            return False
        self.i += 1
        return True

    def need(self, c):
        if not self.take(c):
            self.fail()

    def document(self):
        value = self.value(0)
        self.peek()
        if self.i < len(self.s):
            self.fail()
        return value

    def value(self, depth):
        c = self.peek()
        if depth > DEPTH_MAX:
            _refuse("", "nested too deep")
        if c == 0x7B:  # {
            return self.object(depth)
        if c == 0x5B:  # [
            return self.array(depth)
        if c == 0x22:
            return self.string()
        if c == 0x2D or 0x30 <= c <= 0x39:
            return self.number()
        for word, value in ((b"true", True), (b"false", False), (b"null", None)):
            if self.s[self.i:self.i + len(word)] == word:
                self.i += len(word)
                return value
        self.fail()

    def object(self, depth):
        out = {}
        self.need(0x7B)
        if self.take(0x7D):
            return out
        while True:
            if self.peek() != 0x22:
                self.fail()
            key = self.string()
            self.need(0x3A)
            value = self.value(depth + 1)
            out[key] = TWICE if key in out else value
            if self.take(0x7D):
                return out
            self.need(0x2C)

    def array(self, depth):
        out = []
        self.need(0x5B)
        if self.take(0x5D):
            return out
        while True:
            out.append(self.value(depth + 1))
            if self.take(0x5D):
                return out
            self.need(0x2C)

    def number(self):
        at = self.i
        while self.i < len(self.s) and self.s[self.i] in b"0123456789+-.eE":
            self.i += 1
        text = str(self.s[at:self.i], "utf-8")
        digits = text[1:] if text[0] == "-" else text
        if not _only(digits, DIGITS) or (digits[0] == "0" and text != "0"):
            return None
        return int(text)

    def hex4(self):
        n = 0
        for _ in range(4):
            c = self.s[self.i] if self.i < len(self.s) else 0
            if not c or chr(c) not in HEX:
                self.fail()
            n = n * 16 + int(chr(c), 16)
            self.i += 1
        return n

    def string(self):
        self.need(0x22)
        out = []
        at = self.i
        while True:
            c = self.s[self.i] if self.i < len(self.s) else 0
            if c < 0x20:
                self.fail()
            self.i += 1
            if c != 0x22 and c != 0x5C:
                continue
            out.append(str(self.s[at:self.i - 1], "utf-8"))
            if c == 0x22:
                return "".join(out)
            c = self.s[self.i] if self.i < len(self.s) else 0
            k = b'"\\/bfnrtu'.find(bytes([c]))
            if k < 0:
                self.fail()
            self.i += 1
            out.append('"\\/\b\f\n\r\t'[k] if k < 8 else self.escape())
            at = self.i

    def escape(self):
        n = self.hex4()
        if 0xD800 <= n < 0xDC00 and self.s[self.i:self.i + 2] == b"\\u":  # the first half of a pair
            self.i += 2
            low = self.hex4()
            if not 0xDC00 <= low < 0xE000:
                self.fail()
            return chr(0x10000 + ((n - 0xD800) << 10) + low - 0xDC00)
        if 0xD800 <= n < 0xE000:
            self.fail()
        return chr(n)


def _utf8(raw):
    # The badge's decoder lets overlong forms and surrogates through.
    i = 0
    while i < len(raw):
        c = raw[i]
        i += 1
        if c < 0x80:
            continue
        if not 0xC2 <= c <= 0xF4:
            return False
        low = 0xA0 if c == 0xE0 else 0x90 if c == 0xF0 else 0x80
        high = 0x9F if c == 0xED else 0x8F if c == 0xF4 else 0xBF
        for _ in range(1 if c < 0xE0 else 2 if c < 0xF0 else 3):
            if i >= len(raw) or not low <= raw[i] <= high:
                return False
            low, high = 0x80, 0xBF
            i += 1
    return True


def _only(text, chars):
    return bool(text) and all(c in chars for c in text)


def _printable(text):
    return all(" " <= c <= "~" for c in text)


def _object(value, path, fields):
    # Missing fields come first: a misspelled name is reported as the field
    # it should have been, because the wrong name itself is never shown.
    if not isinstance(value, dict):
        _refuse(path, "must be an object")
    prefix = path + "." if path else ""
    for name in fields:
        if name not in value:
            _refuse(prefix + name, "is missing")
    for name in value:
        if name not in fields:
            _refuse(path, "unknown field")
    for name in fields:
        if value[name] is TWICE:
            _refuse(prefix + name, "given twice")


def _text(value, field):
    if not isinstance(value, str):
        _refuse(field, "must be text")
    return value


def _integer(value, field):
    # A bool is an int in CPython.
    if not isinstance(value, int) or isinstance(value, bool):
        _refuse(field, "must be a whole number")
    return value


def _season(value):
    _text(value, "season")
    if not 1 <= len(value) <= SEASON_MAX:
        _refuse("season", "must be 1 to 24 characters")
    if not _only(value, LOWER + DIGITS + "-"):
        _refuse("season", "only a-z, 0-9 and -")
    if value[0] == "-":
        _refuse("season", "must not start with -")


def _host(site):
    # The authority without its port.
    return site[8:].partition("/")[0].partition(":")[0]


def _site(value):
    def bad(reason):
        _refuse("site", reason)

    _text(value, "site")
    if not _printable(value) or " " in value:
        bad("printable ASCII, no spaces")
    if len(value) > SITE_MAX:
        bad("longer than 80 characters")
    if not value.startswith("https://"):
        bad("must start with https://")
    if "?" in value or "#" in value:
        bad("no ? or # allowed")
    authority, slash, path = value[8:].partition("/")
    if "@" in authority:
        bad("no user name allowed")
    if "[" in authority:
        bad("no IP address allowed")
    port = authority.partition(":")
    if port[1] and not (_only(port[2], DIGITS) and port[2][0] != "0" and int(port[2]) < 65536):
        bad("port is not valid")
    host = _host(value)
    if host != host.lower():
        bad("domain needs lower case")
    labels = host.split(".")
    for label in labels:
        if not _only(label, LOWER + DIGITS + "-") or len(label) > 63 or label[0] == "-" or label[-1] == "-":
            bad("domain is not valid")
    # Browsers read a host whose last label is a number as an IPv4 address,
    # also in hex and with fewer than four parts. Each starts with a digit.
    if labels[-1][0] in DIGITS:
        bad("no IP address allowed")
    if len(labels) < 2:
        bad("needs a full domain name")
    if not all(c in ALNUM + "-._~/" for c in path):
        bad("path is not valid")
    if not slash or value[-1] != "/":
        bad("must end with /")
    # Browsers resolve . and .., so the address would not be the one shown.
    if any(part in ("", ".", "..") for part in path.split("/")[:-1]):
        bad("no empty, . or .. segment")


def _ssid(value):
    _text(value, "ssid")
    if not _printable(value):
        _refuse("ssid", "printable ASCII only")
    if not 1 <= len(value) <= SSID_MAX:
        _refuse("ssid", "must be 1 to 32 characters")
    if value[0] == " " or value[-1] == " ":
        _refuse("ssid", "no space at either end")
    low = value.lower()
    if (_only(low[:2], DIGITS) and low[2:4] == "c3") or any(name in low for name in RESERVED):
        _refuse("ssid", "reserved network name")


def _challenges(value):
    # {id: points}
    if not isinstance(value, (list, tuple)):
        _refuse("challenges", "must be a list")
    if not 1 <= len(value) <= len(CHALLENGES):
        _refuse("challenges", "must have 1 to 6 entries")
    out = {}
    for i, entry in enumerate(value):
        path = "challenges[%d]" % i
        _object(entry, path, CHALLENGE)
        if _text(entry["id"], path + ".id") not in CHALLENGES:
            _refuse(path + ".id", "unknown challenge")
        if entry["id"] in out:
            _refuse(path + ".id", "listed twice")
        if not 1 <= _integer(entry["points"], path + ".points") <= 100:
            _refuse(path + ".points", "must be 1 to 100")
        out[entry["id"]] = entry["points"]
    return out


class Settings:
    """Valid settings, made by parse() and replace(). The attributes have the
    names and shapes of the file's fields. Read them; change with replace()."""

    def __init__(self, data):
        # The version comes first, so a file of a later version says so.
        if isinstance(data, dict) and data.get("version", TWICE) is not TWICE:
            if _integer(data["version"], "version") != VERSION:
                _refuse("version", "must be 1")
        _object(data, "", TOP)
        _season(data["season"])
        if _text(data["mode"], "mode") not in MODES:
            _refuse("mode", "unknown mode")
        _site(data["site"])
        _ssid(data["ssid"])
        if _integer(data["channel"], "channel") not in CHANNELS:
            _refuse("channel", "must be 1, 5, 9 or 13")
        if not 1 <= _integer(data["maxPlayers"], "maxPlayers") <= 2:
            _refuse("maxPlayers", "must be 1 or 2")
        inbox = data["inbox"]
        _object(inbox, "inbox", INBOX)
        if not isinstance(inbox["acceptMessages"], bool):
            _refuse("inbox.acceptMessages", "must be true or false")
        if not 1 <= _integer(inbox["capacity"], "inbox.capacity") <= 50:
            _refuse("inbox.capacity", "must be 1 to 50")
        points = _challenges(data["challenges"])
        self.version = VERSION
        self.season = data["season"]
        self.mode = data["mode"]
        self.site = data["site"]
        self.ssid = data["ssid"]
        self.channel = data["channel"]
        self.maxPlayers = data["maxPlayers"]
        self.inbox = {name: inbox[name] for name in INBOX}
        # In the fixed order, so the order in the file has no meaning.
        self.challenges = [{"id": c, "points": points[c]} for c in CHALLENGES if c in points]

    def __eq__(self, other):
        return isinstance(other, Settings) and all(getattr(self, name) == getattr(other, name) for name in TOP)

    def replace(self, **changes):
        # A list or object is replaced whole. ValueError((field, reason)).
        data = {name: getattr(self, name) for name in TOP}
        data.update(changes)
        return Settings(data)

    def points(self, id):
        for entry in self.challenges:
            if entry["id"] == id:
                return entry["points"]
        return None

    def rules(self):
        return [[entry["id"], entry["points"]] for entry in self.challenges]

    @property
    def placeholder(self):
        # A name reserved for examples and tests: phone mode needs a real site.
        host = _host(self.site)
        return any(host.endswith(name) for name in PLACEHOLDERS)


def parse(raw):
    if len(raw) > SIZE_MAX:
        return None, ("", "larger than 2048 bytes")
    if not _utf8(raw):
        return None, ("", "not valid UTF-8")
    try:
        # Some editors put a byte-order mark first.
        return Settings(_Json(raw, 3 if raw[:3] == b"\xef\xbb\xbf" else 0).document()), None
    except ValueError as error:
        if not error.args:  # so MicroPython raises it when memory runs out
            raise MemoryError
        return None, error.args[0]


def _quoted(text):
    # Valid settings hold printable ASCII only.
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def dump(settings):
    s = settings
    return ("""{
  "version": %d,
  "season": %s,
  "mode": %s,
  "site": %s,
  "ssid": %s,
  "channel": %d,
  "maxPlayers": %d,
  "inbox": {"acceptMessages": %s, "capacity": %d},
  "challenges": [
    %s
  ]
}
""" % (s.version, _quoted(s.season), _quoted(s.mode), _quoted(s.site), _quoted(s.ssid), s.channel, s.maxPlayers,
       "true" if s.inbox["acceptMessages"] else "false", s.inbox["capacity"],
       ",\n    ".join(['{"id": %s, "points": %d}' % (_quoted(c), p) for c, p in s.rules()]))).encode()
