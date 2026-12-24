# SPDX-License-Identifier: Apache-2.0
"""Host tests for the CTF's settings schema (apps/ctf/settings.py).

They need no badge. The same file runs on CPython and on the MicroPython unix
port, from any directory. A directory given as an argument replaces apps/ctf:

  python3 tests/ctf/test_settings.py
  python3 -m unittest discover -s tests/ctf
  micropython -X heapsize=8m tests/ctf/test_settings.py
"""
import gc
import sys

_HERE = __file__.rsplit("/", 1)[0] if "/" in __file__ else "."
_ROOT = _HERE + "/../.."
_APP = sys.argv[1] if __name__ == "__main__" and len(sys.argv) > 1 else _ROOT + "/apps/ctf"

# Another app has a module of this name too.
_real = sys.modules.get("settings")
if _real is not None:
    del sys.modules["settings"]
sys.path.insert(0, _APP)
import settings  # noqa: E402

sys.path.pop(0)
del sys.modules["settings"]
if _real is not None:
    sys.modules["settings"] = _real

parse, dump = settings.parse, settings.dump
CPYTHON = sys.implementation.name == "cpython"

with open(_ROOT + "/docs/ctf-settings.example.json", "rb") as _f:
    EXAMPLE = _f.read()

FIELDS = ("version", "season", "mode", "site", "ssid", "channel", "maxPlayers", "inbox", "challenges")
IDS = ("lease", "cache", "route", "relay", "ranges", "zones")
BASE = {
    "version": "1", "season": '"hamburg-1"', "mode": '"offline"', "site": '"https://game.example/"',
    "ssid": '"ParcelDesk-7"', "channel": "1", "maxPlayers": "2",
    "inbox": '{"acceptMessages": true, "capacity": 50}', "challenges": '[{"id": "lease", "points": 10}]',
}

# Everything parse() may say. A result outside these lists could hold
# something from the file. The badge shows 26 characters a line.
PATHS = ("",) + FIELDS + ("inbox.acceptMessages", "inbox.capacity") + tuple(
    ["challenges[%d]%s" % (i, end) for i in range(6) for end in ("", ".id", ".points")])
JSON = "not valid JSON, line "
REASONS = (
    "larger than 2048 bytes", "not valid UTF-8", "nested too deep", "must be an object", "is missing",
    "unknown field", "given twice", "must be text", "must be a whole number", "must be 1",
    "must be 1 to 24 characters", "only a-z, 0-9 and -", "must not start with -", "unknown mode",
    "printable ASCII, no spaces", "longer than 80 characters", "must start with https://", "no ? or # allowed",
    "no user name allowed", "no IP address allowed", "port is not valid", "domain is not valid",
    "needs a full domain name", "path is not valid", "must end with /", "no empty, . or .. segment",
    "domain needs lower case", "printable ASCII only", "must be 1 to 32 characters", "no space at either end", "reserved network name",
    "must be 1, 5, 9 or 13", "must be 1 or 2", "must be true or false", "must be 1 to 50", "must be a list",
    "must have 1 to 6 entries", "unknown challenge", "listed twice", "must be 1 to 100",
)
SEEN = set()  # the reasons that a test has produced


def doc(drop=None, extra="", **fields):
    """The bytes of a file, from the JSON text of its fields."""
    parts = ['"%s": %s' % (name, fields.get(name, BASE[name])) for name in FIELDS if name != drop]
    return ("{" + ", ".join(parts) + extra + "}").encode()


def text(value):
    return '"' + value + '"'


def accepts(raw):
    got, error = parse(raw)
    assert error is None, (error, raw)
    raw = dump(got)
    assert len(raw) <= 2048
    again, error = parse(raw)
    assert error is None and again == got and dump(again) == raw, raw
    return got


def allowed(error, raw):
    """Whether an error is one of the fixed texts."""
    field, reason = error
    if reason.startswith(JSON):
        line = reason[len(JSON):]
        return field == "" and line == str(int(line)) and 1 <= int(line) <= raw.count(b"\n") + 1
    return field in PATHS and reason in REASONS


def refuses(raw, field, reason):
    got = parse(raw)
    assert got == (None, (field, reason)), (got, field, reason, raw)
    assert allowed(got[1], raw), got
    SEEN.add(JSON if reason.startswith(JSON) else reason)


def raises(call, field, reason):
    try:
        call()
    except ValueError as error:
        assert error.args == ((field, reason),), (error.args, field, reason)
        return
    assert False, "no ValueError"


