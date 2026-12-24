# SPDX-License-Identifier: Apache-2.0
"""A stand-in for `znet` as the image tufty2350-ctf has it: the radio binding
of docs/ctf-radio.md, the HTTP server of docs/ctf-network.md and
firmware/runtime/znet_http_server.h, and the UDP endpoints of
docs/ctf-live-rounds.md. It keeps their rules: a switch returns
before anybody knows whether it worked, info() is the only truth, a reply
needs the whole body, write() takes nothing before the head is sent and at
most 1,024 bytes after that, 512 bytes go out in a step, and a request whose
client has gone raises EBADF. A request that the app drops
unfinished is aborted (abort_dropped). A reply to HEAD sends no body. With a length,
the request has to be kept and write(b"") called until it raises EBADF: only
then is the reply whole for the client.

It runs on MicroPython under the shell (test_web.py) and on CPython behind a
real server for the browser (badge_site.py). A test is on the other side: it
makes the clients, sets what fails in `fail` and calls step().

For UDP the test calls datagram() to send one to the badge and finds what the
badge sent in `sent`, one (port, data, (address, port)) for each, after a
step(). without_udp() makes the module that of an image without udp_listen."""

EPERM, EIO, EBADF, EBUSY, ENODEV, EADDRINUSE, ENOTSUP, EINVAL = 1, 5, 9, 16, 19, 98, 95, 22
ENOMEM = 12
ENDPOINTS = 3
QUEUED = 2
DATAGRAM = 512
OUT = 4
PLACES = 5
STEP = 512
ONE_SHOT = 1024
MAX_HEADERS, MAX_HEADER_BYTES, MAX_NAME, MAX_VALUE = 8, 512, 64, 256
RESERVED = ("content-length", "transfer-encoding", "connection", "keep-alive",
            "proxy-connection", "te", "trailer", "upgrade", "content-type")
TOKEN = "!#$%&'*+-.^_`|~0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
BODY = 2048


def install(z, slot):
    """Puts a Net where the image has its built-in module, for the instance in
    a slot of the shell fixtures. Returns a list: its one item is the Net of the
    next boot, or None. The Net makes a step whenever the shell runs."""
    now = [None]
    real_loader, real_run = z._zl, z.run

    class Loader:
        def __getattr__(self, name):
            return getattr(real_loader, name)

        def new(self, s, root):
            real_loader.new(s, root)
            if s == slot and now[0]:
                real_loader.modules(s)["znet"] = now[0]

    def run(ms):
        if type(now[0]) is Net:
            now[0].step()
        return real_run(ms)

    z._zl, z.run = Loader(), run
    return now


def shell_net(z):
    """A Net whose callbacks run in the instance that watches it."""
    def watched(callback):
        handle = z._op_open(*(z._bound() + (callback,)))
        return handle, lambda: z._op_signal(handle)

    return Net(watched)


class Record:
    def __init__(self, source, kind, value, error=0):
        self.source, self.kind, self.value, self.error = source, kind, value, error


class Client:
    """One connection with one request, as the other side sees it."""

    def __init__(self, method, path, headers, body=b"", pace=None):
        self.method, self.path, self.headers = method, path, headers
        self.coming = body  # not yet sent
        self.pace = pace  # bytes of the body for each step, None for all
        self.takes = True  # reads what comes
        self.status = self.kind = None
        self.sent_headers = []  # of the reply, as (name, value) pairs
        self.data = b""
        self.length = None
        self.closed = False  # by the badge
        self.whole = False  # the reply is complete
        # The badge's side.
        self.buffer = b""
        self.tx = b""
        self.left = None  # bytes of a reply with a length that write() may still bring
        self.replied = self.head = False
        self.headed = False  # a reply to HEAD with a length, not yet seen out
        self.taken = False  # the app has its Request
        self.server = None

    def leave(self):
        self.closed = True


