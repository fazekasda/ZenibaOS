# SPDX-License-Identifier: Apache-2.0
"""REPL client for the hwbench validation bench.

Talks to a MicroPython badge through a running :mod:`serialmux`. It never
opens the serial port itself: it writes through the mux control socket
(``serialmux.request``) and reads what the badge printed from the mux's
JSON Lines log (see tools/hwbench/README.md, "Serial log format").

The client follows the friendly REPL and the raw REPL protocols closely
enough for the bench drivers: it can interrupt a running program, run code
through the raw REPL and capture its stdout and stderr separately, and
reset the badge.

Python 3 standard library only.
"""

import base64
import re
import time

import logparse
import serialmux

__all__ = ["ReplError", "ReplTimeout", "Badge"]

_PROMPT = ">>> "


def _fresh_prompt(text):
    """True when ``text`` (the stream since a mark) ends in a prompt the
    badge printed after that mark: a reply to CR or Ctrl-C always puts a
    newline before its prompt, while a stale prompt flushed late has none."""
    return text.endswith(_PROMPT) and "\n" in text


_RAW_READY = "raw REPL; CTRL-B to exit\n>"
_EXEC_CHUNK = 256
_POLL_FIND = 0.05
_POLL_STREAM = 0.02
_POLL_CONNECTION = 0.1


class ReplError(Exception):
    """The code raised an exception on the badge.

    ``.stdout`` and ``.stderr`` hold the raw REPL's captured outputs.
    """

    def __init__(self, message="", stdout="", stderr=""):
        super().__init__(message)
        self.stdout = stdout
        self.stderr = stderr


class ReplTimeout(Exception):
    """An expected answer did not arrive in time."""


def _left(deadline):
    """Seconds left until ``deadline``, never negative."""
    return max(0.0, deadline - time.monotonic())


def _raw_result_done(text):
    """Raw REPL result predicate for :meth:`Badge._wait_stream`.

    True once the stream holds ``"OK" ... "\\x04" ... "\\x04" ">"``.
    Raises :class:`ReplError` when the stream starts with anything else
    than "OK" (an error report instead of a result).
    """
    if len(text) >= 2 and not text.startswith("OK"):
        raise ReplError(text, stdout="", stderr=text)
    first = text.find("\x04", 2)
    if first < 0:
        return False
    second = text.find("\x04", first + 1)
    if second < 0:
        return False
    return text[second + 1 : second + 2] == ">"


