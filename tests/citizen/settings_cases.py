# SPDX-License-Identifier: Apache-2.0
"""Cases for the citizen badge's settings reader. test_settings.py runs them
on CPython and vm_settings.py on the badge's pinned MicroPython."""

TOKEN = "AbCdEfGhIjKlMnOpQrStUvWxYz012345-_9876543210zYxWvUtSrQpOnMlKjIhG"  # 48 bytes
GOOD = {
    "Instagram": "https://www.instagram.com/pixel_40.c3/",
    "Email": "mailto:pixel@example.org",
    "GitHub": "https://github.com/pixel",
    "Signal": "https://signal.me/#eu/" + TOKEN,
    "Discord": "https://discord.gg/AbC123",
    "Telegram": "https://t.me/pixel",
    "Matrix": "https://matrix.to/#/@pixel:example.org",
}

ACCEPTED = {
    "Instagram": ["https://instagram.com/Pixel", "https://www.instagram.com/" + "a" * 30],
    "Email": ["mailto:a.b+c@mail.example.org", "mailto:o'b_c-d@xn--bcher-kva.example", "mailto:a%26b@example.org",
              "mailto:A@EXAMPLE.ORG"],
    "GitHub": ["https://github.com/a-b", "https://github.com/pixel/", "https://github.com/pixel_corp"],
    "Signal": ["https://signal.me/#p/+4915112345678"],
    "Discord": ["https://discord.com/invite/AbC", "https://discord.gg/tiny-computers",
                "https://discord.com/users/123456789012345678"],
    "Telegram": ["https://t.me/+AbC_1defGhIjKlM2", "https://t.me/joinchat/AbC_1defGhIjKlM2", "https://t.me/pix_1",
                 "https://t.me/+4915112345678"],
    "Matrix": ["https://matrix.to/#/%40pixel%3Aexample.org", "https://matrix.to/#/@pixel:example.org:8448",
               "https://matrix.to/#/@a.b_c=d-e/f:example.org", GOOD["Matrix"] + "?via=example.org&via=b.example:8448",
               GOOD["Matrix"] + "?action=chat"],
}

REFUSED = {
    "Instagram": ["https://instagram.com/", "https://instagram.com.example/pixel", "http://instagram.com/pixel",
                  "https://instagram.com/p/abc", "https://instagram.com/@pixel", "https://instagram.com/a..b",
                  "https://instagram.com/.a", "https://instagram.com/a.", "https://instagram.com/a-b",
                  "https://instagram.com/pixel?x=y", "https://instagram.com/" + "a" * 31] + [
                  "https://%s/%s%s" % (host, path, end)
                  for host in ("instagram.com", "www.instagram.com") for end in ("", "/")
                  for path in ("p", "Explore", "reel", "REELS", "stories", "accounts", "direct", "About",
                               "developer", "legal")],
    "Email": ["", "mailto:", "pixel@example.org", "MAILTO:a@example.org", "mailto:pixel", "mailto:@example.org",
              "mailto:a@", "mailto:a@b@c.org", "mailto:a@example.org?subject=x", "mailto:a?@example.org",
              "mailto:a@b..c", "mailto:a@example.org,b", "mailto:.@-", "mailto:.@example.org",
              "mailto:.a@example.org", "mailto:a.@example.org", "mailto:a..b@example.org", "mailto:a@-",
              "mailto:a@-b.org", "mailto:a@b-.org", "mailto:a@example", "mailto:a@example.org.", "mailto:a@.org",
              "mailto:a@example.123", "mailto:a@exa_mple.org", "mailto:a%ZZ@example.org", "mailto:a%4@example.org",
              "mailto:a%@example.org", "mailto:a%20b@example.org", "mailto:a%40b@example.org",
              "mailto:a@example%2Eorg", "mailto:" + "a" * 65 + "@example.org", "mailto:a@" + "b" * 64 + ".org"],
    "GitHub": ["https://github.com/", "https://github.com//", "http://github.com/pixel",
               "https://github.com/pixel/repo", "https://github.com.example/pixel", "https://gist.github.com/pixel",
               "https://github.com/pixel?tab=x", "https://github.com/-", "https://github.com/-pixel",
               "https://github.com/pixel-", "https://github.com/" + "a" * 40, "https://github.com/%70ixel"],
    "Signal": ["https://signal.me/", "https://signal.me/#", "https://signal.group/#abc", "http://signal.me/#p/+491511234567",
               "https://signal.me/#%ZZ", "https://signal.me/#eu/", "https://signal.me/#eu/%ZZ",
               "https://signal.me/#eu/" + TOKEN[1:], "https://signal.me/#eu/" + TOKEN + "A",
               "https://signal.me/#eu/" + TOKEN[1:] + "!", "https://signal.me/#xx/" + TOKEN,
               "https://signal.me/#p/", "https://signal.me/#p/+", "https://signal.me/#p/4915112345678",
               "https://signal.me/#p/+0915112345", "https://signal.me/#p/+49x", "https://signal.me/#p/+123456"],
    "Discord": ["https://discord.gg/", "https://discord.gg/-", "https://discord.gg/-a", "https://discord.gg/a%ZZ",
                "https://discord.gg/a?b", "https://discord.com/users/", "https://discord.com/users/pixel",
                "https://discord.com/users/1", "https://discord.com/channels/1/2", "https://discord.gg/a/b",
                "pixel#1234"],
    "Telegram": ["https://t.me/", "http://t.me/pixel", "https://t.me//x", "https://t.me/?x", "@pixel",
                 "https://t.me/+", "https://t.me/!", "https://t.me/%ZZ", "https://t.me/abc", "https://t.me/_pixel",
                 "https://t.me/pixel_", "https://t.me/pi__xel", "https://t.me/1pixel", "https://t.me/pixel/1",
                 "https://t.me/+123", "https://t.me/joinchat/", "https://t.me/+AbC%ZZdefGhIjKlM2"],
    "Matrix": ["https://matrix.to/#/#room:example.org", "https://matrix.to/#/@pixel", "https://matrix.to/#/@:example.org",
               "https://matrix.to/#/@pixel:", "https://matrix.to/@a:b.c", "https://matrix.to/#/@pixel:!",
               "https://matrix.to/#/@pixel:-", "https://matrix.to/#/@pixel:example.org:",
               "https://matrix.to/#/@pixel:example.org:0", "https://matrix.to/#/@pixel:example.org:99999",
               "https://matrix.to/#/@pixel:example.org:x", "https://matrix.to/#/@!:example.org",
               "https://matrix.to/#/@pixel%ZZ:example.org", "https://matrix.to/#/%4", GOOD["Matrix"] + "/$event",
               GOOD["Matrix"] + "?", GOOD["Matrix"] + "?via=", GOOD["Matrix"] + "?via=!", GOOD["Matrix"] + "?x=y",
               "https://matrix.to/#/@" + "a" * 250 + ":example.org"],
}