def _pairs(headers):
    """The headers of reply() as a list of pairs, with the binding's errors."""
    if type(headers) not in (tuple, list):
        raise TypeError("headers must be a tuple or list")
    if len(headers) > MAX_HEADERS:
        raise ValueError("too many headers")
    out, size = [], 0
    for pair in headers:
        if type(pair) not in (tuple, list):
            raise TypeError("header must be a (name, value) pair")
        if len(pair) != 2:
            raise ValueError("header must be a (name, value) pair")
        name, value = pair
        if type(name) is not str or type(value) is not str:
            raise TypeError("header name and value must be str")
        size += len(name.encode()) + len(value.encode())
        if size > MAX_HEADER_BYTES:
            raise ValueError("headers too long")
        out.append((name, value))
    # The reply rules of reply.rs, after all the pairs are copied.
    for name, value in out:
        if not 0 < len(name) <= MAX_NAME or any(c not in TOKEN for c in name) or name.lower() in RESERVED:
            raise ValueError("invalid reply")
        if (len(value.encode()) > MAX_VALUE or any(c != "\t" and not " " <= c <= "~" for c in value)
                or value[:1] in (" ", "\t") or value[-1:] in (" ", "\t")):
            raise ValueError("invalid reply")
    return out


class Request:
    def __init__(self, client):
        self._c = client

    def _live(self, replied=False):
        c = self._c
        if c.closed or c.server.closed or c.replied != replied:
            raise OSError(EBADF)
        return c

    @property
    def method(self):
        return self._live().method

    @property
    def path(self):
        return self._live().path.split("?")[0]

    def header(self, name, default=None):
        for key, value in self._live().headers.items():
            if key.lower() == name.lower():
                # As mp_obj_new_str() in the firmware: UnicodeError without
                # arguments for what is not UTF-8.
                return str(value, "utf-8") if type(value) is bytes else value
        return default

    def readinto(self, buffer):
        c = self._live()
        if not c.buffer:
            return None if c.coming else 0
        if not len(buffer):
            return None
        n = min(len(buffer), len(c.buffer))
        buffer[:n] = c.buffer[:n]
        c.buffer = c.buffer[n:]
        return n

    def reply(self, status, body=b"", content_type=None, length=None, keep_alive=False, headers=()):
        c = self._live()
        if c.coming or c.buffer:
            raise RuntimeError("request body not complete")
        if len(body) > (0 if length is not None else ONE_SHOT):
            raise ValueError("body over one-shot limit")
        c.sent_headers = _pairs(headers)
        c.replied, c.status, c.kind = True, status, content_type
        c.length = len(body) if length is None else length
        c.tx, c.left = bytes(body), length
        if c.method == "HEAD":
            c.tx, c.left, c.headed = b"", None, length is not None

    def write(self, data):
        c = self._live(True)
        if c.headed:
            if len(data):
                raise OSError(EINVAL)
            if not c.head:
                return 0
            c.closed = c.whole = True
            raise OSError(EBADF)
        if not c.left:
            raise OSError(EBADF)
        if len(data) > c.left:
            raise OSError(22)
        n = min(len(data), ONE_SHOT - len(c.tx)) if c.head else 0
        c.tx += bytes(data[:n])
        c.left -= n
        return n

    def close(self):
        c = self._c
        if c.closed or c.replied and not c.left and not c.headed:
            raise OSError(EBADF)
        c.closed = True


class Server:
    def __init__(self, net):
        self._net = net
        self.closed = False
        self.clients = []

    def close(self):
        self.closed = True
        for c in self.clients:
            c.closed = True
        self.clients = []


def _inside(address):
    """A host of the access point's network in dotted decimal, or False."""
    parts = address.split(".")
    if len(parts) != 4:
        return False
    for p in parts:
        if not p or len(p) > 3 or any(ch not in "0123456789" for ch in p) or (len(p) > 1 and p[0] == "0") or int(p) > 255:
            return False
    return parts[:3] == ["192", "168", "4"] and parts[3] not in ("0", "255")


class Endpoint:
    def __init__(self, net, port):
        self._net, self._port = net, port
        self._closed = False
        self.queue = []

    def _open(self):
        if self._closed:
            raise OSError(EBADF)

    @property
    def port(self):
        self._open()
        return self._port

    @property
    def closed(self):
        return self._closed

    def recvfrom(self):
        self._open()
        if not self.queue:
            return None
        got = self.queue.pop(0)
        if self.queue and self._net.signal:
            self._net.signal()
        return got

    def sendto(self, data, to):
        self._open()
        if len(data) > DATAGRAM:
            raise ValueError("at most 512 bytes")
        if type(to) not in (tuple, list):
            raise TypeError("to")
        address, port = to  # ValueError for another length
        if type(address) is bytes:
            address = str(address, "utf-8")
        if type(address) is not str:
            raise TypeError("address")
        if type(port) not in (int, bool):
            raise TypeError("port")
        port = int(port)
        if not _inside(address) or address == "192.168.4.1" or not 0 < port <= 0xffff:
            raise OSError(EINVAL)
        if len(self._net.outgoing) >= OUT or self._net.next("sendto"):
            return False
        self._net.outgoing.append((self._port, bytes(data), (address, port)))
        return True

    def close(self):
        if not self._closed:
            self._net.calls.append("udp_close")
            self._closed = True
            self.queue = []
            if self in self._net.endpoints:
                self._net.endpoints.remove(self)