class Badge:
    """Client of one mux session: writes go through the socket, reads
    come from the log."""

    def __init__(self, sock_path, log_path):
        self._sock = sock_path
        self._log = log_path

    # -- connection ----------------------------------------------------------

    def status(self):
        """The mux's status reply as a dict."""
        return serialmux.request(self._sock, {"op": "status"})

    def connected(self):
        """True when the mux has the serial port open."""
        try:
            return bool(self.status().get("connected"))
        except OSError:
            return False

    def wait_connected(self, timeout):
        """Poll until the port is open; return whether it happened."""
        return self._wait_connection(True, timeout)

    def wait_disconnected(self, timeout):
        """Poll until the port closes; return whether it happened."""
        return self._wait_connection(False, timeout)

    def _wait_connection(self, want, timeout):
        deadline = time.monotonic() + timeout
        while True:
            if self.connected() == want:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(_POLL_CONNECTION)

    def wait_closed(self, since, timeout):
        """Wait until the port closed after the mark ``since``; return
        whether it happened. A restart can be over between two looks at the
        port's state, so this reads the mux's records, which keep it."""
        return self._wait_port(since, lambda seen: "close" in seen, timeout)

    def wait_reopened(self, since, timeout):
        """Wait until the port closed after ``since`` and is open again."""
        return self._wait_port(
            since, lambda seen: "close" in seen and seen[-1] == "open", timeout)

    def _wait_port(self, since, done, timeout):
        deadline = time.monotonic() + timeout
        while True:
            seen = [r.get("s", "").split(" ")[0] for r in self._records(since)
                    if r.get("d") == "ev"]
            if done([word for word in seen if word in ("open", "close")]):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(_POLL_CONNECTION)

    # -- mux control ---------------------------------------------------------

    def mark(self, label):
        """Write a ``mark <label>`` record; return the log offset after it."""
        reply = serialmux.request(self._sock, {"op": "mark", "label": label})
        return int(reply["offset"])

    def write(self, data, log=None):
        """Send bytes to the badge; raise OSError when the reply is not ok.

        ``log`` is written to the serial log in place of the bytes, for a
        write that carries a secret."""
        req = {"op": "write", "data": base64.b64encode(data).decode("ascii")}
        if log is not None:
            req["log"] = log
        reply = serialmux.request(self._sock, req)
        if not reply.get("ok"):
            raise OSError(reply.get("error") or "not connected")

    # -- reading the log -----------------------------------------------------

    def _records(self, offset):
        try:
            return logparse.read_log(self._log, offset)
        except FileNotFoundError:
            return []

    def lines_since(self, offset):
        """The badge's output lines from byte ``offset`` (see logparse)."""
        return logparse.lines(self._records(offset))

    def stream_since(self, offset):
        """The badge's raw output since ``offset`` as one string.

        Every rx record contributes its ``s``; a complete line (``p``
        false) is followed by "\\n". tx and ev records are ignored.
        """
        parts = []
        for record in self._records(offset):
            if record.get("d") != "rx":
                continue
            parts.append(record.get("s", ""))
            if not record.get("p", False):
                parts.append("\n")
        return "".join(parts)

    def find_since(self, offset, patterns):
        """For each regex, the first line since ``offset`` matching with
        ``re.search``, or None. One result per pattern, in order."""
        lines = self.lines_since(offset)
        out = []
        for pattern in patterns:
            match = None
            for line in lines:
                if re.search(pattern, line.text):
                    match = line.text
                    break
            out.append(match)
        return out

    def first_index(self, offset, pattern):
        """Position of the first line since ``offset`` that matches
        ``pattern``, or None."""
        for i, line in enumerate(self.lines_since(offset)):
            if re.search(pattern, line.text):
                return i
        return None

    def expect(self, pattern, timeout, since):
        """Wait for a line matching ``pattern``; return its text.

        Raises :class:`ReplTimeout` when no line matches in time.
        """
        deadline = time.monotonic() + timeout
        while True:
            found = self.find_since(since, [pattern])[0]
            if found is not None:
                return found
            if time.monotonic() >= deadline:
                raise ReplTimeout(
                    "no line matching %r within %.1fs" % (pattern, timeout))
            time.sleep(_POLL_FIND)

    def _wait_stream(self, since, predicate, timeout):
        """Poll ``stream_since(since)`` until ``predicate(text)`` is true.

        Returns the text; raises :class:`ReplTimeout` on timeout. The
        predicate may raise to abort the wait.
        """
        deadline = time.monotonic() + timeout
        while True:
            text = self.stream_since(since)
            if predicate(text):
                return text
            if time.monotonic() >= deadline:
                raise ReplTimeout(
                    "stream condition not met within %.1fs" % timeout)
            time.sleep(_POLL_STREAM)

    # -- REPL driving --------------------------------------------------------

    def interrupt(self, timeout=5.0):
        """Get to the friendly prompt with Ctrl-C.

        Returns True when the badge's reply to the interrupt, newline
        included, and a prompt printed after that reply were seen before
        ``timeout``, else False: a stale boot prompt flushed after the
        mark does not count. If no prompt shows within 1 s, sends Ctrl-B
        once to leave a raw REPL.
        """
        off = self.mark("interrupt")
        self.write(b"\r\x03\x03")
        start = time.monotonic()
        deadline = start + timeout
        sent_ctrl_b = False
        while True:
            if _fresh_prompt(self.stream_since(off)):
                return True
            now = time.monotonic()
            if now >= deadline:
                return False
            if not sent_ctrl_b and now - start >= 1.0:
                self.write(b"\r\x02")
                sent_ctrl_b = True
            time.sleep(_POLL_STREAM)

    def _enter_raw(self, label, timeout):
        """Mark, send Ctrl-A and wait for the raw REPL prompt."""
        off = self.mark(label)
        self.write(b"\r\x01")
        self._wait_stream(off, lambda t: _RAW_READY in t, timeout)

    def exec(self, code, timeout=30.0, secret=False):
        """Run ``code`` (str) through the raw REPL. With ``secret`` the
        serial log gets a placeholder instead of the code.

        Returns ``(stdout, stderr)`` as strings with "\\r\\n" normalised
        to "\\n". Raises :class:`ReplError` when the badge reports an
        error instead of a result, :class:`ReplTimeout` on timeout.
        """
        deadline = time.monotonic() + timeout
        self._enter_raw("exec", _left(deadline))
        off = self.mark("exec code")
        data = code.encode("utf-8")
        log = "[code withheld]" if secret else None
        for i in range(0, len(data), _EXEC_CHUNK):
            self.write(data[i : i + _EXEC_CHUNK], log=log)
            time.sleep(0.01)
        self.write(b"\x04")
        text = self._wait_stream(off, _raw_result_done, _left(deadline))
        first = text.find("\x04", 2)
        second = text.find("\x04", first + 1)
        stdout = text[2:first].replace("\r\n", "\n")
        stderr = text[first + 1 : second].replace("\r\n", "\n")
        self.write(b"\x02")  # back to the friendly REPL, no wait
        return stdout, stderr

    def run(self, code, timeout=30.0, secret=False):
        """Run ``code`` and return its stdout. ``secret`` as in exec().

        Raises :class:`ReplError` (with ``.stdout``/``.stderr`` set)
        when the code raised on the badge.
        """
        out, err = self.exec(code, timeout, secret=secret)
        if err.strip():
            raise ReplError(err, stdout=out, stderr=err)
        return out

    def exec_nowait(self, code, timeout=30.0):
        """Enter the raw REPL, write ``code`` and Ctrl-D, and return.

        For code that resets the badge, where no result can come back.
        """
        self._enter_raw("exec nowait", timeout)
        data = code.encode("utf-8")
        for i in range(0, len(data), _EXEC_CHUNK):
            self.write(data[i : i + _EXEC_CHUNK])
            time.sleep(0.01)
        self.write(b"\x04")

    def reset(self, timeout=30.0):
        """Hard reset the badge through ``machine.reset()``."""
        self.exec_nowait("import machine\nmachine.reset()", timeout)

    def bootloader(self):
        """Boot the badge's bootloader through ``machine.bootloader()``."""
        self.exec_nowait("import machine\nmachine.bootloader()")

    def raw_soft_reset(self, timeout=15.0):
        """Soft reset that stays in the raw REPL: a fresh interpreter on
        which the frozen main.py has not run. Returns True when the raw
        prompt came back."""
        self._enter_raw("raw soft reset", timeout)
        off = self.mark("raw soft reset sent")
        self.write(b"\x04")
        try:
            self._wait_stream(off, lambda t: "soft reboot" in t and _RAW_READY in t, timeout)
            return True
        except ReplTimeout:
            return False

    def soft_reset(self):
        """Soft reboot with Ctrl-D from the friendly prompt.

        Returns True when "soft reboot" shows within 10 s, else False.
        """
        off = self.mark("soft reset")
        self.write(b"\x04")
        try:
            self._wait_stream(off, lambda t: "soft reboot" in t, 10.0)
            return True
        except ReplTimeout:
            return False