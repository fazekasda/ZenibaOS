# SPDX-License-Identifier: Apache-2.0
"""Cases for zeniba_wifiscan.Scanner with scripted stand-ins for _zeniba_net
and network.WLAN. Plain functions, so the same file runs under CPython
(test_wifiscan.py) and the MicroPython unix port:

    micropython wifiscan_cases.py <dir with zeniba_wifiscan.py>

Prints one line per case and "WIFISCAN RESULT PASS n/n" at the end."""

import sys

if __name__ == "__main__" and len(sys.argv) > 1:
    sys.path.insert(0, sys.argv[1])

import zeniba_wifiscan as ws  # noqa: E402

EBUSY = 16
EPERM = 1


class FakeNative:
    """The _zeniba_net scan calls as modzeniba_net.c defines them."""

    SCAN_MAX = 16
    SCAN_ETIMEDOUT = -103
    SCAN_ECANCELLED = -104
    SCAN_ELOST = -105

    def __init__(self):
        self.seq = 0
        self.current = None
        self.ended = None  # negative code of an ended scan, 0 when done
        self.polls = []  # what each scan_poll() returns while running
        self.rows = []
        self.hidden = 0
        self.start_error = None
        self.draining = False
        self.starts = []
        self.cancels = []

    def script(self, polls, rows=(), hidden=0):
        self.polls = list(polls)
        self.rows = list(rows)
        self.hidden = hidden

    def scan_start(self, timeout_ms):
        if not 1000 <= timeout_ms <= 30000:
            raise ValueError("timeout")
        if self.current is not None and self.ended is None:
            raise OSError(EBUSY)
        if self.start_error is not None:
            raise OSError(self.start_error)
        self.seq += 1
        self.current = self.seq
        self.ended = None
        self.starts.append(timeout_ms)
        return self.seq

    def scan_active(self):
        return self.draining or (self.current is not None and self.ended is None)

    def scan_poll(self, token):
        if token != self.current:
            raise ValueError("stale scan token")
        if self.ended is None:
            r = self.polls.pop(0) if self.polls else None
            if r is None:
                return None
            self.ended = r
        return len(self.rows) if self.ended == 0 else self.ended

    def scan_results(self, token):
        if token != self.current or self.ended != 0:
            raise ValueError("stale scan token")
        return list(self.rows), self.hidden

    def scan_cancel(self, token):
        self.cancels.append(token)
        if token == self.current:
            if self.ended is None or self.ended == 0:
                self.ended = self.SCAN_ECANCELLED

    def init(self):
        # _zeniba_net.init(): the shell restarting the network service.
        if self.current is not None:
            self.ended = self.SCAN_ECANCELLED
        self.current = None


class FakeWLAN:
    def __init__(self, active=False, status=0):
        self._active = active
        self._status = status
        self.calls = []

    def active(self, *v):
        if v:
            self.calls.append(("active", v[0]))
            self._active = bool(v[0])
            if not v[0]:
                self._status = 0
            return None
        return self._active

    def status(self):
        return self._status


passed = []
failed = []


def check(cond, name):
    (passed if cond else failed).append(name)
    print(("ok   " if cond else "FAIL ") + name)


def rig(active=False, status=0):
    n = FakeNative()
    w = FakeWLAN(active, status)
    return n, w, ws.Scanner(wlan=w, native=n)


ROWS = [
    (b"office", -48, True, 1),
    (b"cafe", -60, False, 6),
    (b"lab", -71, True, 11),
]


def case_success_radio_down():
    n, w, s = rig()
    n.script([None, None, 0], ROWS, hidden=2)
    check(s.start() is True and s.state == ws.SCANNING, "success: start brings the radio up")
    check(w.calls == [("active", True)] and n.starts == [ws.DEFAULT_TIMEOUT_MS], "success: one activation, one native start")
    check(s.poll() == ws.SCANNING and s.poll() == ws.SCANNING, "success: polls return while running")
    check(s.poll() == ws.DONE and s.poll() == ws.DONE, "success: done")
    names = [(x.name, x.rssi, x.label, x.channel) for x in s.results()]
    check(names == [("office", -48, "secured", 1), ("cafe", -60, "open", 6), ("lab", -71, "secured", 11)],
          "success: rows keep the native order and fields (%r)" % (names,))
    check(s.hidden == 2 and s.results()[0].ssid == b"office", "success: hidden count and SSID bytes")
    check(w.calls == [("active", True), ("active", False)] and not w.active(),
          "success: the radio it brought up goes down again")
    check([x.name for x in s.results(limit=2)] == ["office", "cafe"], "success: results(limit)")