def test_the_example():
    s = accepts(EXAMPLE)
    assert (s.version, s.season, s.mode, s.site) == (1, "hamburg-1", "offline", "https://game.example/")
    assert (s.ssid, s.channel, s.maxPlayers) == ("ParcelDesk-7", 9, 2)
    assert s.inbox == {"acceptMessages": True, "capacity": 50}
    assert s.inbox["acceptMessages"] is True
    assert s.rules() == [["lease", 10], ["cache", 10], ["route", 10], ["relay", 30], ["ranges", 30], ["zones", 30]]
    assert s.challenges == [{"id": i, "points": p} for i, p in s.rules()]
    assert s.placeholder is True


def test_the_example_files():
    # The files that docs/ctf-rehearsal.md and ctf-drive use. A round that is
    # missing from one of them is an error, though parse() would accept it.
    for name, mode in (("ctf-settings", "offline"), ("ctf-hotspot", "hotspot"), ("ctf-phone", "phone")):
        with open(_ROOT + "/docs/" + name + ".example.json", "rb") as f:
            s = accepts(f.read())
        assert s.mode == mode, name
        assert tuple(c["id"] for c in s.challenges) == IDS, name
        assert s.placeholder, name  # the site is no real address


def test_messages_fit_the_screen():
    for line in PATHS + REASONS + (JSON + "2049",):
        assert len(line) <= 26 and all(" " <= c <= "~" for c in line), line


def test_size():
    raw = doc()
    accepts(raw + b" " * (2048 - len(raw)))
    refuses(raw + b" " * (2049 - len(raw)), "", "larger than 2048 bytes")
    accepts(b"\xef\xbb\xbf" + raw + b" " * (2045 - len(raw)))
    refuses(b"\xef\xbb\xbf" + raw + b" " * (2046 - len(raw)), "", "larger than 2048 bytes")
    # The size comes before anything else in the file.
    refuses(b"\xff" * 2049, "", "larger than 2048 bytes")
    refuses(b"[" * 5000, "", "larger than 2048 bytes")


def test_byte_order_mark():
    bom = b"\xef\xbb\xbf"
    accepts(bom + EXAMPLE)
    for raw in (bom + bom + EXAMPLE, b" " + bom + EXAMPLE, bom):
        refuses(raw, "", JSON + "1")
    refuses(EXAMPLE + bom, "", JSON + "19")
    refuses(bom[:2] + EXAMPLE, "", "not valid UTF-8")
    refuses(doc(ssid=text("A" + str(bom, "utf-8") + "B")), "ssid", "printable ASCII only")


def test_utf8():
    for good in (b"\xc2\x80", b"\xdf\xbf", b"\xe0\xa0\x80", b"\xed\x9f\xbf", b"\xee\x80\x80", b"\xef\xbf\xbf",
                 b"\xf0\x90\x80\x80", b"\xf4\x8f\xbf\xbf"):
        refuses(doc(ssid='"@"').replace(b"@", good), "ssid", "printable ASCII only")
    for bad in (b"\x80", b"\xbf", b"\xc0\x80", b"\xc1\xbf", b"\xc2", b"\xc2\x7f", b"\xc2\xc0", b"\xe0\x9f\xbf",
                b"\xe1\x80", b"\xe1\x80\x7f", b"\xed\xa0\x80", b"\xed\xbf\xbf", b"\xf0\x8f\xbf\xbf", b"\xf1\x80\x80",
                b"\xf4\x90\x80\x80", b"\xf5\x80\x80\x80", b"\xfe", b"\xff"):
        refuses(doc(ssid='"@"').replace(b"@", bad), "", "not valid UTF-8")
        refuses(doc() + bad, "", "not valid UTF-8")
    refuses(b"\xff\xfe{\x00}\x00", "", "not valid UTF-8")


def test_utf8_like_cpython():
    if not CPYTHON:
        return
    edge = (0x00, 0x7F, 0x80, 0x8F, 0x90, 0x9F, 0xA0, 0xBF, 0xC0, 0xFF)
    for a in range(256):
        for b in edge:
            for c in edge:
                for d in edge:
                    for raw in (bytes([a, b, c, d]), bytes([a, b, c]), bytes([a, b])):
                        try:
                            raw.decode("utf-8")
                            good = True
                        except UnicodeDecodeError:
                            good = False
                        assert settings._utf8(raw) is good, raw


