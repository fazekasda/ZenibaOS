# SPDX-License-Identifier: Apache-2.0
"""Tests for tools/hwbench/serialmux.py, using pseudo-terminals as devices."""

import base64
import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest

import serialmux


class SerialMuxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="serialmux-test-")
        self.log_path = os.path.join(self.tmp, "serial.jsonl")
        self.sock_path = os.path.join(self.tmp, "mux.sock")
        self.masters = []
        self.slaves = []
        self.thread = None

    def tearDown(self):
        if self.thread is not None:
            try:
                serialmux.request(self.sock_path, {"op": "stop"}, timeout=2.0)
            except (OSError, ValueError):
                pass
            self.thread.join(timeout=2.0)
            self.thread = None
        for fd in self.masters + self.slaves:
            try:
                os.close(fd)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- helpers -----------------------------------------------------------

    def new_pty(self):
        master, slave = os.openpty()
        self.masters.append(master)
        self.slaves.append(slave)
        return master, slave

    def start_mux(self, device, **kwargs):
        mux = serialmux.Mux(device, self.log_path, self.sock_path, **kwargs)
        self.thread = threading.Thread(target=mux.run, daemon=True)
        self.thread.start()

    def read_records(self):
        try:
            with open(self.log_path, "r", encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except FileNotFoundError:
            return []
        recs = []
        for line in lines:
            try:
                recs.append(json.loads(line))
            except ValueError:
                pass  # a record still being written
        return recs

    def wait_for(self, cond, timeout=2.0):
        deadline = time.monotonic() + timeout
        recs = []
        while time.monotonic() < deadline:
            recs = self.read_records()
            if cond(recs):
                return recs
            time.sleep(0.02)
        self.fail("condition not met within %.1fs; records: %r"
                  % (timeout, recs))

    def wait_open(self, path):
        self.wait_for(
            lambda rs: any(r["d"] == "ev" and r["s"] == "open %s" % path
                           for r in rs))

    def rx_records(self, recs):
        return [r for r in recs if r["d"] == "rx"]

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(2.0)
        sock.connect(self.sock_path)
        self.addCleanup(sock.close)
        return sock

    @staticmethod
    def recv_line(sock):
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise AssertionError("connection closed mid-reply")
            buf += chunk
        return json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))

    # -- tests ---------------------------------------------------------------

    def test_rx_lines(self):
        master, slave = self.new_pty()
        link = os.path.join(self.tmp, "ttyUSB0")
        os.symlink(os.ttyname(slave), link)
        self.start_mux(link)
        self.wait_open(link)
        os.write(master, b"a\r\nb\n")
        recs = self.wait_for(
            lambda rs: len(self.rx_records(rs)) == 2)
        rx = self.rx_records(recs)
        self.assertEqual([r["s"] for r in rx], ["a", "b"])
        for r in rx:
            self.assertFalse(r["p"])
            self.assertIsInstance(r["t"], float)
            self.assertIsInstance(r["m"], float)

    def test_partial_line_then_new_line(self):
        master, slave = self.new_pty()
        link = os.path.join(self.tmp, "ttyUSB0")
        os.symlink(os.ttyname(slave), link)
        self.start_mux(link)
        self.wait_open(link)
        os.write(master, b">>> ")
        recs = self.wait_for(
            lambda rs: any(r["d"] == "rx" and r["p"] for r in rs))
        partial = [r for r in self.rx_records(recs) if r["p"]][-1]
        self.assertEqual(partial["s"], ">>> ")
        os.write(master, b"x\n")
        recs = self.wait_for(
            lambda rs: len(self.rx_records(rs)) == 2)
        last = self.rx_records(recs)[-1]
        self.assertEqual(last["s"], "x")
        self.assertFalse(last["p"])

    def test_a_partial_line_before_a_close_is_logged(self):
        master, slave = self.new_pty()
        link = os.path.join(self.tmp, "ttyUSB0")
        os.symlink(os.ttyname(slave), link)
        self.start_mux(link, partial_ms=60000)
        self.wait_open(link)
        os.write(master, b"last words")
        deadline = time.monotonic() + 2.0
        while serialmux.request(self.sock_path, {"op": "status"})["rx_bytes"] < 10:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        os.unlink(link)
        self.masters.remove(master)
        os.close(master)
        recs = self.wait_for(lambda rs: any(r["d"] == "ev" and r["s"].startswith("close") for r in rs))
        kinds = [(r["d"], r["s"]) for r in recs if r["d"] == "rx" or r["s"].startswith("close")]
        self.assertEqual(kinds[0], ("rx", "last words"))
        self.assertTrue(kinds[1][1].startswith("close"))

    def test_a_secret_write_logs_its_placeholder(self):
        master, slave = self.new_pty()
        link = os.path.join(self.tmp, "ttyUSB0")
        os.symlink(os.ttyname(slave), link)
        self.start_mux(link)
        self.wait_open(link)
        reply = serialmux.request(self.sock_path, {"op": "write", "log": "[withheld]",
                                                   "data": base64.b64encode(b"hunter2\n").decode()})
        self.assertTrue(reply["ok"])
        recs = self.wait_for(lambda rs: any(r["d"] == "tx" for r in rs))
        self.assertEqual([r["s"] for r in recs if r["d"] == "tx"], ["[withheld]"])
        self.assertNotIn("hunter2", "".join(r["s"] for r in recs))

    def test_write_request(self):
        master, slave = self.new_pty()
        link = os.path.join(self.tmp, "ttyUSB0")
        os.symlink(os.ttyname(slave), link)
        self.start_mux(link)
        self.wait_open(link)
        payload = b"hello\n"
        reply = serialmux.request(self.sock_path, {
            "op": "write",
            "data": base64.b64encode(payload).decode("ascii")})
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["n"], len(payload))
        got = b""
        deadline = time.monotonic() + 2.0
        while len(got) < len(payload):
            self.assertLess(time.monotonic(), deadline, "port write stalled")
            got += os.read(master, len(payload) - len(got))
        self.assertEqual(got, payload)
        recs = self.wait_for(
            lambda rs: any(r["d"] == "tx" and r["s"] == "hello\n"
                           for r in rs))
        self.assertEqual([r["s"] for r in recs if r["d"] == "tx"], ["hello\n"])

    def test_mark_offset(self):
        master, slave = self.new_pty()
        link = os.path.join(self.tmp, "ttyUSB0")
        os.symlink(os.ttyname(slave), link)
        self.start_mux(link)
        self.wait_open(link)
        reply = serialmux.request(self.sock_path,
                                  {"op": "mark", "label": "before-flash"})
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["offset"], os.path.getsize(self.log_path))
        recs = self.read_records()
        self.assertEqual(recs[-1]["d"], "ev")
        self.assertEqual(recs[-1]["s"], "mark before-flash")

    def test_status(self):
        master, slave = self.new_pty()
        link = os.path.join(self.tmp, "ttyUSB0")
        os.symlink(os.ttyname(slave), link)
        self.start_mux(link)
        self.wait_open(link)
        reply = serialmux.request(self.sock_path, {"op": "status"})
        self.assertTrue(reply["ok"], reply)
        self.assertTrue(reply["connected"])
        self.assertEqual(reply["path"], link)
        self.assertEqual(reply["log"], self.log_path)
        self.assertGreaterEqual(reply["offset"], 0)

    def test_disconnect_and_reconnect(self):
        device = os.path.join(self.tmp, "tty*")
        master1, slave1 = self.new_pty()
        link1 = os.path.join(self.tmp, "ttyUSB0")
        os.symlink(os.ttyname(slave1), link1)
        self.start_mux(device)
        self.wait_open(link1)
        os.write(master1, b"booting\n")
        self.wait_for(lambda rs: any(
            r["d"] == "rx" and r["s"] == "booting" for r in rs))
        # Unplug: remove the symlink, the mux must notice and close.
        os.unlink(link1)
        self.wait_for(lambda rs: any(
            r["d"] == "ev" and r["s"].startswith("close") for r in rs))
        reply = serialmux.request(self.sock_path, {"op": "status"})
        self.assertFalse(reply["connected"])
        reply = serialmux.request(self.sock_path, {
            "op": "write", "data": ""})
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"], "not connected")
        # Plug back in under a new name the glob matches.
        master2, slave2 = self.new_pty()
        link2 = os.path.join(self.tmp, "ttyACM1")
        os.symlink(os.ttyname(slave2), link2)
        self.wait_for(lambda rs: any(
            r["d"] == "ev" and r["s"] == "open %s" % link2 for r in rs))
        os.write(master2, b"hello-again\n")
        self.wait_for(lambda rs: any(
            r["d"] == "rx" and r["s"] == "hello-again" for r in rs))

    def test_invalid_utf8(self):
        master, slave = self.new_pty()
        link = os.path.join(self.tmp, "ttyUSB0")
        os.symlink(os.ttyname(slave), link)
        self.start_mux(link)
        self.wait_open(link)
        os.write(master, b"\xff\n")
        recs = self.wait_for(lambda rs: any(
            r["d"] == "rx" and r["s"] == "\\xff" for r in rs))
        self.assertEqual(self.rx_records(recs)[0]["s"], "\\xff")
        # The mux keeps running.
        reply = serialmux.request(self.sock_path, {"op": "status"})
        self.assertTrue(reply["connected"])
        os.write(master, b"still-here\n")
        self.wait_for(lambda rs: any(
            r["d"] == "rx" and r["s"] == "still-here" for r in rs))

    def test_bad_json_keeps_connection(self):
        master, slave = self.new_pty()
        link = os.path.join(self.tmp, "ttyUSB0")
        os.symlink(os.ttyname(slave), link)
        self.start_mux(link)
        self.wait_open(link)
        sock = self.connect()
        sock.sendall(b"this is not json\n")
        reply = self.recv_line(sock)
        self.assertFalse(reply["ok"])
        self.assertIn("error", reply)
        sock.sendall(json.dumps({"op": "status"}).encode("utf-8") + b"\n")
        reply = self.recv_line(sock)
        self.assertTrue(reply["ok"], reply)

    def test_log_file_mode(self):
        master, slave = self.new_pty()
        link = os.path.join(self.tmp, "ttyUSB0")
        os.symlink(os.ttyname(slave), link)
        self.start_mux(link)
        self.wait_open(link)
        mode = os.stat(self.log_path).st_mode & 0o777
        self.assertEqual(mode, 0o600)


if __name__ == "__main__":
    unittest.main()