# SPDX-License-Identifier: Apache-2.0
#
# Optional helper around the native Wi-Fi scan in _zeniba_net (task SET05).
# System code, such as a Wi-Fi settings screen, creates one Scanner, calls
# start() on a key press and poll() from its loop. Nothing here blocks: the
# loop keeps polling buttons, workers and the network service between steps.
#
# The scanner never joins, leaves or reconfigures a network. When the station
# interface is down (no saved network, or the wearer never joined), start()
# brings it up and the end of the scan takes it down again, unless something
# else, such as the network service, started using it in the meantime.
# docs/wifi-scan.md describes the sequence and the error cases.
#
# Runs under MicroPython and CPython; the host tests pass stand-ins for
# _zeniba_net and the WLAN object.

DEFAULT_TIMEOUT_MS = 8000

# CYW43 link status, network.WLAN.status().
STAT_IDLE = 0
STAT_JOINING = (1, 2)  # join started, joined without an address

# States.
IDLE = "idle"
SCANNING = "scanning"
DONE = "done"
FAILED = "failed"

# Failure reasons, in Scanner.reason after FAILED.
R_BUSY = "busy"            # a scan is running or a cancelled one drains; retry
R_JOINING = "joining"      # the station is joining; scanning could break it
R_RADIO = "radio"          # the station interface could not be used
R_TIMEOUT = "timeout"      # no completion before the deadline
R_CANCELLED = "cancelled"  # cancel(), or system code reset the native module
R_LOST = "lost"            # another user of the driver started a scan
R_ERROR = "error"          # any other driver error

_EBUSY = 16
_EPERM = 1


def display_name(ssid):
    """A printable str for SSID bytes. Valid UTF-8 is kept; control
    characters and bytes that are not UTF-8 become \\xNN escapes, so two
    different names never look alike. Join with the ssid bytes, not this."""
    try:
        text = ssid.decode("utf-8")
    except (UnicodeError, ValueError):
        text = None
    out = []
    if text is not None:
        for ch in text:
            o = ord(ch)
            if o < 0x20 or o == 0x7F or 0x80 <= o < 0xA0 or ch == "\\":
                out.append("\\x%02x" % o)
            else:
                out.append(ch)
        return "".join(out)
    for b in ssid:
        if 0x20 <= b < 0x7F and b != 0x5C:
            out.append(chr(b))
        else:
            out.append("\\x%02x" % b)
    return "".join(out)


class Network:
    """One scanned network. ssid is the exact bytes to join with; name is
    for display. secured means the beacon asked for some encryption. The
    driver cannot tell WPA3, enterprise or WEP apart reliably, so it says
    nothing about which key the network takes. channel is 0 when the
    driver reported none in 1..14."""

    def __init__(self, ssid, rssi, secured, channel):
        self.ssid = bytes(ssid)
        self.name = display_name(self.ssid)
        self.rssi = rssi
        self.secured = bool(secured)
        self.label = "secured" if self.secured else "open"
        self.channel = channel

    def __repr__(self):
        return "Network(%r, %d dBm, %s, ch %d)" % (self.name, self.rssi, self.label, self.channel)


class Scanner:
    def __init__(self, wlan=None, native=None):
        if native is None:
            import _zeniba_net as native
        if wlan is None:
            import network
            wlan = network.WLAN(network.STA_IF)
        self._n = native
        self._wlan = wlan
        self._token = None
        self._activated = False
        self.state = IDLE
        self.reason = None
        self.networks = []
        self.hidden = 0
        self.errno = None

    # -- public ------------------------------------------------------------------

    def start(self, timeout_ms=DEFAULT_TIMEOUT_MS):
        """Starts one scan. Returns True, or False with state FAILED and a
        reason. Earlier results are dropped. While a scan runs it returns
        False and changes nothing. Raises ValueError for a timeout outside
        1000..30000 ms."""
        if self.state == SCANNING:
            return False
        if not 1000 <= timeout_ms <= 30000:
            raise ValueError("timeout")
        self.networks = []
        self.hidden = 0
        self.reason = None
        self.errno = None
        w = self._wlan
        try:
            status = w.status()
            if status in STAT_JOINING:
                return self._fail(R_JOINING)
            # Before the radio is touched: a retry loop after a cancel must
            # not switch it on and off.
            if self._n.scan_active():
                return self._fail(R_BUSY)
            if not w.active():
                w.active(True)
                self._activated = True
            self._token = self._n.scan_start(timeout_ms)
        except OSError as e:
            code = e.args[0] if e.args else None
            self.errno = code
            return self._fail(R_BUSY if code == _EBUSY else R_RADIO)
        self.state = SCANNING
        return True

    def poll(self):
        """One step. Returns the state."""
        if self.state != SCANNING:
            return self.state
        try:
            r = self._n.scan_poll(self._token)
            if r is None:
                return SCANNING
            if r < 0:
                self._fail({
                    self._n.SCAN_ETIMEDOUT: R_TIMEOUT,
                    self._n.SCAN_ECANCELLED: R_CANCELLED,
                    self._n.SCAN_ELOST: R_LOST,
                }.get(r, R_ERROR))
                return FAILED
            rows, hidden = self._n.scan_results(self._token)
        except ValueError:
            # The token went stale: system code reset the native module
            # (sleep, USB disk mode, a new VM) or another scanner started.
            self._fail(R_CANCELLED)
            return FAILED
        nets = []
        for row in rows:
            try:
                ssid, rssi, secured, channel = row
                nets.append(Network(ssid, int(rssi), secured, int(channel)))
            except (TypeError, ValueError):
                continue
        self.networks = nets
        self.hidden = hidden
        self._token = None
        self.state = DONE
        self._release()
        return DONE

    def cancel(self):
        """Ends a running scan and drops any results. Safe in any state."""
        if self._token is not None:
            self._n.scan_cancel(self._token)
        if self.state == SCANNING:
            self._fail(R_CANCELLED)
        else:
            self._token = None
            self._release()
        self.networks = []

    def results(self, limit=None):
        """The networks of the last completed scan, strongest first."""
        return self.networks if limit is None else self.networks[:limit]

    # -- internals ------------------------------------------------------------------

    def _fail(self, reason):
        if self._token is not None:
            try:
                self._n.scan_cancel(self._token)
            except Exception:  # noqa: BLE001 - cleanup must finish
                pass
        self._token = None
        self.state = FAILED
        self.reason = reason
        self._release()
        return False

    def _release(self):
        """Takes the station interface down again if start() brought it up
        and nothing has used it since. A join started in the meantime keeps
        it up."""
        if not self._activated:
            return
        self._activated = False
        try:
            if self._wlan.status() == STAT_IDLE:
                self._wlan.active(False)
        except OSError:
            pass