def test_json_accepted():
    accepts(b" \t\r\n" + doc().replace(b" ", b"\r\n\t ") + b"\n\n")
    accepts(doc().replace(b" ", b""))
    # An escape in a name or a value is the character it stands for.
    s = accepts(doc(ssid=text("\\u0041\\/\\\\\\\"b")).replace(b'"season"', b'"\\u0073eason"'))
    assert s.ssid == 'A/\\"b'
    for escape in ("\\b", "\\f", "\\n", "\\r", "\\t", "\\u0000", "\\u001F", "\\u00e9", "\\ud83d\\uDE00", "\\uFFFF"):
        refuses(doc(ssid=text("A" + escape + "B")), "ssid", "printable ASCII only")


def test_json_refused():
    good = doc()
    for raw in (b"", b" ", b"{", b"}", b"\x00", b"\x00" * 64, b"nul", b"'a'", b"NaN", b"Infinity",
                b"+1", b".5", b"{1: 2}", b"{,}", b"[,]", b"[1,]", b"[1 2]", b'{"a" 1}', b'{"a": 1,}', b'{"a": 1 "b": 2}',
                b'{"a":: 1}', b'"a', b'"\t"', b'"\\', b'"\\"', b'"\\x41"', b'"\\u12"', b'"\\u12g4"', b'"\\u"', b'"\\U0041"',
                b'"\\ud800"', b'"\\udc00"', b'"\\ud800\\u0041"', b'"\\ud800\\ud800"', b'"\\ud800x"', b"// c",
                good + b"}", good + b",", good + b"x", good + b"\x00", good + good, good[:-1], good.replace(b",", b"", 1),
                good.replace(b",", b",,", 1), good.replace(b":", b" ", 1), good.replace(b"true", b"True"),
                good.replace(b"true", b"tru"), good.replace(b"true", b"truee")):
        refuses(raw, "", JSON + "1")
    refuses(EXAMPLE.replace(b'"channel": 9,', b'"channel": 9'), "", JSON + "8")
    refuses(b"\n\n\n{]", "", JSON + "4")


def test_depth():
    # Root 0, then 1 to 4.
    refuses(doc(extra=', "x": [[[[]]]]'), "", "unknown field")
    refuses(doc(extra=', "x": [[[[1]]]]'), "", "nested too deep")
    refuses(doc(extra=', "x": {"x": {"x": {"x": {"x": 1}}}}'), "", "nested too deep")
    refuses(b"[" * 2048, "", "nested too deep")
    refuses(b'{"":' * 512, "", "nested too deep")


def test_whole_file():
    for raw in (b"null", b"[]", b"1", b'"x"', b"true", b"-"):
        refuses(raw, "", "must be an object")
    refuses(b"{}", "version", "is missing")


def test_required_fields():
    for name in FIELDS:
        refuses(doc(drop=name), name, "is missing")
    refuses(doc(inbox='{"capacity": 5}'), "inbox.acceptMessages", "is missing")
    refuses(doc(inbox='{"acceptMessages": true}'), "inbox.capacity", "is missing")
    refuses(doc(challenges='[{"id": "lease", "points": 1}, {"points": 1}]'), "challenges[1].id", "is missing")
    refuses(doc(challenges='[{"id": "lease"}]'), "challenges[0].points", "is missing")


def test_unknown_fields():
    refuses(doc(extra=', "secret": 1'), "", "unknown field")
    refuses(doc(extra=', "": 1'), "", "unknown field")
    refuses(doc(extra=', "Season": "x"'), "", "unknown field")
    refuses(doc(extra=', "secret": 1, "secret": 1'), "", "unknown field")
    refuses(doc(inbox='{"acceptMessages": true, "capacity": 5, "pin": 1}'), "inbox", "unknown field")
    refuses(doc(challenges='[{"id": "lease", "points": 1, "flag": "x"}]'), "challenges[0]", "unknown field")
    # A misspelled name is reported as the field that is missing.
    refuses(doc().replace(b"maxPlayers", b"maxplayers"), "maxPlayers", "is missing")


def test_fields_given_twice():
    for name in FIELDS:
        refuses(doc(extra=', "%s": %s' % (name, BASE[name])), name, "given twice")
    refuses(doc(extra=', "\\u0073eason": "x"'), "season", "given twice")
    refuses(doc(extra=', "season": "x", "season": "hamburg-1"'), "season", "given twice")
    refuses(doc(inbox='{"capacity": 5, "acceptMessages": true, "capacity": 5}'), "inbox.capacity", "given twice")
    refuses(doc(challenges='[{"id": "lease", "id": "lease", "points": 1}]'), "challenges[0].id", "given twice")


