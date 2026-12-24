# SPDX-License-Identifier: Apache-2.0
"""The badge as a browser sees it: the CTF's worker with its own route code
(apps/ctf/worker.py, web.py, game.py) on CPython, behind a real TCP server.
fake_znet.py stands in for the radio, and the store keeps its records in
memory. test_badge_page.py plays the page on it.

The server is an HTTP proxy, so that the browser opens the badge's own address
http://192.168.4.1/ and sends its own Host, Origin and cookie. To try the page
by hand:

    python3 tests/ctf/badge_site.py
    chromium --proxy-server=http://127.0.0.1:8080 http://192.168.4.1/
"""

import collections
import http.server
import pathlib
import socket
import sys
import threading
import time
import types
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
APP = ROOT / "apps" / "ctf"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(ROOT / "tests" / "ctf"))
import fake_znet  # noqa: E402
import settings as schema  # noqa: E402

ADDRESS = "http://192.168.4.1/"
TICKET = "12345678"

time.ticks_ms = lambda: time.monotonic_ns() // 1000000
time.ticks_add = lambda a, b: a + b
time.ticks_diff = lambda a, b: a - b


def document(**changes):
    d = {"version": 1, "season": "hamburg-1", "mode": "hotspot", "site": "https://ctf.example.org/play/", "ssid": "ParcelDesk-7",
         "channel": 9, "maxPlayers": 2, "inbox": {"acceptMessages": True, "capacity": 50},
         "challenges": [{"id": "lease", "points": 10}, {"id": "cache", "points": 15}, {"id": "route", "points": 20},
                        {"id": "relay", "points": 30}]}
    d.update(changes)
    return schema.dump(schema.Settings(d))


class Store:
    """zeniba_ctfstore for the worker. `refuse` has an errno for each of the
    next awards."""

    def __init__(self, files, raw):
        self.files, self.raw = files, raw
        self.players = {}
        self.rules = None
        self.refuse = []
        self.mail = []  # (note, contact, sub)
        self.refuse_mail = []  # an errno for each of the next messages
        self.limit = False, 0
        self.results, self.events, self.n = {}, collections.deque(), 0

    def _done(self, value, error=None):
        self.n += 1
        self.results[self.n] = value, error
        self.events.append(self.n)
        return self.n

    def result(self, n):
        value, error = self.results.pop(n)
        if error:
            raise OSError(error, "")  # CPython has no errno with one argument
        return value

    def settings(self):
        return self._done((self.raw, "token"))

    def page(self, name):
        return self._done(self.files.get(name))

    def season(self, name):
        return self._done({"rules": self.rules, "players": [[n, list(ids)] for n, ids in self.players.items()]})

    def award(self, name, rules, nick, id):
        if self.refuse:
            return self._done(None, self.refuse.pop(0))
        self.rules = rules
        ids = self.players.setdefault(nick, [])
        new = id not in ids
        if new:
            ids.append(id)
        return self._done(new)

    def mail_limit(self, accept, capacity):
        self.limit = accept, capacity
        return self._done(None)

    def mail_append(self, note, contact, sub):
        """As the frozen store: a repeat first, then the pause and the room.
        test_web.py checks the worker against the store itself."""
        if self.refuse_mail:
            return self._done(None, self.refuse_mail.pop(0))
        if sub in [m[2] for m in self.mail]:
            return self._done(False)
        accept, capacity = self.limit
        if not accept or len(self.mail) >= capacity:
            return self._done(None, 28 if accept else 13)
        self.mail.append((note, contact, sub))
        return self._done(True)

    def controls(self, ticket):
        return ticket == TICKET


