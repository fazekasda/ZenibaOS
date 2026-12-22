# SPDX-License-Identifier: Apache-2.0
#
# Reads the citizen badge's settings.json (docs/citizen-app.md). parse()
# returns (settings, None) or (None, reason). A reason is a fixed text: no
# value from the file is ever put in a message or printed.
import json

SERVICES = ("Email", "GitHub", "Signal", "Discord", "Telegram", "Matrix")
TOPIC_MAX = 26  # characters of the 5 x 7 font on one 160-pixel line
NO_FILE = "NO SETTINGS.JSON FOUND"
BAD_FILE = "SETTINGS.JSON NOT VALID"
NO_NAME = "NAME IS MISSING"

DIGITS = "0123456789"
ALNUM = DIGITS + "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


class Settings:
    def __init__(self, name, topics, motion, contacts):
        self.name = name
        self.topics = topics
        self.motion = motion
        self.contacts = contacts  # [(service, payload)], in file order


def _only(text, chars):
    return bool(text) and all(c in chars for c in text)


def _after(text, *prefixes):
    # What follows the first matching prefix, or "".
    for p in prefixes:
        if text.startswith(p):
            return text[len(p):]
    return ""


def _email(p):
    parts = _after(p, "mailto:").split("@")
    if len(parts) != 2 or any(c in "?#/&,;:<>()[]\"\\" for c in parts[0]):
        return False
    return bool(parts[0]) and all(_only(label, ALNUM + "-") for label in parts[1].split("."))


def _github(p):
    user = _after(p, "https://github.com/")
    if user.endswith("/"):
        user = user[:-1]
    return _only(user, ALNUM + "-")


def _signal(p):
    return bool(_after(p, "https://signal.me/#"))


def _discord(p):
    user = _after(p, "https://discord.com/users/")
    if user:
        return _only(user, DIGITS)
    return _only(_after(p, "https://discord.gg/", "https://discord.com/invite/"), ALNUM + "-_")


def _telegram(p):
    path = _after(p, "https://t.me/")
    return bool(path) and path[0] not in "/?#"


def _matrix(p):
    user = _after(p, "https://matrix.to/#/@", "https://matrix.to/#/%40")
    for colon in (":", "%3A", "%3a"):
        at = user.find(colon)
        if at > 0:
            server = user[at + len(colon):]
            return bool(server) and server[0] not in "/?#"
    return False


CHECKS = (_email, _github, _signal, _discord, _telegram, _matrix)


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
        data = json.loads(str(raw, "utf-8"))
    except Exception:  # what a bad file raises differs between json builds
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