def case_radio_in_use():
    n, w, s = rig(active=True, status=3)
    n.script([0], ROWS)
    check(s.start() and s.poll() == ws.DONE, "associated: scan completes")
    check(w.calls == [] and w.active(), "associated: radio never switched, association untouched")


def case_join_during_scan():
    n, w, s = rig()
    n.script([None, 0], ROWS)
    s.start()
    s.poll()
    w._status = 1  # the network service started a join meanwhile
    check(s.poll() == ws.DONE, "join during scan: scan completes")
    check(w.calls == [("active", True)] and w.active(), "join during scan: radio stays up for the join")


def case_joining():
    n, w, s = rig(active=True, status=1)
    check(s.start() is False and s.state == ws.FAILED and s.reason == ws.R_JOINING,
          "joining: refused so the join is not disturbed")
    check(n.starts == [] and w.calls == [], "joining: no native start, no radio change")
    w._status = 2
    check(s.start() is False and s.reason == ws.R_JOINING, "joining: also while waiting for an address")


def case_busy_and_radio_errors():
    n, w, s = rig()
    n.start_error = EBUSY
    check(s.start() is False and s.reason == ws.R_BUSY and s.errno == EBUSY, "busy: native EBUSY")
    check(w.calls == [("active", True), ("active", False)], "busy: radio released")
    n.start_error = EPERM
    check(s.start() is False and s.reason == ws.R_RADIO and s.errno == EPERM, "radio: native EPERM")
    n.start_error = None
    n.script([0], ROWS[:1])
    check(s.start() and s.poll() == ws.DONE and len(s.results()) == 1, "retry after errors: works")


def case_start_while_scanning():
    n, w, s = rig()
    n.script([None, None, 0], ROWS)
    s.start()
    check(s.start() is False and s.state == ws.SCANNING and s.reason is None and len(n.starts) == 1,
          "second start: refused, running scan untouched")
    check([s.poll(), s.poll(), s.poll()] == [ws.SCANNING, ws.SCANNING, ws.DONE], "second start: first scan still completes")


def case_timeout_then_retry():
    n, w, s = rig()
    n.script([None, n.SCAN_ETIMEDOUT])
    s.start()
    s.poll()
    check(s.poll() == ws.FAILED and s.reason == ws.R_TIMEOUT and s.results() == [], "timeout: failed, no results")
    check(not w.active(), "timeout: radio released")
    try:
        s.start(30001)
        check(False, "timeout bound: rejects 30001")
    except ValueError:
        check(True, "timeout bound: rejects 30001")
    n.script([0], [(b"fresh", -40, False, 3)])
    check(s.start(1000) and s.poll() == ws.DONE, "retry after timeout: done")
    check([x.name for x in s.results()] == ["fresh"], "retry after timeout: only fresh results")


def case_cancel_then_retry():
    n, w, s = rig()
    n.script([None, None, None, None])
    s.start()
    s.poll()
    tok = n.current
    s.cancel()
    check(n.cancels and n.cancels[0] == tok, "cancel: native cancel with the token")
    check(s.state == ws.FAILED and s.reason == ws.R_CANCELLED and not w.active(), "cancel: failed, radio released")
    check(s.poll() == ws.FAILED, "cancel: poll stays failed")
    s.cancel()
    check(s.state == ws.FAILED, "cancel: again is harmless")
    calls = list(w.calls)
    n.draining = True
    check(s.start() is False and s.reason == ws.R_BUSY and w.calls == calls and len(n.starts) == 1,
          "cancel: a start while the old scan drains is busy and leaves the radio alone")
    n.draining = False
    n.script([0], ROWS[1:2])
    check(s.start() and s.poll() == ws.DONE and [x.name for x in s.results()] == ["cafe"], "retry after cancel")
    s.cancel()
    check(s.results() == [] and s.state == ws.DONE, "cancel after done: results dropped")


def case_native_reset():
    n, w, s = rig()
    n.script([None, None])
    s.start()
    n.init()  # sleep, USB disk mode or the shell restarting the service
    check(s.poll() == ws.FAILED and s.reason == ws.R_CANCELLED, "native reset: stale token ends as cancelled")
    check(not w.active(), "native reset: radio released")