# Files that show one Email entry if a reader forgives the mistake in them.
_ITEM = '{"service": "Email", "enabled": true, "payload": "mailto:pixel@example.org"}'
_FILE = '{"name": "PIXEL", "contacts": [' + _ITEM + "]}"
BAD_JSON = [s.encode() for s in (
    _FILE.replace("}]", "},]"), _FILE.replace("]}", "],}"), _FILE.replace("[{", "[,{"), _FILE.replace("}]", ",}]"),
    _FILE.replace('"PIXEL",', '"PIXEL"'), _FILE.replace('"name":', '"name"'), _FILE.replace('"name":', '"name"::'),
    _FILE.replace('"PIXEL",', '"PIXEL",,'), _FILE.replace("[{", "[{} {"), _FILE.replace("true", "true true"),
    _FILE.replace("true", "false, \"enabled\": true"), _FILE.replace("true", "True"), _FILE + "]", _FILE + " x",
    _FILE + _FILE, _FILE + "\0", _FILE[:-1], _FILE[:-2], _FILE.replace('"PIXEL"', "'PIXEL'"),
    _FILE.replace('"PIXEL"', '"PIX\nEL"'), _FILE.replace('"PIXEL"', '"PIX\\qEL"'), _FILE.replace('"PIXEL"', '"\\u12"'),
    _FILE.replace('"PIXEL"', '"\\u12x4"'), _FILE.replace('"PIXEL"', '"\\ud83d"'), _FILE.replace('"PIXEL"', '"\\ude00"'),
    _FILE.replace('"PIXEL"', '"\\ud83d\\u0041"'), _FILE.replace('"PIXEL"', '"PIXEL", "x": 01'),
    _FILE.replace('"PIXEL"', '"PIXEL", "x": +1'), _FILE.replace('"PIXEL"', '"PIXEL", "x": 1.'),
    _FILE.replace('"PIXEL"', '"PIXEL", "x": .5'), _FILE.replace('"PIXEL"', '"PIXEL", "x": 1e'),
    _FILE.replace('"PIXEL"', '"PIXEL", "x": -'), _FILE.replace('"PIXEL"', '"PIXEL", "x": NaN'),
    _FILE.replace('"PIXEL"', '"PIXEL", 1: 2'), _FILE.replace('"PIXEL"', '"PIXEL", "x": ' + "[" * 60 + "]" * 60),
    _FILE + " // note", "/* note */" + _FILE, "", " ", "{", "null x", "﻿﻿" + _FILE,
)] + [_FILE.encode().replace(b"PIXEL", bad) for bad in (b"\xff", b"\xc1\x90", b"\xed\xa0\x80", b"\xe2\x82")]


def run(settings, check):
    """check(condition, what) is called for every case."""
    def shown(raw):
        cfg, reason = settings.parse(raw)
        return reason if cfg is None else cfg.contacts

    def file(service, payload):
        # Every character escaped, so the case also reads the escapes.
        text = "".join("\\u%04x" % ord(c) for c in payload)
        return ('{"name": "PIXEL", "contacts": [{"service": "%s", "enabled": true, "payload": "%s"}]}'
                % (service, text)).encode()

    check(shown(_FILE.encode()) == [("Email", GOOD["Email"])], "the correct file shows its entry")
    for raw in BAD_JSON:
        check(shown(raw) == settings.BAD_FILE, "refused %r" % raw)
    for service in settings.SERVICES:
        for payload in ACCEPTED[service] + [GOOD[service]]:
            check(shown(file(service, payload)) == [(service, payload)], "accepted %s" % payload)
        good = GOOD[service]
        for payload in REFUSED[service] + [" " + good, good + "\n", good + " x", good + "é", good + "\0"]:
            check(shown(file(service, payload)) == [], "refused %r" % payload)
    raw = b' \t\r\n{"name":"\\"\\\\\\/Zo\\u00eb \xc3\xab\\ud83d\\ude00","x":[-0,1.5E+3,2e-1,{},[],null,false],"motion":true}\n'
    cfg, _ = settings.parse(raw)
    check(cfg is not None and cfg.name == '"\\/Zoë ë\U0001f600' and cfg.motion is True, "all of JSON is read")
