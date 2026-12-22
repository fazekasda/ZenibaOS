# SPDX-License-Identifier: Apache-2.0
"""Planted defects for test_settings.py.

  python3 tests/ctf/settings_mutants.py <Python or MicroPython> ...

Each mutant removes one safeguard from a copy of apps/ctf/settings.py, and the
named test must then fail on every interpreter given. A pattern that is not
found exactly once is an error, so a refactor cannot silently retire a mutant."""
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(HERE, "..", "..", "apps", "ctf", "settings.py")

MUTANTS = (
    ("the size limit is one byte too high", [("len(raw) > SIZE_MAX", "len(raw) > SIZE_MAX + 1")], "test_size"),
    ("the size is checked after the encoding",
     [('    if len(raw) > SIZE_MAX:\n        return None, ("", "larger than 2048 bytes")\n', ""),
      ('"not valid UTF-8")\n', '"not valid UTF-8")\n    if len(raw) > SIZE_MAX:\n'
                              '        return None, ("", "larger than 2048 bytes")\n')], "test_size"),
    ("surrogates pass as UTF-8", [("0x9F if c == 0xED else ", "")], "test_utf8"),
    ("overlong forms pass as UTF-8", [("0xA0 if c == 0xE0 else ", "")], "test_utf8"),
    ("a cut character reads past the end", [("i >= len(raw) or ", "")], "test_utf8"),
    ("a byte-order mark is refused", [('3 if raw[:3] == b"\\xef\\xbb\\xbf" else 0', "0")], "test_byte_order_mark"),
    ("text after the document is ignored", [("        self.peek()\n        if self.i < len(self.s):\n            self.fail()\n", "")],
     "test_json_refused"),
    ("a comma may be left out", [("                return out\n            self.need(0x2C)\n\n    def array",
                                 "                return out\n            self.take(0x2C)\n\n    def array")], "test_json_refused"),
    ("control characters pass in a string", [("if c < 0x20:", "if not c:")], "test_json_refused"),
    ("half of a surrogate pair passes", [("        if 0xD800 <= n < 0xE000:\n            self.fail()\n", "")],
     "test_json_refused"),
    ("nesting has no limit", [("depth > DEPTH_MAX", "depth > 9999")], "test_depth"),
    ("leading zeros and -0 pass", [(' or (digits[0] == "0" and text != "0")', "")], "test_channel"),
    ("a fraction is cut off", [("            return None\n        return int(text)", '            text = text.split(".")[0]\n'
                                "        return int(text)")], "test_channel"),
    ("true counts as 1", [("not isinstance(value, int) or isinstance(value, bool)",
                           "value is not True and not isinstance(value, int)")], "test_version"),
    ("the last of two fields wins", [("TWICE if key in out else value", "value")], "test_fields_given_twice"),
    ("unknown fields are ignored", [('            _refuse(path, "unknown field")', "            pass")], "test_unknown_fields"),
    ("an unknown field is named", [('_refuse(path, "unknown field")', "_refuse(name, \"unknown field\")")], "test_unknown_fields"),
    ("the version is not checked first", [('data.get("version", TWICE) is not TWICE', "False")], "test_version"),
    ("a season may be 25 characters", [("SEASON_MAX = 24", "SEASON_MAX = 25")], "test_season"),
    ("a season may start with -", [('if value[0] == "-":', "if False:")], "test_season"),
    ("a channel is only a range", [("CHANNELS = (1, 5, 9, 13)", "CHANNELS = range(1, 14)")], "test_channel"),
    ("three players", [('"maxPlayers") <= 2', '"maxPlayers") <= 3')], "test_players"),
    ("an inbox of 51", [('"inbox.capacity") <= 50', '"inbox.capacity") <= 51')], "test_inbox"),
    ("a site may be 81 characters", [("SITE_MAX = 80", "SITE_MAX = 81")], "test_site"),
    ("plain http passes", [('value.startswith("https://")', 'value.startswith("http")')], "test_site"),
    ("a query is not named", [('if "?" in value or "#" in value:', 'if "#" in value:')], "test_site"),
    ("a user name is not named", [('if "@" in authority:', "if False:")], "test_site"),
    ("an address passes", [("if labels[-1][0] in DIGITS:", "if False:")], "test_site"),
    ("only a decimal address is refused", [("if labels[-1][0] in DIGITS:", "if _only(labels[-1], DIGITS):")], "test_site"),
    ("a domain in capitals passes", [("if host != host.lower():", "if False:"),
                                     ('_only(label, LOWER + DIGITS + "-")', '_only(label, ALNUM + "-")')], "test_site"),
    ("a label of 64 characters passes", [("len(label) > 63", "len(label) > 64")], "test_site"),
    ("an empty label passes", [("    for label in labels:\n", "    for label in filter(None, labels):\n")], "test_site"),
    ("a label may end in -", [(' or label[-1] == "-"', "")], "test_site"),
    ("port 0443 passes", [(' and port[2][0] != "0"', "")], "test_site"),
    ("port 65536 passes", [("int(port[2]) < 65536", "int(port[2]) <= 65536")], "test_site"),
    ("a percent escape passes", [('ALNUM + "-._~/"', 'ALNUM + "-._~/%"')], "test_site"),
    ("a path may climb", [('part in ("", ".", "..")', 'part in ("", ".")')], "test_site"),
    ("an empty segment passes", [('part in ("", ".", "..")', 'part in (".", "..")')], "test_site"),
    ("a site may end in a file name", [('if not slash or value[-1] != "/":', "if not slash:")], "test_site"),
    ("a port hides a placeholder", [('.partition("/")[0].partition(":")[0]', '.partition("/")[0]')], "test_placeholder"),
    ("a real site is a placeholder", [('".test"', '"test"')], "test_placeholder"),
    ("an SSID may be 33 characters", [("SSID_MAX = 32", "SSID_MAX = 33")], "test_ssid"),
    ("an SSID may end in a space", [(' or value[-1] == " "', "")], "test_ssid"),
    ("only 40C3 is reserved", [('_only(low[:2], DIGITS) and low[2:4] == "c3"', 'low[:4] == "40c3"')], "test_ssid"),
    ("a reserved name in capitals passes", [("low = value.lower()", "low = value")], "test_ssid"),
    ("a reserved name passes inside another", [("any(name in low for", "any(low.startswith(name) for")], "test_ssid"),
    ("a challenge counts twice", [("if entry[\"id\"] in out:", "if False:")], "test_challenges"),
    ("101 points", [('".points") <= 100', '".points") <= 101')], "test_challenges"),
    ("the file's order is kept", [("for c in CHALLENGES if c in points]", "for c in points]"),
                                  ("    out = {}\n    for i, entry", "    from collections import OrderedDict\n"
                                   "    out = OrderedDict()\n    for i, entry")], "test_points_and_rules"),
    ("the caller's inbox is shared", [("{name: inbox[name] for name in INBOX}", "inbox")], "test_replace"),
    ("replace changes the original", [("        return Settings(data)\n", "        Settings(data)\n        for name in changes:\n"
                                       "            setattr(self, name, changes[name])\n        return Settings(data)\n")],
     "test_replace"),
    ("dump does not escape quotes", [(""".replace('"', '\\\\"')""", "")], "test_dump"),
    ("equality ignores the inbox", [("getattr(other, name) for name in TOP)",
                                     'getattr(other, name) for name in TOP if name != "inbox")')], "test_equality"),
    ("a message repeats the season", [('"only a-z, 0-9 and -")', '"not " + value)')], "test_season"),
    ("no memory reads as a bad file", [("            raise MemoryError\n", "            return None, (\"\", JSON)\n"),
                                       ("TWICE = object()", "JSON = \"not valid JSON, line 1\"\nTWICE = object()")], "test_no_memory"),
    ("no memory is an IndexError", [("        if not error.args:  # so MicroPython raises it when memory runs out\n            raise MemoryError\n", "")],
     "test_no_memory"),
    ("parse raises on a cut escape", [("c = self.s[self.i] if self.i < len(self.s) else 0\n            k =",
                                       "c = self.s[self.i]\n            k =")], "test_damaged_files"),
)


