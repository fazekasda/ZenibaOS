# SPDX-License-Identifier: Apache-2.0
#
# Reads the citizen badge's settings.json (docs/citizen-app.md). parse()
# returns (settings, None) or (None, reason). A reason is a fixed text: no
# value from the file is ever put in a message or printed.

SERVICES = ("Email", "GitHub", "Signal", "Discord", "Telegram", "Matrix", "Instagram")
TOPIC_MAX = 26  # characters of the 5 x 7 font on one 160-pixel line
NO_FILE = "NO SETTINGS.JSON FOUND"
BAD_FILE = "SETTINGS.JSON NOT VALID"
NO_NAME = "NAME IS MISSING"

DIGITS = "0123456789"
HEX = DIGITS + "abcdef"
ALNUM = DIGITS + "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
ATOM = ALNUM + "!#$%&'*+-/=?^_`{|}~"  # RFC 5322, what a mail address holds
DEPTH_MAX = 8  # of nested values; the settings use three


class Settings:
    def __init__(self, name, topics, motion, contacts):
        self.name = name
        self.topics = topics
        self.motion = motion
        self.contacts = contacts  # [(service, payload)], in file order


class _Json:
    """Strict JSON (RFC 8259) from UTF-8 bytes; anything else is a ValueError.

    The badge's own json module takes commas and colons for spaces, so it
    reads a file with a missing or extra one as something the wearer may not
    have meant. A key given twice in one object is refused for that reason
    too. No setting is a number, so a number is only checked and reads as 0."""

    def __init__(self, raw):
        self.s = raw
        self.i = 0

    def fail(self):
        raise ValueError("json")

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
        if self.peek() or self.i < len(self.s):
            self.fail()
        return value

    def value(self, depth):
        c = self.peek()
        if depth > DEPTH_MAX:
            self.fail()
        if c == 0x7B:  # {
            return self.object(depth)
        if c == 0x5B:  # [
            return self.array(depth)
        if c == 0x22:
            return self.string()
        for word, value in ((b"true", True), (b"false", False), (b"null", None)):
            if self.s[self.i:self.i + len(word)] == word:
                self.i += len(word)
                return value
        return self.number()

    def object(self, depth):
        out = {}
        self.need(0x7B)
        if self.take(0x7D):
            return out
        while True:
            if self.peek() != 0x22:
                self.fail()
            key = self.string()
            if key in out:
                self.fail()
            self.need(0x3A)
            out[key] = self.value(depth + 1)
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

    def digits(self):
        at = self.i
        while self.i < len(self.s) and self.s[self.i] in b"0123456789":
            self.i += 1
        if self.i == at:
            self.fail()
        return self.i - at

    def follows(self, chars):
        if self.i < len(self.s) and self.s[self.i] in chars:
            self.i += 1
            return True
        return False

    def number(self):
        self.follows(b"-")
        zero = self.s[self.i:self.i + 1] == b"0"
        if self.digits() > 1 and zero:
            self.fail()
        if self.follows(b"."):
            self.digits()
        if self.follows(b"eE"):
            self.follows(b"+-")
            self.digits()
        return 0

    def hex4(self):
        n = 0
        for c in self.s[self.i:self.i + 4]:
            at = HEX.find(chr(c).lower())
            if at < 0:
                self.fail()
            n = n * 16 + at
        if self.i + 4 > len(self.s):
            self.fail()
        self.i += 4
        return n

    def string(self):
        self.need(0x22)
        out = []
        at = self.i
        while True:
            if self.i >= len(self.s) or self.s[self.i] < 0x20:
                self.fail()
            c = self.s[self.i]
            self.i += 1
            if c != 0x22 and c != 0x5C:
                continue
            out.append(str(self.s[at:self.i - 1], "utf-8"))
            if c == 0x22:
                return "".join(out)
            c = self.s[self.i:self.i + 1]
            self.i += 1
            if c == b"u":
                n = self.hex4()
                if 0xD800 <= n < 0xDC00:  # the first half of a pair
                    if self.s[self.i:self.i + 2] != b"\\u":
                        self.fail()
                    self.i += 2
                    low = self.hex4()
                    if not 0xDC00 <= low < 0xE000:
                        self.fail()
                    n = 0x10000 + ((n - 0xD800) << 10) + low - 0xDC00
                elif 0xDC00 <= n < 0xE000:
                    self.fail()
                out.append(chr(n))
            else:
                k = b'"\\/bfnrt'.find(c)
                if not c or k < 0:
                    self.fail()
                out.append('"\\/\b\f\n\r\t'[k])
            at = self.i


def _text(raw):
    # The badge's decoder lets overlong forms and surrogates through, and its
    # strings keep the bytes they came from, so encode each character anew.
    text = str(raw, "utf-8")
    if any(0xD800 <= ord(c) < 0xE000 for c in text) or "".join([chr(ord(c)) for c in text]).encode() != raw:
        raise ValueError("utf-8")


def _only(text, chars):
    return bool(text) and all(c in chars for c in text)


def _after(text, *prefixes):
    # What follows the first matching prefix, or "".
    for p in prefixes:
        if text.startswith(p):
            return text[len(p):]
    return ""


def _decoded(text):
    # Percent escapes undone, "" if one is malformed or not printable ASCII.
    parts = text.split("%")
    out = [parts[0]]
    for part in parts[1:]:
        code = part[:2].lower()
        if len(code) != 2 or not _only(code, HEX):
            return ""
        c = chr(int(code, 16))
        if not "!" <= c <= "~":
            return ""
        out.append(c + part[2:])
    return "".join(out)


