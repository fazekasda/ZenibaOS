# SPDX-License-Identifier: Apache-2.0
"""Requests from phones against apps/ctfmini/worker.py, with stand-ins for
the firmware modules. The request stand-in refuses a reply before the end of
the body, as znet does."""
import sys
import types

for name in ("_zeniba", "zeniba_ipc", "znet"):
    sys.modules[name] = types.ModuleType(name)
znet = sys.modules["znet"]
znet.REQUEST = 3
pending = []
znet.events = lambda watch: [pending.pop(0) for _ in list(pending)]

w = types.ModuleType("worker")
with open(sys.argv[1]) as f:
    exec(compile(f.read(), "worker.py", "exec"), w.__dict__)
now = [0]
w.time = types.SimpleNamespace(ticks_ms=lambda: now[0], ticks_diff=lambda a, b: a - b)


class Store:
    def __init__(self):
        self.mail = []

    def mail_append(self, note, contact, sub):
        if len(note.encode()) > 280:
            raise OSError(22)
        self.mail.append((note, contact))
        return len(self.mail)


class Request:
    def __init__(self, body=b"", method="POST", path="/send", host="192.168.4.1",
                 origin="http://192.168.4.1", stall=False):
        self.data, self.method, self.path, self.stall = body, method, path, stall
        self.headers = {"host": host, "origin": origin}
        self.status, self.closed, self.done = None, False, False

    def header(self, name):
        return self.headers.get(name)

    def readinto(self, buf):
        if self.data:
            n = min(len(buf), len(self.data))
            buf[:n], self.data = self.data[:n], self.data[n:]
            return n
        if self.stall:
            return None
        self.done = True
        return 0

    def reply(self, status, body=b"", content_type=None):
        if not self.done:
            raise RuntimeError("request body not complete")
        assert len(body) <= 1024, "over the one-shot reply limit"
        self.status = status

    def close(self):
        self.closed = True


w.store, w.server = Store(), object()


def send(req, steps=600):
    w.job, w.sender, w.last = 0, None, None
    pending.append(types.SimpleNamespace(kind=znet.REQUEST, source=w.server, value=req))
    for _ in range(steps):
        w.serve()
        now[0] += 1
    return req


assert send(Request(method="GET", path="/")).status == 200
assert send(Request(b'["hi","me"]')).status is None and w.store.mail == [("hi", "me")] and w.sender
assert send(Request(b"x" * 5000)).status == 413
assert send(Request(b"[" * 1000)).status == 400
assert send(Request(b'["a",1]')).status == 400
assert send(Request(b'["\xff",""]')).status == 400
assert send(Request(b'["%s",""]' % (b"a" * 281))).status == 400
assert send(Request(b'["a",""]', origin="http://evil.example")).status == 403
assert send(Request(b'["a",""]', host="evil.example")).status == 403
assert send(Request(method="GET", path="/private")).status == 404
slow = send(Request(b"[", stall=True), steps=6000)
assert slow.closed and not w.requests
assert len(w.store.mail) == 1

# The store is imported only once the firmware has handed it over.
w.store = None
w.tick(None, 0)
assert w.store is None and not w.given
w.on_event(None, 0x4230, 0)
assert w.given
print("ctfmini worker: ok")