NOT_INTEGERS = ("1.0", "1.", "1e0", "1E0", "10e-1", "1e+0", "01", "00", "-0", "-01", "-", "--1", "1-", "1.5.6", "1e",
                "null", "true", "false", '"1"', '""', "[1]", "[]", "{}")


def integer(field, make, low, high, reason, inside=()):
    for n in (low, high) + tuple(inside):
        accepts(make(str(n)))
    for n in (low - 1, high + 1, -1, -low, 10 ** 9, 2 ** 31, 2 ** 32 + low, 2 ** 64 + low, 10 ** 300):
        refuses(make(str(n)), field, reason)
    for n in NOT_INTEGERS:
        refuses(make(n), field, "must be a whole number")


def test_version():
    integer("version", lambda n: doc(version=n), 1, 1, "must be 1")
    # A later version says so, whatever else it changed.
    refuses(b'{"version": 2, "event": {}}', "version", "must be 1")


def test_channel():
    integer("channel", lambda n: doc(channel=n), 1, 13, "must be 1, 5, 9 or 13", (5, 9))
    for n in (2, 3, 4, 6, 7, 8, 10, 11, 12):
        refuses(doc(channel=str(n)), "channel", "must be 1, 5, 9 or 13")


def test_players():
    integer("maxPlayers", lambda n: doc(maxPlayers=n), 1, 2, "must be 1 or 2")


def test_inbox():
    integer("inbox.capacity", lambda n: doc(inbox='{"acceptMessages": true, "capacity": %s}' % n), 1, 50,
            "must be 1 to 50", (2, 49))
    for word, value in (("true", True), ("false", False)):
        assert accepts(doc(inbox='{"acceptMessages": %s, "capacity": 1}' % word)).inbox["acceptMessages"] is value
    for word in ("0", "1", "null", '"true"', "[]", "{}"):
        refuses(doc(inbox='{"acceptMessages": %s, "capacity": 1}' % word), "inbox.acceptMessages",
                "must be true or false")
    for word in ("null", "true", "50", "[]", '"x"'):
        refuses(doc(inbox=word), "inbox", "must be an object")


def test_season():
    for season in ("a", "0", "hamburg-1", "a-", "a--b", "z9", "a" * 24):
        assert accepts(doc(season=text(season))).season == season
    for season in ("", "a" * 25):
        refuses(doc(season=text(season)), "season", "must be 1 to 24 characters")
    for season in ("Hamburg", "a b", "a_b", "a.b", "a/b", "../a", "\u00e9", " a", "a\\n", "`", "{"):
        refuses(doc(season=text(season)), "season", "only a-z, 0-9 and -")
    for season in ("-", "-a"):
        refuses(doc(season=text(season)), "season", "must not start with -")
    for value in ("null", "1", "true", "[]", "{}"):
        refuses(doc(season=value), "season", "must be text")


def test_mode():
    for mode in ("offline", "phone", "hotspot"):
        assert accepts(doc(mode=text(mode))).mode == mode
    for mode in ("", "Offline", "offline ", "off", "wifi"):
        refuses(doc(mode=text(mode)), "mode", "unknown mode")
    for value in ("null", "1", "true", '["phone"]', "{}"):
        refuses(doc(mode=value), "mode", "must be text")


L63 = "a" * 63

GOOD_SITES = (
    "https://a.b/", "https://game.example.org/", "https://a-0.b-0/", "https://a-b.c--d.e/",
    "https://xn--bcher-kva.example/", "https://1.2.3.4.org/", "https://1a.2b.c/", "https://0x7f.1.a/", "https://a.x0/", "https://a.z/",
    "https://0-9.a9/",
    "https://a.b:1/", "https://a.b:443/", "https://a.b:65535/", "https://a.b/ctf/", "https://a.b/A-z_0.9~/x/",
    "https://a.b/.../", "https://a.b/.x/", "https://a.b/..x/y../", "https://a.b/~me/",
    "https://" + L63 + ".ab/", "https://a." + L63 + "/", "https://a.b/" + "x" * 67 + "/",
)