class Radio:
    def __init__(self, net):
        self._net = net

    def _held(self):
        if self._net.holder is not self:
            raise OSError(EPERM)
        return self._net

    def hotspot(self, ssid, key=None, channel=None):
        net = self._held()
        net.calls.append("hotspot")
        what = net.next("hotspot")
        if type(what) is int:
            raise OSError(what)
        if key is None or not 8 <= len(key) <= 63:
            raise ValueError("key required")
        if channel not in (1, 5, 9, 13):
            raise OSError(EINVAL)
        net.ssid, net.key, net.channel = ssid, key, channel
        net.keys.append(key)
        net.epoch += 1
        if what == "silent":  # carried out, but the radio failed
            return net.set(net.MODE_OFF, net.PHASE_DOWN, 8)
        net.pending = 3 if what in ("slow", "late") else 0
        net.set(net.MODE_HOTSPOT, net.PHASE_STARTING if net.pending or what == "never" else net.PHASE_UP)
        if what == "late":  # the caller gave up, and the call runs to its end
            raise OSError(EBUSY)

    def off(self):
        net = self._held()
        net.calls.append("off")
        what = net.next("off")
        if type(what) is int:
            raise OSError(what)
        # As the real one: without a hotspot there is nothing to end, and the
        # saved network stays.
        if what != "stuck" and net.mode == net.MODE_HOTSPOT:
            net.gone()

    def release(self):
        net = self._held()
        net.calls.append("release")
        if net.mode == net.MODE_HOTSPOT:
            net.gone()
        net.end_endpoints()
        net.holder = None