def case_lost_and_unknown():
    n, w, s = rig()
    n.script([n.SCAN_ELOST])
    s.start()
    check(s.poll() == ws.FAILED and s.reason == ws.R_LOST, "lost: another driver user took the scan")
    n.script([-120])
    s.start()
    check(s.poll() == ws.FAILED and s.reason == ws.R_ERROR, "unknown native code: error")


def case_malformed_rows():
    n, w, s = rig()
    n.script([0], [(b"good", -50, True, 1), (b"short", -50), None, (b"bad", "x", True, 1), (b"ok2", -60, 0, 0)])
    s.start()
    s.poll()
    check([x.name for x in s.results()] == ["good", "ok2"], "malformed rows skipped (%r)" % (s.results(),))
    check(s.results()[1].label == "open" and s.results()[1].channel == 0, "unknown channel stays 0")


def case_names():
    dn = ws.display_name
    cases = [
        (b"plain ~!", "plain ~!"),
        (b"caf\xc3\xa9", "caf\\xc3\\xa9"),  # valid UTF-8: the font has no such glyph
        (b"\xf0\x9f\x98\x80", "\\xf0\\x9f\\x98\\x80"),
        (b"\xff\xfeab", "\\xff\\xfeab"),
        (b"caf\xe9", "caf\\xe9"),
        (b"a\x00b\n\x1b", "a\\x00b\\x0a\\x1b"),
        (b"a\\x41", "a\\x5cx41"),
        (b"x\xc2\x85y", "x\\xc2\\x85y"),  # C1 control in UTF-8
        (b"x\x85y", "x\\x85y"),
        (b"\x7f", "\\x7f"),
        (b"\xc0\xaf", "\\xc0\\xaf"),  # overlong "/"
        (b"\xe0\x80\xaf", "\\xe0\\x80\\xaf"),  # overlong "/"
        (b"\xed\xa0\x80", "\\xed\\xa0\\x80"),  # surrogate
        (b"\xe2\x82", "\\xe2\\x82"),  # cut short
    ]
    for raw, want in cases:
        got = dn(raw)
        check(got == want, "display name %r -> %r (%r)" % (raw, want, got))
    # The bytes can be read back from the name, so no two SSIDs share one.
    # Every byte alone, every pair around the awkward bytes, and the cases.
    odd = [0, 0x0A, 0x1F, 0x20, 0x2F, 0x34, 0x5C, 0x78, 0x7E, 0x7F, 0x80, 0x85, 0xC0, 0xC2, 0xE9, 0xFF]
    raws = [bytes([b]) for b in range(256)]
    raws += [bytes([a, b]) for a in odd for b in odd]
    raws += [raw for raw, _ in cases]
    raws += [b"\\x85", b"x\\x85y", b"x\\xc2\\x85y", b"\\\\", b"\\x5c"]
    ascii_only = back = True
    names = {}
    for raw in raws:
        name = dn(raw)
        names[name] = raw
        ascii_only = ascii_only and all(0x20 <= ord(c) < 0x7F for c in name)
        out = []
        i = 0
        while i < len(name):
            if name[i] == "\\":
                out.append(int(name[i + 2:i + 4], 16))
                i += 4
            else:
                out.append(ord(name[i]))
                i += 1
        back = back and bytes(out) == raw
    check(ascii_only, "display names hold printable ASCII only")
    check(back, "display names read back to the exact SSID bytes")
    check(len(names) == len(set(raws)), "display names of different SSIDs differ (%d)" % len(names))
    net = ws.Network(b"x\xc2\x85y", -50, 1, 6)
    check(net.ssid == b"x\xc2\x85y" and net.name == "x\\xc2\\x85y" and net.secured is True, "Network keeps the bytes")


def main():
    for fn in (case_success_radio_down, case_radio_in_use, case_join_during_scan, case_joining,
               case_busy_and_radio_errors, case_start_while_scanning, case_timeout_then_retry,
               case_cancel_then_retry, case_native_reset, case_lost_and_unknown, case_malformed_rows,
               case_names):
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - report and continue
            check(False, "%s raised %r" % (fn.__name__, e))
    total = len(passed) + len(failed)
    print("WIFISCAN RESULT %s %d/%d" % ("PASS" if not failed else "FAIL", len(passed), total))
    return not failed


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