BAD_SITES = (
    ("must start with https://", ("", "/", "http://a.b/", "HTTPS://a.b/", "https:/a.b/", "https:a.b/", "//a.b/", "a.b",
                                  "http://xa.b/", "ftp://a.b/", "javascript:alert(1)//", "data:text/html,x", "file:///a.b/",
                                  "xhttps://a.b/")),
    ("printable ASCII, no spaces", (" https://a.b/", "https://a.b/ ", "https://a b.c/", "https://a.b/\\n", "https://a.b/\\t/",
                                    "https://a.b/\\u0000/", "https://a.b/\\u007f/", "https://\u0430.b/",
                                    "https://a\u3002b/", "https://a.b/\u00e9/")),
    ("longer than 80 characters", ("https://a.b/" + "x" * 68 + "/", "https://" + "a." * 200 + "b/")),
    ("no ? or # allowed", ("https://a.b/?", "https://a.b/?x=/", "https://a.b/#", "https://a.b/#x/", "https://a.b?/",
                           "https://a.b#/", "https://a.b#@c.d/", "https://a.b/x?y@z/")),
    ("no user name allowed", ("https://u@a.b/", "https://u:p@a.b/", "https://@a.b/", "https://a.b:443@c.d/",
                              "https://a.b\\\\@c.d/")),
    ("no IP address allowed", ("https://127.0.0.1/", "https://127.0.0.1:443/", "https://127.1/", "https://2130706433/",
                               "https://0x7f000001/", "https://0x7f.0.0.0x1/", "https://0x7f.1/",
                               "https://0177.0.0.01/", "https://0/", "https://a.0x/", "https://a.b.5/", "https://a.0xff/",
                               "https://1.2.3.4.5/", "https://a.0b/", "https://a.9/",
                               "https://[::1]/", "https://[::ffff:127.0.0.1]:443/",
                               "https://[v1.a]/")),
    ("port is not valid", ("https://a.b:/", "https://a.b:0/", "https://a.b:65536/", "https://a.b:0443/", "https://a.b:+1/",
                           "https://a.b:-1/", "https://a.b:x/", "https://a.b:1:2/", "https://a.b:4_43/",
                           "https://a.b:" + "9" * 60 + "/")),
    ("domain is not valid", ("https://", "https:///", "https:///a.b/", "https://.a.b/", "https://a..b/", "https://a.b./",
                             "https://./", "https://-a.b/", "https://a-.b/", "https://a.-b/", "https://a.b-/",
                             "https://a_b.c/", "https://a%2eb.c/", "https://a.b\\\\c.d/", "https://a.b\\\\/", "https://a,b.c/",
                             "https://a.b;c/", "https://*.b/", "https://a!.b/", "https://" + L63 + "a.b/",
                             "https://a." + L63 + "a/")),
    ("domain needs lower case", ("https://A.b/", "https://a.B/", "https://GAME.EXAMPLE/", "https://a.b.Zz:443/",
                                 "https://0X7F000001/")),
    ("needs a full domain name", ("https://localhost/", "https://example/", "https://a/", "https://a:443/")),
    ("path is not valid", ("https://a.b/%2e%2e/", "https://a.b/%/", "https://a.b/a\\\\b/", "https://a.b/\\\\/", "https://a.b/a:b/",
                           "https://a.b/a@b/", "https://a.b/a+b/", "https://a.b/a&b/", "https://a.b/a;b/",
                           "https://a.b/\\\"/", "https://a.b/<x>/", "https://a.b/'/", "https://a.b/(/")),
    ("must end with /", ("https://a.b", "https://a.b:443", "https://a.b/x", "https://a.b/x/y", "https://a.b/..")),
    ("no empty, . or .. segment", ("https://a.b/../", "https://a.b/x/../", "https://a.b/../x/", "https://a.b/./",
                                "https://a.b/x/./y/", "https://a.b//", "https://a.b///", "https://a.b//x/", "https://a.b/x//",
                                "https://a.b/x//y/")),
)


def test_site():
    for site in GOOD_SITES:
        assert accepts(doc(site=text(site))).site == site
    for reason, sites in BAD_SITES:
        for site in sites:
            refuses(doc(site=text(site)), "site", reason)
    for value in ("null", "1", "true", "[]", "{}"):
        refuses(doc(site=value), "site", "must be text")


def test_placeholder():
    for host in ("game.example", "a.b.example", "a.invalid", "a.test", "a.localhost", "a.test:443"):
        assert accepts(doc(site=text("https://" + host + "/"))).placeholder is True, host
    for host in ("example.org", "example.com", "a.examples", "myexample.org", "game-example.org", "a.tests", "test.de",
                 "invalid.net", "localhost.net", "a.notatest"):
        assert accepts(doc(site=text("https://" + host + "/.example/"))).placeholder is False, host