def run(source, tmp, interpreter, number):
    label, edits, must = MUTANTS[number]
    for old, new in edits:
        if source.count(old) != 1:
            return "pattern found %d times: %r" % (source.count(old), old)
        source = source.replace(old, new)
    app = os.path.join(tmp, "%d-%s" % (number, os.path.basename(interpreter)))
    os.mkdir(app)
    with open(os.path.join(app, "settings.py"), "w") as f:
        f.write(source)
    heap = ["-X", "heapsize=96M"] if "micropython" in os.path.basename(interpreter) else ["-B"]
    p = subprocess.run([interpreter] + heap + [os.path.join(HERE, "test_settings.py"), app],
                       capture_output=True, text=True, timeout=600)
    lines = (p.stdout + p.stderr).splitlines()
    if p.returncode != 1 or "FAIL " + must not in lines:
        return "not caught by " + must + "\n" + "\n".join(lines[-40:])
    return None


def main(interpreters):
    with open(SOURCE) as f:
        source = f.read()
    jobs = [(i, n) for i in interpreters for n in range(len(MUTANTS))]
    workers = int(os.environ.get("NIX_BUILD_CORES") or 0) or os.cpu_count()
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(lambda job: run(source, tmp, *job), jobs))
    caught = 0
    for (interpreter, n), problem in zip(jobs, results):
        caught += problem is None
        print("%s  %s: %s" % ("ok  " if problem is None else "FAIL", os.path.basename(interpreter), MUTANTS[n][0]))
        if problem:
            print(problem)
    print("mutants: %d caught of %d" % (caught, len(jobs)))
    return 0 if caught == len(jobs) and jobs else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
