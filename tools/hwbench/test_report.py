# SPDX-License-Identifier: Apache-2.0
"""Tests for report.render."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from evidence import Session
from report import render


class RenderTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.session = Session.create(
            self.root / "bench-run-01",
            info={
                "board": {"model": "Tufty2350", "rev": "B"},
                "images": {"boot": {"sha256": "aa" * 32},
                           "apps": {"sha256": "bb" * 32}},
                "repo_commit": "abc1234",
                "repo_dirty": True,
            },
        )
        src = self.root / "console.log"
        src.write_text("hello\n")
        self.att = self.session.attach(src)
        self.session.record(
            "H1.01", phase="Phase 1: identify", title="Identify | the board",
            kind="manual", verdict="pass",
            observed="line one\nline two", gates=["gate1", "gate2"],
        )
        self.session.record(
            "H1.02", phase="Phase 1: identify", title="Check flash",
            kind="auto", verdict="fail",
            observed="mismatch",
            checks=[{"ok": True, "name": "size", "detail": "4 MiB"},
                    {"ok": False, "name": "sha", "detail": "differs"}],
            data={"expected": "aa" * 32, "got": "cc" * 32},
            attachments=[self.att],
        )
        self.session.record(
            "H1.01", phase="Phase 1: identify", title="Identify | the board",
            kind="manual", verdict="skip", observed="operator skipped",
        )
        self.session.record(
            "H2.01", phase="Phase 2: boot", title="Boot info",
            kind="auto", verdict="info", observed="banner\nseen",
        )
        self.text = render(self.session)

    def tearDown(self):
        self._tmp.cleanup()

    def line(self, prefix):
        for line in self.text.splitlines():
            if line.startswith(prefix):
                return line
        raise AssertionError(f"no line starting with {prefix!r} in:\n{self.text}")

    def test_header_and_identity(self):
        self.assertIn("# Hardware bench session bench-run-01", self.text)
        self.assertIn("| Created | " + self.session.info["created"] + " |", self.text)
        self.assertIn("| Repository commit | abc1234 (dirty tree) |", self.text)
        self.assertIn("| Board | model=Tufty2350, rev=B |", self.text)
        expected = "<br>".join(f"{name} {image['sha256']}"
                               for name, image in self.session.info["images"].items())
        self.assertIn(f"| Images | {expected} |", self.text)

    def test_summary_counts_latest_only(self):
        # Latest records: H1.01 skip, H1.02 fail, H2.01 info.
        self.assertIn("3 steps recorded: 0 passed, 1 failed, 1 skipped, 1 informational.",
                      self.text)

    def test_phase_sections_in_order(self):
        first = self.text.index("## Phase 1: identify")
        second = self.text.index("## Phase 2: boot")
        self.assertLess(first, second)
        # Repeated step appears once, with its latest record.
        self.assertEqual(self.text.count("operator skipped"), 1)
        self.assertEqual(self.text.count("| H1.01 |"), 1)

    def test_earlier_attempts_are_shown(self):
        self.assertIn("- `H1.01` attempt 1, PASS: line one<br>line two", self.text)
        self.session.record("H1.02", phase="Phase 1: identify", title="Check flash", kind="auto", verdict="pass")
        text = render(self.session)
        self.assertIn("| H1.02 | Check flash | PASS (earlier: FAIL) |", text)
        self.assertIn("- `H1.02` attempt 1, FAIL: mismatch sha: differs", text)

    def test_verdicts_upper_case_and_escaping(self):
        self.assertIn("| H1.01 | Identify \\| the board | SKIP (earlier: PASS) | operator skipped |  |",
                      self.text)
        self.assertIn("| H1.02 | Check flash | FAIL | mismatch |  |", self.text)
        self.assertIn("| H2.01 | Boot info | INFO | banner<br>seen |  |", self.text)
        self.assertIn("Identify \\| the board", self.text)
        # The escaped pipe stays escaped in the rendered row.
        row = self.line("| H1.01 |")
        self.assertIn("Identify \\| the board", row)

    def test_check_bullets(self):
        self.assertIn("- `H1.02` checks: `ok size: 4 MiB`; `MISS sha: differs`",
                      self.text)

    def test_data_block(self):
        self.assertIn("`H1.02` data:", self.text)
        self.assertIn("```json", self.text)
        payload = {"expected": "aa" * 32, "got": "cc" * 32}
        self.assertIn(json.dumps(payload, indent=2, sort_keys=True), self.text)

    def test_attachments(self):
        digest = hashlib.sha256(b"hello\n").hexdigest()
        self.assertIn(f"- `console.log` ({digest}, 6 bytes) - H1.02", self.text)

    def test_board_not_identified_and_clean_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Session.create(Path(tmp) / "s", info={
                "repo_commit": "deadbee", "repo_dirty": False})
            text = render(session)
            self.assertIn("| Board | not identified |", text)
            self.assertIn("| Repository commit | deadbee |", text)
            self.assertIn("0 steps recorded: 0 passed, 0 failed, 0 skipped, 0 informational.",
                          text)
            self.assertIn("## Attachments", text)


if __name__ == "__main__":
    unittest.main()