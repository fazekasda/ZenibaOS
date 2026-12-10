# SPDX-License-Identifier: Apache-2.0
"""Tests for evidence.Session."""

import hashlib
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from evidence import Session, SessionError


def make_session(tmp, **info):
    return Session.create(tmp / "session", info=info)


class CreateOpenTest(unittest.TestCase):
    def test_create_then_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = make_session(root, board={"model": "Tufty2350"})
            self.assertTrue((root / "session" / "session.json").exists())
            self.assertTrue((root / "session" / "attachments").is_dir())
            self.assertEqual(session.info["board"], {"model": "Tufty2350"})
            self.assertEqual(session.info["schema"], 1)
            self.assertRegex(session.info["created"],
                             r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
            again = Session.open(root / "session")
            self.assertEqual(again.info, session.info)

    def test_create_refuses_nonempty_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "session").mkdir()
            (root / "session" / "junk").write_text("x")
            with self.assertRaises(SessionError):
                Session.create(root / "session", info={})

    def test_open_refuses_group_or_world_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = make_session(root)
            os.chmod(root / "session", 0o755)
            with self.assertRaises(SessionError):
                Session.open(root / "session")
            self.assertEqual(session.path, root / "session")

    def test_open_refuses_missing_session_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "session").mkdir(mode=0o700)
            with self.assertRaises(SessionError):
                Session.open(root / "session")

    def test_created_dir_mode_is_0700(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_session(root)
            mode = stat.S_IMODE(os.stat(root / "session").st_mode)
            self.assertEqual(mode, 0o700)
            mode = stat.S_IMODE(os.stat(root / "session" / "attachments").st_mode)
            self.assertEqual(mode, 0o700)


class InfoTest(unittest.TestCase):
    def test_update_info_merges_and_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = make_session(root, board={"model": "Tufty2350"})
            session.update_info(commit="abc123", board={"model": "Other"})
            self.assertEqual(session.info["commit"], "abc123")
            self.assertEqual(session.info["board"], {"model": "Other"})
            self.assertEqual(session.info["schema"], 1)
            again = Session.open(root / "session")
            self.assertEqual(again.info["commit"], "abc123")
            self.assertEqual(again.info["created"], session.info["created"])


class RecordTest(unittest.TestCase):
    def test_record_steps_latest(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = make_session(Path(tmp))
            session.record("H1.01", phase="p1", title="first", kind="manual",
                           verdict="pass", observed="ok")
            session.record("H1.02", phase="p1", title="second", kind="auto",
                           verdict="fail")
            session.record("H1.01", phase="p1", title="first", kind="manual",
                           verdict="pass", observed="ok again")
            steps = session.steps()
            self.assertEqual(len(steps), 3)
            self.assertEqual([s["step"] for s in steps],
                             ["H1.01", "H1.02", "H1.01"])
            latest = session.latest()
            self.assertEqual(latest["H1.01"]["observed"], "ok again")
            self.assertEqual(latest["H1.02"]["verdict"], "fail")
            self.assertEqual(sorted(steps[0]), sorted([
                "step", "phase", "title", "kind", "verdict", "expected",
                "observed", "checks", "data", "attachments", "gates",
                "started", "finished", "recorded"]))
            # steps.jsonl exists and is one JSON object per line.
            path = Path(session.path) / "steps.jsonl"
            lines = path.read_text().splitlines()
            self.assertEqual(len(lines), 3)
            for line in lines:
                json.loads(line)

    def test_steps_empty_when_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = make_session(Path(tmp))
            self.assertEqual(session.steps(), [])
            self.assertEqual(session.latest(), {})

    def test_invalid_verdict_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = make_session(Path(tmp))
            with self.assertRaises(ValueError):
                session.record("H1.01", phase="p1", title="t", kind="auto",
                               verdict="maybe")


class AttachTest(unittest.TestCase):
    def test_attach_copies_and_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = make_session(root)
            src = root / "boot.log"
            src.write_text("hello\n")
            result = session.attach(src)
            self.assertEqual(result["name"], "boot.log")
            self.assertEqual(result["sha256"], hashlib.sha256(b"hello\n").hexdigest())
            self.assertEqual(result["bytes"], 6)
            copied = session.path / "attachments" / "boot.log"
            self.assertEqual(copied.read_text(), "hello\n")
            mode = stat.S_IMODE(os.stat(copied).st_mode)
            self.assertEqual(mode, 0o600)

    def test_attach_renames_on_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = make_session(root)
            src = root / "boot.log"
            src.write_text("one")
            first = session.attach(src)
            src.write_text("two")
            second = session.attach(src)
            third = session.attach(src, name="note.log")
            self.assertEqual(first["name"], "boot.log")
            self.assertEqual(second["name"], "boot-1.log")
            self.assertEqual(third["name"], "note.log")
            self.assertEqual((session.path / "attachments" / "boot-1.log").read_text(), "two")
            self.assertEqual(len(third["sha256"]), 64)

    def test_attach_extensionless_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = make_session(root)
            src = root / "README"
            src.write_text("x")
            session.attach(src)
            second = session.attach(src)
            self.assertEqual(second["name"], "README-1")


class RedactionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.session = make_session(self.root)
        self.session.set_redactions(["hunter2passphrase", "abc"])

    def tearDown(self):
        self._tmp.cleanup()

    def test_secret_in_observed_raises_and_nothing_written(self):
        self.session.record("H1.01", phase="p", title="t", kind="auto",
                           verdict="pass", observed="boot banner")
        with self.assertRaises(SessionError) as caught:
            self.session.record("H1.02", phase="p", title="t", kind="auto",
                               verdict="pass", observed="wifi key hunter2passphrase")
        self.assertNotIn("hunter2passphrase", str(caught.exception))
        steps = self.session.steps()
        self.assertEqual(len(steps), 1)

    def test_secret_in_nested_data_raises(self):
        with self.assertRaises(SessionError):
            self.session.record("H1.01", phase="p", title="t", kind="auto",
                               verdict="pass",
                               data={"wifi": {"psk": "hunter2passphrase"}})

    def test_secret_in_update_info_raises(self):
        with self.assertRaises(SessionError):
            self.session.update_info(password="hunter2passphrase")

    def test_secret_in_attached_file_raises(self):
        src = self.root / "dump.txt"
        src.write_text("token=hunter2passphrase")
        with self.assertRaises(SessionError):
            self.session.attach(src)
        self.assertEqual(list((self.session.path / "attachments").iterdir()), [])

    def test_short_secrets_ignored(self):
        # "abc" is shorter than 4 characters, so it must not redact.
        rec = self.session.record("H1.01", phase="p", title="t", kind="auto",
                                  verdict="pass", observed="the abc company")
        self.assertEqual(rec["observed"], "the abc company")


class StateTest(unittest.TestCase):
    def test_state_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = make_session(Path(tmp))
            self.assertEqual(session.get_state(), {})
            session.set_state({"phase": 2, "done": ["H1.01"]})
            state = session.get_state()
            self.assertEqual(state, {"phase": 2, "done": ["H1.01"]})
            mode = stat.S_IMODE(os.stat(session.path / "state.json").st_mode)
            self.assertEqual(mode, 0o600)


if __name__ == "__main__":
    unittest.main()