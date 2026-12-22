# SPDX-License-Identifier: Apache-2.0
"""The citizen badge's settings reader, with plain files as bytes."""
import contextlib
import importlib.util
import io
import json
import os
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
_spec = importlib.util.spec_from_file_location("citizen_settings", os.path.join(ROOT, "apps/citizen/settings.py"))
settings = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(settings)

GOOD = {
    "Email": "mailto:pixel@example.org",
    "GitHub": "https://github.com/pixel",
    "Signal": "https://signal.me/#eu/AbC-_123",
    "Discord": "https://discord.gg/AbC123",
    "Telegram": "https://t.me/pixel",
    "Matrix": "https://matrix.to/#/@pixel:example.org",
}


def entry(service, payload=None, enabled=True):
    return {"service": service, "enabled": enabled, "payload": GOOD.get(service) if payload is None else payload}


def parse(**fields):
    fields.setdefault("name", "PIXEL")
    return settings.parse(json.dumps(fields).encode())[0]


class File(unittest.TestCase):
    def test_example_file(self):
        with open(os.path.join(ROOT, "docs/40c3-badge.example.json"), "rb") as f:
            cfg, reason = settings.parse(f.read())
        self.assertIsNone(reason)
        self.assertEqual(cfg.name, "PIXEL")
        self.assertEqual(cfg.topics, ["ASK ME ABOUT ZENIBAOS", "I BUILD TINY COMPUTERS", "SHOW ME YOUR BADGE"])
        self.assertIs(cfg.motion, True)
        self.assertEqual(cfg.contacts, [])

    def test_missing_file(self):
        for error in (OSError(2, "secret"), ValueError("secret")):
            def read(name, error=error):
                self.assertEqual(name, "settings.json")
                raise error

            self.assertEqual(settings.load(read), (None, settings.NO_FILE))

    def test_bad_files(self):
        for raw in (b"", b"{", b"\xff\xfe{}", b"null", b"[]", b'"PIXEL"', b"\x00" * 64):
            self.assertEqual(settings.parse(raw), (None, settings.BAD_FILE), raw)

    def test_byte_order_mark_and_accents(self):
        cfg, _ = settings.parse(b"\xef\xbb\xbf" + '{"name": "Zoë"}'.encode())
        self.assertEqual(cfg.name, "Zoë")

    def test_name_is_required_and_kept_exactly(self):
        for name in (None, 7, "", "  ", "A\nB", "A\x7f", ["PIXEL"], True):
            self.assertEqual(settings.parse(json.dumps({"name": name}).encode()), (None, settings.NO_NAME), name)
        self.assertEqual(parse(name="A" * 200).name, "A" * 200)

    def test_nothing_is_printed(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            settings.parse(b'{"name": "SECRET"')
            parse(contacts=[entry("Email", "SECRET"), {"SECRET": 1}, "SECRET"], topics=[{"SECRET": 1}])
        self.assertEqual(out.getvalue(), "")


class Fields(unittest.TestCase):
    def test_topics(self):
        self.assertEqual(parse().topics, [])
        for bad in (None, "ASK ME", {"0": "ASK ME"}, 3):
            self.assertEqual(parse(topics=bad).topics, [])
        fits, long = "X" * 26, "X" * 27
        self.assertEqual(parse(topics=["ONE", 2, None, "", " ", "café", "A\nB", long, fits, "TWO"]).topics,
                         ["ONE", fits, "TWO"])

    def test_motion_needs_a_literal_true(self):
        self.assertIs(parse().motion, True)
        self.assertIs(parse(motion=True).motion, True)
        for off in (False, 1, "true", None):
            self.assertIs(parse(motion=off).motion, False)


class Contacts(unittest.TestCase):
    def test_all_six_in_file_order(self):
        order = ["Matrix", "Email", "Telegram", "GitHub", "Discord", "Signal"]
        self.assertEqual(parse(contacts=[entry(s) for s in order]).contacts, [(s, GOOD[s]) for s in order])

    def test_enabled_needs_a_literal_true(self):
        for value in (False, 1, "true", None, [True]):
            self.assertEqual(parse(contacts=[entry("Email", enabled=value)]).contacts, [], value)
        self.assertEqual(parse(contacts=[{"service": "Email", "payload": GOOD["Email"]}]).contacts, [])

    def test_malformed_entries_are_skipped(self):
        bad = [None, 1, "Email", [], {}, {"service": 5}, {"service": ["Email"]}, entry("email"),
               entry("Mastodon", "https://x.example"), entry("Matrix", 5), entry("Signal", ["x"])]
        self.assertEqual(parse(contacts=bad + [entry("GitHub")]).contacts, [("GitHub", GOOD["GitHub"])])
        for value in (None, {"service": "Email"}, "Email", 4):
            self.assertEqual(parse(contacts=value).contacts, [])

    def test_the_first_entry_of_a_service_decides(self):
        other = "mailto:other@example.org"
        self.assertEqual(parse(contacts=[entry("Email"), entry("Email", other)]).contacts,
                         [("Email", GOOD["Email"])])
        self.assertEqual(parse(contacts=[entry("Email", enabled=False), entry("Email", other)]).contacts, [])

    def test_payload_forms(self):
        accepted = {
            "Email": ["mailto:a.b+c@mail.example.org"],
            "GitHub": ["https://github.com/a-b", "https://github.com/pixel/"],
            "Signal": ["https://signal.me/#p/+4900000000"],
            "Discord": ["https://discord.com/invite/AbC", "https://discord.com/users/1234567890"],
            "Telegram": ["https://t.me/+AbC_1"],
            "Matrix": ["https://matrix.to/#/%40pixel%3Aexample.org", GOOD["Matrix"] + "?via=example.org"],
        }
        refused = {
            "Email": ["", "mailto:", "pixel@example.org", "mailto:pixel", "mailto:@example.org", "mailto:a@",
                      "mailto:a@b@c", "mailto:a@example.org?subject=x", "mailto:a?@example.org", "mailto:a@b..c",
                      "mailto:a@example.org,b"],
            "GitHub": ["https://github.com/", "http://github.com/pixel", "https://github.com/pixel/repo",
                       "https://github.com.example/pixel", "https://gist.github.com/pixel",
                       "https://github.com/pixel?tab=x"],
            "Signal": ["https://signal.me/", "https://signal.me/#", "https://signal.group/#abc", "http://signal.me/#p/1"],
            "Discord": ["https://discord.gg/", "https://discord.com/users/", "https://discord.com/users/pixel",
                        "https://discord.com/channels/1/2", "https://discord.gg/a/b", "pixel#1234"],
            "Telegram": ["https://t.me/", "http://t.me/pixel", "https://t.me//x", "https://t.me/?x", "@pixel"],
            "Matrix": ["https://matrix.to/#/#room:example.org", "https://matrix.to/#/@pixel",
                       "https://matrix.to/#/@:example.org", "https://matrix.to/#/@pixel:", "https://matrix.to/@a:b.c"],
        }
        for service in settings.SERVICES:
            for payload in accepted[service] + [GOOD[service]]:
                self.assertEqual(parse(contacts=[entry(service, payload)]).contacts, [(service, payload)])
            blanks = [" " + GOOD[service], GOOD[service] + "\n", GOOD[service] + " x", GOOD[service] + "é"]
            for payload in refused[service] + blanks:
                self.assertEqual(parse(contacts=[entry(service, payload)]).contacts, [], payload)
            wrong = [s for s in settings.SERVICES if s != service and settings.valid(s, GOOD[service])]
            self.assertEqual(wrong, [])


if __name__ == "__main__":
    unittest.main()