def test_ssid():
    for ssid in ("A", "~", "ParcelDesk-7", "a b", "a" * 32, "40C", "C3", "4C3", "040C3", "x40C3", "40-C3", "40 C3", "4aC3",
                 "Free funk", "eduroa", "!#$%&'()*+,-./:;<=>?@[]^_`{|}"):
        assert accepts(doc(ssid=text(ssid))).ssid == ssid
    assert accepts(doc(ssid=text('\\"' * 16 + "\\\\" * 16))).ssid == '"' * 16 + "\\" * 16
    for ssid in ("", "a" * 33):
        refuses(doc(ssid=text(ssid)), "ssid", "must be 1 to 32 characters")
    for ssid in (" a", "a ", " ", "  ", " 40C3"):
        refuses(doc(ssid=text(ssid)), "ssid", "no space at either end")
    for ssid in ("a\\tb", "\u00e9", "\\u007f", "a\\u0000", "\\u001f"):
        refuses(doc(ssid=text(ssid)), "ssid", "printable ASCII only")
    for ssid in ("40C3", "40c3", "39C3-guest", "00c3x", "99C3", "eduroam", "EduRoam", "my-eduroam-2", "freifunk", "xFREIFUNKx",
                 "hamburg.freifunk.net", "spacenet", "SpaceNet", "a spacenet"):
        refuses(doc(ssid=text(ssid)), "ssid", "reserved network name")
    for value in ("null", "1", "true", "[]", "{}"):
        refuses(doc(ssid=value), "ssid", "must be text")


def entries(*pairs):
    return doc(challenges="[" + ", ".join(['{"id": "%s", "points": %s}' % p for p in pairs]) + "]")


def test_challenges():
    for id in IDS:
        s = accepts(entries((id, 7)))
        assert s.rules() == [[id, 7]] and s.points(id) == 7
    integer("challenges[1].points", lambda n: entries(("zones", 5), ("lease", n)), 1, 100, "must be 1 to 100", (2, 99))
    accepts(entries(*[(id, 1) for id in IDS]))
    for challenges in ("[]", "[1, 2, 3, 4, 5, 6, 7]"):
        refuses(doc(challenges=challenges), "challenges", "must have 1 to 6 entries")
    for value in ("null", "1", "true", '"lease"', "{}", '{"lease": 10}'):
        refuses(doc(challenges=value), "challenges", "must be a list")
    for value in ("null", "1", "true", '"lease"', "[]"):
        refuses(doc(challenges='[{"id": "lease", "points": 1}, %s]' % value), "challenges[1]", "must be an object")
    for id in ("", "Lease", "lease ", "leases", "dns"):
        refuses(entries(("cache", 1), ("lease", 1), (id, 1)), "challenges[2].id", "unknown challenge")
    for value in ("null", "1", "true", '["lease"]', "{}"):
        refuses(doc(challenges='[{"id": %s, "points": 1}]' % value), "challenges[0].id", "must be text")
    refuses(entries(("lease", 1), ("cache", 1), ("lease", 1)), "challenges[2].id", "listed twice")
    refuses(entries(*([(id, 1) for id in IDS[:5]] + [("lease", 1)])), "challenges[5].id", "listed twice")


def test_points_and_rules():
    s = accepts(entries(("zones", 30), ("cache", 5), ("lease", 10)))
    assert s.rules() == [["lease", 10], ["cache", 5], ["zones", 30]]
    assert (s.points("zones"), s.points("cache"), s.points("route"), s.points("x"), s.points(None)) == (30, 5, None, None, None)
    # The order in the file has no meaning, the points do.
    assert s == accepts(entries(("lease", 10), ("zones", 30), ("cache", 5)))
    assert s != accepts(entries(("lease", 10), ("zones", 31), ("cache", 5)))
    s.rules()[0][1] = 99
    assert s.points("lease") == 10


def test_first_problem():
    # A broken file, then the version, then the fields in the order of the table.
    refuses(doc(version="2", season="1") + b"x", "", JSON + "1")
    refuses(doc(version="2", season="1"), "version", "must be 1")
    for i in range(1, len(FIELDS)):
        refuses(doc(**{name: "null" for name in FIELDS[i:]}), FIELDS[i], {
            "season": "must be text", "mode": "must be text", "site": "must be text", "ssid": "must be text",
            "inbox": "must be an object", "challenges": "must be a list"}.get(FIELDS[i], "must be a whole number"))


