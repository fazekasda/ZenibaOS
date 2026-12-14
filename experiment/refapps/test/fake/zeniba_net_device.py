# SPDX-License-Identifier: Apache-2.0
#
# U04 overlay of the launcher's zeniba_net_device stand-in (experiment/
# launcher/test/fake/zeniba_net_device.py): the same radio (RADIO, log),
# plus a scripted HTTPS server on the _zeniba stand-in's virtual clock, so
# the real zeniba_net.Service runs whole transfers. Every connection is one
# GET. HTTP["delay_ms"] after connect() the response arrives: status
# HTTP["status"], body HTTP["body"]. requests records the virtual time of
# each connect(). No socket, DNS or TLS runs. utc_year() reads the fake
# board's always-on timer, so a boot with the timer at 2021 fails the
# service's MIN_UTC_YEAR check.
import _zeniba
import _zeniba_board

RADIO = {"up_after": 0}
HTTP = {"delay_ms": 200, "status": 200, "body": b"minutely ok"}
log = []
requests = []


class _Lock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Conn:
    def __init__(self):
        self.opened = _zeniba._ticks_ms()
        body = HTTP["body"]
        self.reply = (b"HTTP/1.1 %d OK\r\nContent-Length: %d\r\n\r\n" % (HTTP["status"], len(body))) + body
        self.closed = False


class Port:
    def __init__(self):
        log.append(("port", _zeniba._ticks_ms()))
        self.joined = None
        self.ssid = None

    def ticks_ms(self):
        return _zeniba._ticks_ms()

    def ticks_us(self):
        return _zeniba._ticks_ms() * 1000

    def ticks_add(self, a, b):
        return a + b

    def ticks_diff(self, a, b):
        return a - b

    def ticks_diff_us(self, a, b):
        return a - b

    def utc_year(self):
        return _zeniba_board._aon_year()

    def allocate_lock(self):
        return _Lock()

    def join(self, config):
        self.joined = _zeniba._ticks_ms()
        self.ssid = config["ssid"]
        log.append(("join", self.joined))

    def leave(self):
        log.append(("leave", _zeniba._ticks_ms()))
        self.joined = None

    def link_up(self):
        up = RADIO["up_after"]
        return self.joined is not None and up is not None and _zeniba._ticks_ms() - self.joined >= up

    def join_failed(self):
        return False

    def dns_start(self, host):
        return 1

    def dns_poll(self, token):
        return 1, "10.0.0.2"

    def dns_cancel(self, token):
        pass

    def connect(self, addr, port):
        requests.append(_zeniba._ticks_ms())
        log.append(("connect", _zeniba._ticks_ms()))
        return _Conn()

    def connected(self, c):
        return True

    def wrap_tls(self, c, host, ca):
        log.append(("tls", host))
        return c

    def send(self, c, data):
        return len(data)

    def recv(self, c, n):
        if _zeniba._ticks_ms() - c.opened < HTTP["delay_ms"]:
            return None
        out, c.reply = c.reply[:n], c.reply[n:]
        return out

    def close(self, c):
        c.closed = True

    def classify(self, e, phase):
        return 13, 0
