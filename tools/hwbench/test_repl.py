# SPDX-License-Identifier: Apache-2.0
"""Tests for tools/hwbench/repl.py, against a fake badge on a pty."""

import os
import sys
import tempfile
import threading
import types
import unittest

import fakebadge
import repl
import serialmux


class BadgeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.link = os.path.join(tmp.name, "badge")
        self.log_path = os.path.join(tmp.name, "serial.jsonl")
        self.sock_path = os.path.join(tmp.name, "mux.sock")

        self.fake = fakebadge.FakeBadge(self.link)
        self.fake.start()
        self.addCleanup(self.fake.stop)

        mux = serialmux.Mux(self.link, self.log_path, self.sock_path)
        self.mux_thread = threading.Thread(target=mux.run, daemon=True)
        self.mux_thread.start()
        self.addCleanup(self._stop_mux, mux)

        self.badge = repl.Badge(self.sock_path, self.log_path)
        self.assertTrue(self.badge.wait_connected(2), "mux never connected")

    def _stop_mux(self, mux):
        try:
            serialmux.request(self.sock_path, {"op": "stop"}, timeout=2.0)
        except (OSError, ValueError):
            pass
        mux.stop()
        self.mux_thread.join(timeout=2.0)

    # -- tests ---------------------------------------------------------------

    def test_interrupt(self):
        self.assertTrue(self.badge.interrupt())

    def test_exec_print(self):
        out, err = self.badge.exec("print(6*7)")
        self.assertEqual(out, "42\n")
        self.assertEqual(err, "")

    def test_exec_error_and_run(self):
        out, err = self.badge.exec("1/0")
        self.assertEqual(out, "")
        self.assertIn("ZeroDivisionError", err)
        with self.assertRaises(repl.ReplError) as caught:
            self.badge.run("1/0")
        self.assertIn("ZeroDivisionError", caught.exception.stderr)

    def test_namespace_persists(self):
        self.assertEqual(self.badge.run("x = 5"), "")
        self.assertEqual(self.badge.run("print(x + 1)"), "6\n")

    def test_exec_long_program(self):
        # Over 600 bytes: exercises the 256-byte chunked write path.
        code = "\n".join(
            "# a comment line to pad the source past six hundred bytes %02d"
            % i
            for i in range(12)
        ) + "\ntotal = 0\nfor i in range(50):\n    total += i * 2\n" \
            "print(total)\n"
        self.assertGreater(len(code.encode("utf-8")), 600)
        self.assertEqual(self.badge.run(code), "2450\n")

    def test_find_and_expect(self):
        # Safe to mark after interrupt(): it returns only once the badge's
        # reply, newline included, and its prompt are flushed, so nothing
        # unflushed is left to merge with the emitted line.
        self.assertTrue(self.badge.interrupt())
        off = self.badge.mark("emit")
        self.fake.emit("ZenibaOS: hello world\r\n")
        line = self.badge.expect(r"hello (\w+)", 2, since=off)
        self.assertEqual(line, "ZenibaOS: hello world")
        found = self.badge.find_since(off, [r"hello", r"absent"])
        self.assertEqual(found, ["ZenibaOS: hello world", None])

    def test_stream_keeps_partial_prompt(self):
        self.assertTrue(self.badge.interrupt())
        text = self.badge.stream_since(0)
        self.assertTrue(text.endswith(">>> "), repr(text[-20:]))

    def test_reset_reboots(self):
        # fakebadge preloads `machine` into the exec namespace but does not
        # register it in sys.modules, so `import machine` would fail; on a
        # real badge machine is a builtin module. Bridge the gap here.
        machine = types.ModuleType("machine")
        machine.reset = self.fake.reboot
        self.addCleanup(lambda: sys.modules.pop("machine", None))
        sys.modules["machine"] = machine
        off = self.badge.mark("pre-reset")
        self.badge.reset()
        self.assertTrue(self.badge.wait_disconnected(3), "never disconnected")
        self.assertTrue(self.badge.wait_connected(5), "never reconnected")
        line = self.badge.expect(r"ZenibaOS: boot", 5, since=off)
        self.assertIn("ZenibaOS: boot", line)

    def test_exec_times_out_when_silent(self):
        self.fake.disconnect()
        with self.assertRaises((repl.ReplTimeout, OSError)):
            self.badge.exec("print(1)", timeout=1)


class FreshPromptTest(unittest.TestCase):
    def test_stale_prompt_without_newline(self):
        self.assertFalse(repl._fresh_prompt(">>> "))
        self.assertFalse(repl._fresh_prompt(""))
        self.assertFalse(repl._fresh_prompt("\r\n>>> x"))

    def test_reply_with_newline_before_prompt(self):
        self.assertTrue(repl._fresh_prompt("\r\n>>> "))
        self.assertTrue(
            repl._fresh_prompt("Traceback...\r\nKeyboardInterrupt: \r\n>>> "))
        self.assertTrue(repl._fresh_prompt(">>> \r\n>>> "))


if __name__ == "__main__":
    unittest.main()