def test_equality():
    s = accepts(EXAMPLE)
    assert s == accepts(EXAMPLE) and not s != accepts(EXAMPLE)
    for change in ({"season": "x"}, {"mode": "phone"}, {"site": "https://a.b/"}, {"ssid": "x"}, {"channel": 5},
                   {"maxPlayers": 1}, {"inbox": {"acceptMessages": False, "capacity": 50}},
                   {"inbox": {"acceptMessages": True, "capacity": 49}}, {"challenges": [{"id": "lease", "points": 10}]}):
        assert s != s.replace(**change), change
    assert s != None and s != 1 and s != dump(s)  # noqa: E711


def test_dump():
    s = accepts(EXAMPLE)
    assert dump(s).replace(b" ", b"") == EXAMPLE.replace(b" ", b"")
    assert dump(accepts(EXAMPLE.replace(b"\n", b"\r\n"))) == dump(s)
    # The largest settings there are.
    big = s.replace(season="a" * 24, mode="hotspot", site="https://a.b/" + "x" * 67 + "/", ssid='"\\' * 16, channel=13,
                    inbox={"acceptMessages": False, "capacity": 50},
                    challenges=[{"id": id, "points": 100} for id in IDS])
    assert len(dump(big)) < 1024
    assert accepts(dump(big)) == big


def test_replace():
    s = accepts(EXAMPLE)
    before = dump(s)
    assert s.replace() == s and s.replace() is not s
    inbox = {"acceptMessages": False, "capacity": 1}
    challenges = [{"id": "zones", "points": 1}, {"id": "lease", "points": 100}]
    t = s.replace(version=1, season="x", mode="phone", site="https://a.b/", ssid="y", channel=13, maxPlayers=1, inbox=inbox,
                  challenges=challenges)
    assert (t.season, t.mode, t.site, t.ssid, t.channel, t.maxPlayers) == ("x", "phone", "https://a.b/", "y", 13, 1)
    assert t.inbox == inbox and t.rules() == [["lease", 100], ["zones", 1]] and not t.placeholder
    assert accepts(dump(t)) == t
    # Neither shares a list or an object with the other or with the caller.
    after = dump(t)
    inbox["capacity"] = 9
    challenges[0]["points"] = 9
    del challenges[1]
    assert dump(t) == after
    u = s.replace(season="u")
    u.inbox["capacity"] = 9
    u.challenges[0]["points"] = 9
    u.challenges.pop()
    assert dump(s) == before
    lease = {"id": "lease", "points": 1}
    for change, field, reason in (
            ({"version": 2}, "version", "must be 1"), ({"version": True}, "version", "must be a whole number"),
            ({"season": "A"}, "season", "only a-z, 0-9 and -"), ({"mode": None}, "mode", "must be text"),
            ({"site": "http://a.b/"}, "site", "must start with https://"), ({"ssid": "40C3"}, "ssid", "reserved network name"),
            ({"ssid": b"x"}, "ssid", "must be text"), ({"channel": 5.0}, "channel", "must be a whole number"),
            ({"channel": 2}, "channel", "must be 1, 5, 9 or 13"), ({"maxPlayers": True}, "maxPlayers", "must be a whole number"),
            ({"inbox": {"capacity": 5}}, "inbox.acceptMessages", "is missing"),
            ({"inbox": {"acceptMessages": 1, "capacity": 5}}, "inbox.acceptMessages", "must be true or false"),
            ({"challenges": []}, "challenges", "must have 1 to 6 entries"),
            ({"challenges": [lease, lease]}, "challenges[1].id", "listed twice"),
            ({"challenges": [{"id": "lease", "points": 101}]}, "challenges[0].points", "must be 1 to 100"),
            ({"secret": 1}, "", "unknown field")):
        raises(lambda: s.replace(**change), field, reason)
        assert dump(s) == before


def rand(state):
    # xorshift32
    x = state[0]
    x ^= (x << 13) & 0xFFFFFFFF
    x ^= x >> 17
    x ^= (x << 5) & 0xFFFFFFFF
    state[0] = x
    return x