class Net:
    """The module. `watched(callback)` returns the handle and a function that
    calls the callback soon."""

    MODE_OFF, MODE_STATION, MODE_HOTSPOT = 0, 1, 2
    PHASE_DOWN, PHASE_STARTING, PHASE_UP = 0, 1, 2
    LINK_UP, REQUEST, CLOSED = 0, 3, 4

    def __init__(self, watched):
        self._watched = watched
        self.fail = {}  # {call: [an errno or a word for each of the next calls]}
        self.calls = []
        self.protected = True
        self.holder = self.server = None
        self.mode, self.phase, self.cause, self.epoch = self.MODE_STATION, self.PHASE_UP, 0, 7
        self.ssid = self.key = self.channel = None
        self.keys = []  # of the calls of hotspot() that were carried out
        self.pending = 0
        self.records = []
        self.signal = None
        self.waiting = []  # clients without a place
        self.watches = 0
        self.most = 0  # requests at once
        self.held = None  # returns the Requests that the app still has
        self.dropped = []  # clients of the requests that it did not
        self.endpoints = []
        self.outgoing = []  # datagrams that wait for a step
        self.sent = []
        self.udp_listen = self._udp_listen

    def next(self, call):
        todo = self.fail.get(call)
        return todo.pop(0) if todo else None

    def set(self, mode, phase, cause=0):
        self.mode, self.phase, self.cause = mode, phase, cause
        self.post(Record(0, 1, (mode, phase, cause, self.epoch, 0)))

    def post(self, record):
        self.records.append(record)
        if self.signal:
            self.signal()

    def gone(self):
        """The network ends. The Server object stays open and serves nobody."""
        if self.server:
            for c in self.server.clients:
                c.closed = True
            self.server.clients = []
        self.server = None
        self.end_endpoints()
        self.set(self.MODE_OFF, self.PHASE_DOWN)

    def end_endpoints(self):
        """Also what the end of the instance does. Their datagrams are lost."""
        for e in list(self.endpoints):
            e.close()
        self.outgoing = []

    # ---- the module's calls ----

    def capabilities(self):
        what = self.next("capabilities")
        if what:
            raise OSError(what)
        return {"hotspot_protected": self.protected, "max_clients": 4}

    def info(self):
        if self.pending:
            self.pending -= 1
            if not self.pending:
                self.phase = self.PHASE_UP
        return {"mode": self.mode, "phase": self.phase, "cause": self.cause, "epoch": self.epoch}

    def watch(self, callback):
        self.watches += 1
        assert self.watches == 1, "an instance has one watch"
        handle, self.signal = self._watched(callback)
        return handle

    def events(self, handle, limit=8):
        out, self.records = self.records[:limit], self.records[limit:]
        if self.records:
            self.signal()
        out = [r for r in out if r.kind != self.REQUEST or not r.value._c.closed]
        for r in out:
            if r.kind == self.REQUEST:
                r.value._c.taken = True
        return out

    def claim_radio(self, takeover=False):
        self.calls.append("claim")
        what = self.next("claim")
        if what:
            raise OSError(what)
        if self.holder is None:
            self.holder = Radio(self)
        return self.holder

    def http_listen(self, port=8080, clients=4):
        self.calls.append("listen")
        what = self.next("listen")
        if what:
            raise OSError(what)
        if self.mode != self.MODE_HOTSPOT or self.phase != self.PHASE_UP:
            raise OSError(EIO)
        assert port == 80 and self.server is None, port
        self.server = Server(self)
        return self.server

    def _udp_listen(self, port):
        self.calls.append("udp_listen")
        if type(port) not in (int, bool):
            raise TypeError("port")
        port = int(port)
        if not 1024 <= port <= 0xffff:
            raise ValueError("port 1024..65535")
        what = self.next("udp_listen")
        if what:
            raise OSError(what)
        if self.holder is None:
            raise OSError(EPERM)
        if self.mode != self.MODE_HOTSPOT or self.phase != self.PHASE_UP:
            raise OSError(ENODEV)
        if any(e._port == port for e in self.endpoints):
            raise OSError(EADDRINUSE)
        if len(self.endpoints) >= ENDPOINTS:
            raise OSError(ENOMEM)
        if port == 5353:  # the mDNS responder's
            raise OSError(EADDRINUSE)
        e = Endpoint(self, port)
        self.endpoints.append(e)
        return e

    # ---- the other side ----

    def without_udp(self):
        del self.udp_listen

    def datagram(self, port, data, address="192.168.4.16", source_port=5000):
        """One datagram for the badge. False if it is dropped."""
        if len(data) > DATAGRAM or not _inside(address) or address == "192.168.4.1" or not source_port:
            return False
        for e in self.endpoints:
            if e._port == port and len(e.queue) < QUEUED:
                e.queue.append((bytes(data), (address, source_port)))
                if self.signal:
                    self.signal()
                return True
        return False

    def connect(self, client):
        """False if nobody listens. A client without a place waits for one."""
        if self.server is None or self.server.closed:
            return False
        self.waiting.append(client)
        return True

    def abort_dropped(self):
        """The firmware aborts a request that the app drops unfinished, when
        the object is collected. There is no finaliser here, so `held` says
        which requests the app still has."""
        held = [r._c for r in self.held()]
        for c in self.server.clients:
            if c.taken and not c.closed and (not c.replied or c.left or c.headed) and c not in held:
                c.closed = True
                self.dropped.append(c)

    def step(self):
        """One step of core 0."""
        self.sent += self.outgoing
        self.outgoing = []
        s = self.server
        if s is None or s.closed:
            self.waiting = []
            return
        if self.held:
            self.abort_dropped()
        s.clients = [c for c in s.clients if not c.closed]
        while self.waiting and len(s.clients) < PLACES:
            c = self.waiting.pop(0)
            c.server = s
            s.clients.append(c)
            self.most = max(self.most, len(s.clients))
            self.post(Record(s, self.REQUEST, Request(c)))
        for c in s.clients:
            if c.coming and len(c.buffer) < BODY:
                n = len(c.coming) if c.pace is None else c.pace
                n = min(n, BODY - len(c.buffer))
                c.buffer, c.coming = c.buffer + c.coming[:n], c.coming[n:]
                self.signal()
            if c.replied and c.takes:
                c.head = True
                c.data += c.tx[:STEP]
                c.tx = c.tx[STEP:]
                if not c.tx and not c.left and not c.headed:
                    c.closed = c.whole = True