def _domain(text):
    # A DNS name with at least two labels. The last one is not a number.
    labels = text.split(".")
    if len(text) > 253 or len(labels) < 2 or _only(labels[-1], DIGITS):
        return False
    return all(_only(n, ALNUM + "-") and len(n) <= 63 and n[0] != "-" and n[-1] != "-" for n in labels)


def _server(text):
    # A Matrix server name: a domain and an optional port.
    host, colon, port = text.partition(":")
    if colon and not (_only(port, DIGITS) and len(port) <= 5 and 0 < int(port) < 65536):
        return False
    return _domain(host)


def _email(p):
    # RFC 6068: one address. What an address may not hold raw is escaped.
    local, at, domain = _after(p, "mailto:").partition("@")
    if not at or any(c in "/?#[]&;=:,()\"\\<>^`{|}" for c in local):
        return False
    local = _decoded(local)
    return len(local) <= 64 and all(_only(atom, ATOM) for atom in local.split(".")) and _domain(domain)


def _github(p):
    user = _after(p, "https://github.com/")
    if user.endswith("/"):
        user = user[:-1]
    return _only(user, ALNUM + "-_") and len(user) <= 39 and user[0] in ALNUM and user[-1] in ALNUM


# Paths of instagram.com that are pages of the site and not profiles.
INSTAGRAM_PAGES = ("p", "explore", "reel", "reels", "stories", "accounts", "direct", "about", "developer", "legal")


def _instagram(p):
    user = _after(p, "https://www.instagram.com/", "https://instagram.com/")
    if user.endswith("/"):
        user = user[:-1]
    return (1 <= len(user) <= 30 and _only(user, ALNUM + "._")
            and user[0] != "." and user[-1] != "." and ".." not in user and user.lower() not in INSTAGRAM_PAGES)


def _signal(p):
    # A username link holds 48 bytes in base64url. A number link holds the
    # international number.
    token = _after(p, "https://signal.me/#eu/")
    if token:
        return len(token) == 64 and _only(token, ALNUM + "-_")
    return _phone(_after(p, "https://signal.me/#p/"))


def _phone(text):
    return text[:1] == "+" and _only(text[1:], DIGITS) and text[1] != "0" and 7 <= len(text) - 1 <= 15


def _discord(p):
    user = _after(p, "https://discord.com/users/")
    if user:
        return _only(user, DIGITS) and 17 <= len(user) <= 20
    code = _after(p, "https://discord.gg/", "https://discord.com/invite/")
    return _only(code, ALNUM + "-") and 2 <= len(code) <= 32 and code[0] != "-" and code[-1] != "-"


def _telegram(p):
    path = _after(p, "https://t.me/")
    if _phone(path):
        return True
    invite = _after(path, "+", "joinchat/")
    if invite:
        return _only(invite, ALNUM + "-_") and not _only(invite, DIGITS) and 16 <= len(invite) <= 64
    return (_only(path, ALNUM + "_") and 4 <= len(path) <= 32 and path[0] not in DIGITS + "_"
            and path[-1] != "_" and "__" not in path)


def _matrix(p):
    user, query, extra = _after(p, "https://matrix.to/#/").partition("?")
    user = _decoded(user)
    local, colon, server = user[1:].partition(":")
    if user[:1] != "@" or len(user) > 255 or not _only(local, ALNUM + "._=-/+") or not _server(server):
        return False
    if query:
        for field in extra.split("&"):
            if field != "action=chat" and not _server(_decoded(_after(field, "via="))):
                return False
    return True


CHECKS = (_email, _github, _signal, _discord, _telegram, _matrix, _instagram)


def valid(service, payload):
    # Printable ASCII without spaces, in the service's own form. The payload
    # is never trimmed or rewritten: the code holds exactly this string.
    if service not in SERVICES or not isinstance(payload, str) or not payload:
        return False
    if not all("!" <= c <= "~" for c in payload):
        return False
    return CHECKS[SERVICES.index(service)](payload)


def _contacts(entries):
    out, seen = [], []
    if not isinstance(entries, list):
        return out
    for e in entries:
        if not isinstance(e, dict):
            continue
        service = e.get("service")
        if not isinstance(service, str) or service not in SERVICES or service in seen:
            continue
        # The first entry of a service decides, also when it is disabled, so
        # a duplicate further down cannot show what the first one hides.
        seen.append(service)
        if e.get("enabled") is True and valid(service, e.get("payload")):
            out.append((service, e["payload"]))
    return out


def _topics(entries):
    if not isinstance(entries, list):
        return []
    return [t for t in entries
            if isinstance(t, str) and t.strip() and len(t) <= TOPIC_MAX and all(" " <= c <= "~" for c in t)]


def parse(raw):
    try:
        if raw[:3] == b"\xef\xbb\xbf":  # the mark some editors put first
            raw = raw[3:]
        _text(raw)
        data = _Json(raw).document()
    except ValueError:  # UnicodeError is one
        return None, BAD_FILE
    if not isinstance(data, dict):
        return None, BAD_FILE
    name = data.get("name")
    if not isinstance(name, str) or not name.strip() or any(c < " " or c == "\x7f" for c in name):
        return None, NO_NAME
    # Anything but a literal true keeps the artwork still.
    motion = data.get("motion", True) is True
    return Settings(name, _topics(data.get("topics")), motion, _contacts(data.get("contacts"))), None


def load(read):
    try:
        raw = read("settings.json")
    except (OSError, ValueError):
        return None, NO_FILE
    return parse(raw)