class Badge:
    """One run of the worker. Every call into it holds `lock`."""

    def __init__(self, files, port=0, **changes):
        self.lock = threading.RLock()
        self.timers = []
        self.soon = collections.deque()
        self.replies = {}
        self.rid = 0
        self.away = False  # the phone has lost the network
        self.lose = []  # paths whose next reply gets lost
        self.asked = []
        self.store = Store(files, document(**changes))
        zeniba = types.ModuleType("_zeniba")
        zeniba.EXIT = object()
        zeniba.after = lambda ms, act, period=None: self.timers.append([time.ticks_ms() + ms, act, period]) or len(self.timers)
        ipc = types.ModuleType("zeniba_ipc")
        ipc.OK = 0
        ipc.register = lambda name, handler: 0
        ipc.reply = lambda rid, value: self.replies.__setitem__(rid, value) or True
        self.net = fake_znet.Net(lambda act: (1, lambda: self.soon.append(act)))
        sys.modules.update({"_zeniba": zeniba, "zeniba_ipc": ipc, "zeniba_ctfstore": self.store, "znet": self.net})
        for name in ("worker", "web", "live"):
            sys.modules.pop(name, None)
        import worker

        self.worker = worker
        self.net.held = lambda: [item.req for item in worker.W.web.items]
        worker.start((1, 1))
        worker.on_event((1, 1), worker.EV_STORE, 0)
        badge = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def handle_request(self):
                badge.answer(self)

            do_GET = do_POST = do_HEAD = do_PUT = handle_request

            def do_CONNECT(self):  # the browser's own services
                self.send_error(403)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        self.proxy = "http://127.0.0.1:%d" % self.server.server_port
        self.running = True
        self.socks, self.peers = {}, {}  # of udp()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        threading.Thread(target=self.pump, daemon=True).start()
        started = self.admin("start")
        assert started == {"state": "on"}, started

    def pump(self):
        while self.running:
            with self.lock:
                self.net.step()
                for port, data, to in self.net.sent:
                    if to[1] in self.peers:
                        self.socks[port].sendto(data, self.peers[to[1]])
                del self.net.sent[:]
                while self.soon:
                    self.soon.popleft()((1, 1), 1)
                while self.store.events:
                    self.worker.on_event((1, 1), self.worker.EV_STORE, self.store.events.popleft())
                now = time.ticks_ms()
                for timer in self.timers[:]:
                    if timer[0] <= now:
                        if timer[2]:
                            timer[0] = now + timer[2]
                        else:
                            self.timers.remove(timer)
                        timer[1]((1, 1), 1)
            time.sleep(0.002)

    def udp(self):
        """Real sockets on this machine that stand for the badge's three ports:
        {the badge's port: (address, port)}. What comes to one reaches the
        worker, and its replies go back to the sender."""
        out = {}
        for port in (4210, 5300, 5301):
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("127.0.0.1", 0))
            self.socks[port] = sock
            out[port] = sock.getsockname()
            threading.Thread(target=self.receive, args=(port, sock), daemon=True).start()
        return out

    def receive(self, port, sock):
        while self.running:
            try:
                data, peer = sock.recvfrom(1024)
            except OSError:
                return
            with self.lock:
                self.peers[peer[1]] = peer
                self.net.datagram(port, data, source_port=peer[1])

    def admin(self, *verb):
        """What Controls asks."""
        with self.lock:
            self.rid += 1
            rid = self.rid
            self.worker.on_request((1, 1), rid, ["admin", TICKET] + list(verb))
        for _ in range(4000):
            if rid in self.replies:
                return self.replies.pop(rid)
            time.sleep(0.005)
        raise AssertionError("no reply to %r" % (verb,))

    def answer(self, h):
        """Carries one request to the worker and its reply back."""
        parts = urllib.parse.urlsplit(h.path)
        body = h.rfile.read(int(h.headers.get("Content-Length") or 0))
        path = parts.path + ("?" + parts.query if parts.query else "")
        c = fake_znet.Client(h.command, path, dict(h.headers.items()), body)
        h.close_connection = True
        with self.lock:
            self.asked.append((h.command, path))
            open_ = not self.away and parts.netloc in ("", "192.168.4.1") and self.net.connect(c)
        while open_ and not c.closed and self.running:
            time.sleep(0.002)
        if path in self.lose:
            self.lose.remove(path)
            open_ = False
        if not open_ or not c.whole:
            h.connection.shutdown(socket.SHUT_RDWR)
            return
        h.send_response(c.status)
        if c.kind:
            h.send_header("Content-Type", c.kind)
        for name, value in c.sent_headers:
            h.send_header(name, value)
        if c.status != 304:
            h.send_header("Content-Length", str(c.length if h.command == "HEAD" else len(c.data)))
        h.send_header("Connection", "close")
        h.end_headers()
        h.wfile.write(c.data)

    def close(self):
        self.running = False
        for sock in self.socks.values():
            sock.close()
        self.server.shutdown()
        self.server.server_close()


if __name__ == "__main__":
    site = Badge({path.name: path.read_bytes() for path in (APP / "www").iterdir()}, 8080)
    print("The badge is at %s through the proxy %s" % (ADDRESS, site.proxy))
    threading.Event().wait()