def mutants():
    """Damaged copies of the example, the same ones on every run."""
    raw = EXAMPLE
    for n in range(len(raw)):
        yield raw[:n]
        yield raw[n:]
        yield raw[:n] + raw[n + 1:]
        yield raw[:n] + raw[n:n + 1] + raw[n:]
        for bit in range(8):
            yield raw[:n] + bytes([raw[n] ^ (1 << bit)]) + raw[n + 1:]
    state = [0x40C3]
    pieces = (b'"', b"\\", b"{", b"}", b"[", b"]", b",", b":", b"0", b"-", b".", b"e", b"\\u", b"\\ud800", b"\xc3", b"\xff",
              b"\x00", b"\n", b"null", b"true", b'"id"', b'"season"', b"99999999999999999999")
    for _ in range(6000):
        out = bytearray(raw)
        for _ in range(1 + rand(state) % 4):
            at = rand(state) % len(out)
            kind = rand(state) % 4
            if kind == 0:
                out[at] = rand(state) & 0xFF
            elif kind == 3:
                out = out[:at + 1]
            else:
                end = at if kind == 1 else min(at + rand(state) % 40, len(out))
                out = out[:at] + bytearray(pieces[rand(state) % len(pieces)]) + out[end:]
        yield bytes(out)
    for _ in range(500):
        yield bytes([rand(state) & 0xFF for _ in range(rand(state) % 60)])


def test_damaged_files():
    count = good = 0
    for raw in mutants():
        count += 1
        got, error = parse(raw)
        if error is None:
            good += 1
            again, error = parse(dump(got))
            assert error is None and again == got, raw
        else:
            assert got is None and allowed(error, raw), (error, raw)
        if CPYTHON:
            compare(raw, got, error)
    assert count > 11000 and good > 100, (count, good)


def compare(raw, got, error):
    """Python's own reader must agree on what is JSON and on every value."""
    import json
    import re

    body = raw[3:] if raw[:3] == b"\xef\xbb\xbf" else raw

    def constant(name):
        raise ValueError(name)

    try:
        data = json.loads(body.decode("utf-8"), parse_constant=constant)
    except (ValueError, RecursionError):
        data = None
        valid = False
    else:
        valid = True
    if got is not None:
        assert valid, raw
        rules = {e["id"]: e["points"] for e in data.pop("challenges")}
        assert rules == dict(map(tuple, got.rules())), raw
        for name, value in data.items():
            assert getattr(got, name) == value and type(getattr(got, name)) is type(value), raw
    elif error[1].startswith(JSON):
        # Only half of a surrogate pair is JSON to Python and not here.
        assert not valid or re.search(rb"\\u[dD][89a-fA-F]", raw), (error, raw)
    elif error[1] == "not valid UTF-8":
        assert not valid, raw


def test_memory():
    # What one parse allocates, garbage included, on the 64-bit port. The
    # badge's words are half as wide.
    if CPYTHON:
        return
    raw = EXAMPLE + b" " * (2048 - len(EXAMPLE))
    parse(raw)
    gc.collect()
    gc.disable()
    before = gc.mem_alloc()
    got = parse(raw)
    used = gc.mem_alloc() - before
    gc.enable()
    print("parse allocates %d bytes" % used)
    assert got[1] is None and used < 32 * 1024, used


def test_no_memory():
    # MicroPython then raises an exception without its arguments. That says
    # nothing about the file.
    def short(field, reason):
        raise ValueError

    real, settings._refuse = settings._refuse, short
    try:
        for raw in (b"{", doc("site"), doc(channel="2")):
            try:
                parse(raw)
            except MemoryError:
                continue
            assert False, raw
        assert parse(EXAMPLE)[1] is None
    finally:
        settings._refuse = real


def test_file_size():
    with open(_APP + "/settings.py", "rb") as f:
        assert len(f.read()) < 64 * 1024


TESTS = [(name, value) for name, value in sorted(globals().items()) if name.startswith("test_")]


def test_every_reason():
    missing = [r for r in REASONS + (JSON,) if r not in SEEN]
    assert not missing, missing


TESTS.append(("test_every_reason", test_every_reason))  # after the others


def load_tests(loader, tests, pattern):
    import unittest
    return unittest.TestSuite([unittest.FunctionTestCase(f, description=name) for name, f in TESTS])


if __name__ == "__main__":
    failed = 0
    for name, test in TESTS:
        try:
            test()
            print("ok  ", name)
        except Exception as error:
            failed += 1
            print("FAIL", name)
            if hasattr(sys, "print_exception"):
                sys.print_exception(error)
            else:
                import traceback
                traceback.print_exc()
    print("%d tests, %d failed" % (len(TESTS), failed))
    sys.exit(1 if failed else 0)
