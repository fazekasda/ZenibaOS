# SPDX-License-Identifier: Apache-2.0
#
# The badge's own network and the game over HTTP, a part of the CTF's worker
# (docs/ctf-web.md). rise() brings the network up, one step at a time, and
# fall() takes it down. Off means that znet.info() says so, never that a call
# returned. turn() works on the requests and never waits for a client. Every
# request that it takes in is answered or closed, also when memory runs out.
#
# As in worker.py, everything is imported here, and a step that runs out of
# memory has changed nothing and is made again.
import json
import os
import time

import _zeniba as z

import live

try:
    import znet
except ImportError:
    znet = None  # an image without the network
if not hasattr(znet, "claim_radio"):
    znet = None  # an image without the radio

HOST = "192.168.4.1"
URL = "http://" + HOST + "/"
HOSTS = (HOST, HOST + ":80")
ORIGIN = "http://" + HOST

EAGAIN, EBUSY, EPERM, EIO = 11, 16, 1, 5
DRIVER = 8  # the cause in znet.info() of a radio that failed
PAUSE_MS = 1000  # before a step of the start is made again
TRIES = 5  # of each step of the start
UP_TRIES = 10  # looks at a network that is starting

ITEMS = 5  # requests at once, as many as the server has places
BODY_MAX = 256
# A message: the page sends at most 849 bytes (docs/ctf-web.md).
MESSAGE_MAX = 1024
NOTE_MAX, CONTACT_MAX = 280, 120  # bytes in UTF-8, as the store takes them
READ_MS = 5000  # for the body of a request
ACT_MS = 5000  # to act on it, while memory is short
ANSWER_MS = 10000  # for the store to save an award
WRITE_MS = 30000  # for a reply
PIECE = 1024  # of a reply: the most reply() and write() take
TURN_MS = 5  # between two pieces

# Easy to type on a phone and to tell apart. There are 32, so 5 bits each.
LETTERS = "abcdefghijkmnpqrstuvwxyz23456789"
KEY_LENGTH = 12

TEXT = "text/plain; charset=us-ascii"
HTML, CSS, JS = "text/html; charset=utf-8", "text/css; charset=utf-8", "text/javascript; charset=utf-8"
JSON = "application/json"
# The whole site: no name from a request ever becomes the name of a file.
PAGES = {"/": ("badge.html", HTML), "/style.css": ("style.css", CSS), "/rounds.js": ("rounds.js", JS),
         "/badge.js": ("badge.js", JS), "/page.js": ("page.js", JS)}
FILES = [name for name, kind in PAGES.values()]
# The game, and the message to the wearer. No route reads a message.
MESSAGE = "/api/message"
ROUTES = {"/api/board": "GET", "/api/me": "GET", "/api/join": "POST", "/api/answer": "POST", MESSAGE: "POST"}

READ, ACT, WAIT, WRITE = 0, 1, 2, 3
HEADED = 4  # a reply to HEAD with a length, which write() still has to see out
# Joins that have given a session are kept, so that a copy that arrives late
# cannot bring back a session that was ended on the badge.
SPENT = 8
ENDED = {"err": "ended"}

# Made once: "except (A, B)" makes its tuple when the exception arrives. If that
# fails, a page that the store gives only once is lost.
REFUSED = (OSError, ValueError)

_ticks = time.ticks_ms


def no_memory(e):
    """Whether e says that memory ran out. MicroPython then leaves out the
    arguments of whatever exception it had to raise."""
    return isinstance(e, MemoryError) or not e.args


BUSY = "the radio is busy"


def missing():
    """Why the network cannot be started, or None. BUSY passes."""
    if znet is None:
        return "hotspot not in this image"
    try:
        if znet.capabilities()["hotspot_protected"]:
            return None
        return "hotspot not in this image"
    except OSError as e:
        if no_memory(e):
            raise
        return BUSY if e.args[0] == EBUSY else "the radio does not work"


def live_ready():
    """Whether the image has what the live rounds need."""
    return znet is not None and hasattr(znet, "udp_listen")


def seed_of(text):
    """The number of 8 lowercase hex digits, or None."""
    if len(text) != 8 or [c for c in text if c not in "0123456789abcdef"]:
        return None
    return int(text, 16)


def token_of(cookies):
    """The session token in a Cookie header, or None."""
    for part in (cookies or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == "ctf" and len(value) == 32 and not [c for c in value if c not in "0123456789abcdef"]:
            return value
    return None


class Item:
    """A request until its reply is written."""

    def __init__(self, req):
        self.req = req
        self.body = None  # made for its path, and dropped once acted on
        self.n = 0
        self.stage = READ
        self.due = time.ticks_add(_ticks(), READ_MS)
        self.status, self.kind = 200, JSON
        self.late = False  # its answer has had one more deadline
        self.out = None  # the reply as a dict
        self.data = None  # or as bytes
        self.headers = ()  # of a round's reply
        self.head = False  # it answers a HEAD with the length of its data
        self.at = 0

    def answer(self, out):
        """From the worker, once the store has done its work or refused."""
        if self.out is None:
            self.out = out


class Web:
    def __init__(self, worker, errors, playable):
        self.w = worker
        self.err = errors
        self.playable = playable  # a function of a challenge ID
        self.live = live.Live(worker)
        self.radio = self.server = self.watch = self.key = None
        self.up = False  # requests are served
        self.falling = False  # the network has to go and was not yet seen down
        self.phase = self.epoch = self.tries = self.n = 0
        self.stored = False  # the store failed and not the radio
        self.files = {}
        self.items = []
        self.timer = False
        self.tokens = [None, None]  # of the sessions in sids
        self.sids = [0, 0]
        self.spent = [None] * SPENT  # their "n", a ring
        self.spot = 0

    # ---- the network ----

    def begin(self):
        self.phase = self.tries = self.n = 0
        self.stored = False

    def rise(self, s, store):
        """The next step of the start: True when requests can come, a text if
        it failed, None while the store reads a page, or the time after which
        to call again."""
        try:
            return self.climb(s, store)
        except REFUSED as e:
            if no_memory(e):
                raise
            # The ports are tried again only after EIO (docs/ctf-live-rounds.md).
            if self.phase == 5 and e.args[0] == EIO or self.phase != 5 and (
                    self.phase != 3 and e.args[0] == EBUSY or self.phase == 4):
                self.tries += 1
                if self.tries < TRIES:
                    return PAUSE_MS
            if self.phase == 3:
                self.stored = True
                return "cannot read the pages"
            return "the radio refused" if self.phase < 4 else "the server did not start"

    def climb(self, s, store):
        if self.phase == 0:
            if self.radio is not None and not self.down():
                return "the radio did not go down"
            if self.watch is None:
                self.watch = znet.watch(self.woken)
            self.radio = znet.claim_radio(takeover=True)
            self.phase = 1
        if self.phase == 1:
            # A call that raised EBUSY may still have run. A network that is
            # coming up keeps its key, and every call of a start has the same.
            if znet.info()["mode"] != znet.MODE_HOTSPOT:
                if self.key is None:
                    self.key = "".join([LETTERS[b & 31] for b in os.urandom(KEY_LENGTH)])
                self.radio.hotspot(s.ssid, key=self.key, channel=s.channel)
            self.phase, self.tries = 2, 0
        if self.phase == 2:
            i = znet.info()
            if i["mode"] != znet.MODE_HOTSPOT or i["phase"] != znet.PHASE_UP:
                self.tries += 1
                if i["mode"] == znet.MODE_OFF or self.tries >= UP_TRIES:
                    failed = i["mode"] == znet.MODE_OFF and i["cause"] == DRIVER
                    return "the radio failed, the USB log says why" if failed else "the network did not start"
                return PAUSE_MS
            self.epoch = i["epoch"]
            self.phase = 3
        if self.phase == 3:
            for name in FILES:
                if name not in self.files:
                    return self.load(name, store)
            self.phase, self.tries = 4, 0
        if self.phase == 4:
            self.server = znet.http_listen(80, 4)
            self.phase, self.tries = 5, 0
        if live_ready():
            self.live.listen(znet)
        self.up = True
        self.look()  # the network may have gone while the pages were read
        return self.up or "the hotspot went down"

    def load(self, name, store):
        try:
            if not self.n:
                self.n = store.page(name)
                return None
            data = store.result(self.n)
        except OSError as e:
            if not no_memory(e) and e.args[0] in (EAGAIN, EBUSY):
                return None
            raise
        self.n = 0
        if data is None:
            self.stored = True
            return name + " is missing"
        self.files[name] = data
        return 0

    def look(self):
        """Ends the network's part if the network is no longer the one that
        was started. Nothing starts it again but the wearer."""
        i = znet.info()
        if i["mode"] != znet.MODE_HOTSPOT or i["phase"] != znet.PHASE_UP or i["epoch"] != self.epoch:
            w = self.w
            if w.state == "on":
                w.open, w.why = False, "the hotspot went down"
                w.rev += 1
            self.fall()

    def fall(self):
        """Takes everything down. True once that was seen. Otherwise tick()
        goes on trying."""
        self.up = False
        self.falling = True
        return self.down()

    def down(self):
        self.live.close()
        self.items.clear()
        self.tokens[0] = self.tokens[1] = None
        if self.server is not None and not self.server.closed:
            self.server.close()
        refused = False
        if self.radio is not None:
            try:
                self.radio.off()
            except OSError as e:
                if no_memory(e):
                    raise
                # Without the right to the radio, the firmware has ended the
                # network. After any other refusal it may still come.
                refused = e.args[0] != EPERM
        if refused or not self.is_down():
            return False
        if self.radio is not None:
            try:
                self.radio.release()
            except OSError as e:
                if no_memory(e):
                    raise
        self.radio = self.server = self.key = None
        self.falling = False
        return True

    def is_down(self):
        if znet is None:
            return True
        # A station is not the CTF's. off() leaves it alone if the hotspot was
        # never started.
        i = znet.info()
        if self.radio is None or i["mode"] == znet.MODE_STATION:
            return i["mode"] != znet.MODE_HOTSPOT
        return i["mode"] == znet.MODE_OFF and i["phase"] == znet.PHASE_DOWN

    def row(self, on):
        """The row of ready."""
        if self.falling:
            return ["Radio", False, "did not go down"]
        if self.up:
            return ["Radio", True, "hotspot is on"]
        return ["Radio", not on, "hotspot went down" if on else "off"]

    def tick(self):
        if self.falling:
            self.down()
        elif self.up:
            self.look()

    def woken(self, ctx, handle):
        return self.w.go()

    def turned(self, ctx, handle):
        self.timer = False
        return self.w.go()

    # ---- requests ----

    def turn(self):
        """Works on every request as far as it goes without waiting. True if
        the worker got a job for the store."""
        if not self.up or self.w.state != "on":
            return False
        jobs = len(self.w.jobs)
        soon = link = False
        # If events() raises, the firmware has put its records back and calls
        # again (znet_events() in modznet.c). Once it has returned, a request
        # is only here, so a lack of memory must not end this loop: admit() and
        # close() take it.
        for e in znet.events(self.watch):
            if e.kind != znet.REQUEST:
                link = True
            elif e.source is not self.server or not self.admit(e.value):
                self.close(e.value)
        soon = self.live.turn() or soon
        for item in self.items[:]:
            end = self.advance(item)
            soon = soon or end is None or item.stage >= WRITE and not end
            if end:
                self.items.remove(item)
        if soon:
            self.later()
        # Last, as it can run out of memory. tick() looks again.
        if link:
            self.look()
        return len(self.w.jobs) > jobs

    def admit(self, req):
        """Takes a request in. False if it has to be refused."""
        try:
            if len(self.items) >= ITEMS:
                self.reap()
            if len(self.items) < ITEMS:
                self.items.append(Item(req))
                return True
        except Exception as e:  # noqa: BLE001
            if not no_memory(e):
                raise
        return False

    def reap(self):
        """Lets go of the requests that are done or whose client has gone."""
        for item in self.items[:]:
            if self.gone(item) or self.advance(item):
                self.items.remove(item)

    def gone(self, item):
        """Whether the client of a request without a reply has gone. step()
        does not look while the store has the request."""
        if item.stage < WRITE:
            try:
                item.req.method
            except OSError as e:
                return not no_memory(e)
        return False

    def close(self, req):
        """Closes a request that gets no Item."""
        try:
            req.close()
        except Exception as e:  # noqa: BLE001
            # In the firmware close() allocates nothing and raises only the
            # OSError of a request that is gone. So no memory here says the
            # same: there was none for that error.
            if not isinstance(e, OSError) and not no_memory(e):
                raise

    def advance(self, item):
        """step(), and what its errors mean. True once the request can be
        let go, None if memory ran out."""
        try:
            return self.step(item)
        except Exception as e:  # noqa: BLE001
            if no_memory(e):
                return None
            if isinstance(e, OSError):
                return True  # the client has gone
            raise

    def later(self):
        """Has the worker go on in a moment, without an event."""
        if not self.timer:
            z.after(TURN_MS, self.turned)
            self.timer = True

    def step(self, item):
        """True once nothing is left to do for the request."""
        # No stage is made again for ever, whatever fails in it.
        if time.ticks_diff(_ticks(), item.due) >= 0:
            if item.stage != WAIT or item.late:
                item.req.close()
                return True
            # The store's time is over. What it has said is still sent, or
            # "busy" if it has said nothing, with one more deadline for that.
            item.late, item.due = True, time.ticks_add(_ticks(), ACT_MS)
            if item.out is None:
                item.out = self.err["busy"]
        while item.stage == READ:
            if item.body is None:
                try:
                    most = MESSAGE_MAX if item.req.path == MESSAGE else BODY_MAX
                except UnicodeError:  # act() refuses it
                    most = BODY_MAX
                item.body = bytearray(most + 1)
            if item.n == len(item.body):
                item.req.close()
                return True
            n = item.req.readinto(memoryview(item.body)[item.n:])
            if n is None:
                return False
            due = time.ticks_add(_ticks(), ACT_MS)
            item.n += n
            if n == 0:
                item.stage, item.due = ACT, due
        if item.stage == ACT:
            due = time.ticks_add(_ticks(), ANSWER_MS)
            try:
                item.out = self.act(item)
            except UnicodeError:  # it has no arguments and is no lack of memory
                item.out = self.refuse(item, 400, "args")
            item.body = None  # a message's text does not stay here
            item.stage, item.due = WAIT, due
        if item.stage == WAIT:
            if item.data is None:
                if item.out is None:
                    return False
                item.data = json.dumps(item.out).encode()
            due = time.ticks_add(_ticks(), WRITE_MS)
            if item.head:
                item.req.reply(item.status, length=len(item.data), content_type=item.kind, headers=item.headers)
                item.data = None
                item.stage, item.due = HEADED, due
            elif len(item.data) <= PIECE:
                item.req.reply(item.status, item.data, content_type=item.kind, headers=item.headers)
                return True
            else:
                item.req.reply(item.status, length=len(item.data), content_type=item.kind)
                item.stage, item.due = WRITE, due
        if item.stage == HEADED:
            # Until this raises EBADF, which says that the head is out, the
            # request has to be kept. Dropped earlier, the client gets nothing.
            item.req.write(b"")
            return False
        item.at += item.req.write(memoryview(item.data)[item.at:item.at + PIECE])
        return item.at == len(item.data)

    def refuse(self, item, status, code):
        item.status = status
        return self.err[code]

    def act(self, item):
        """The reply as a dict. None if it is in item.data, or if the worker
        answers later."""
        req = item.req
        path, method = req.path, req.method
        if live_ready() and (path.startswith("/ranges/") or path.startswith("/zones/")):
            return self.round_page(item, path, method)
        page = PAGES.get(path)
        want = "GET" if page else ROUTES.get(path)
        if want is None:
            return self.refuse(item, 404, "unknown")
        if method != want:
            return self.refuse(item, 405, "args")
        # A name that somebody else points at the badge is refused, and so is a
        # change that the page of another site sends.
        if req.header("host") not in HOSTS or want == "POST" and req.header("origin") != ORIGIN:
            return self.refuse(item, 403, "denied")
        if page:
            item.kind = page[1]
            item.data = self.files[page[0]]
            return None
        if path == "/api/board":
            return self.board()
        if path == "/api/me":
            return self.me(self.slot(token_of(req.header("cookie"))))
        try:
            value = json.loads(bytes(item.body[:item.n]))
        except ValueError as e:
            if no_memory(e):
                raise
            value = None
        if type(value) is not dict:
            return self.refuse(item, 400, "args")
        if path == MESSAGE:  # no session: a visitor may leave one
            return self.message(item, value)
        token = token_of(req.header("cookie"))
        if path == "/api/join":
            return self.join(token, value.get("nick"), value.get("n"))
        return self.submit(item, self.slot(token), value)

    def round_page(self, item, path, method):
        """The two live rounds that are played over HTTP, without a cookie."""
        req = item.req
        if req.header("host") not in HOSTS:
            return self.refuse(item, 403, "denied")
        if path.startswith("/zones/"):
            if method != "GET":
                return self.refuse(item, 405, "args")
            text = self.live.page(path[7:])
            if text is None:
                return self.refuse(item, 404, "unknown")
            item.kind, item.data = TEXT, text.encode()
            return None
        seed = seed_of(path[8:])
        round_ = None if seed is None else self.live.find("ranges", seed)
        if round_ is None:
            return self.refuse(item, 404, "unknown")
        item.status, body, item.kind, item.headers = round_.reply(method, req.header)
        item.head = method == "HEAD" and item.status == 200
        item.data = body
        return None

    def slot(self, token):
        """The place of the token's session, or None. The session is over when
        its place is empty or has another one."""
        for i in (0, 1):
            if token is not None and self.tokens[i] == token and self.sids[i] and self.sids[i] == self.w.sids[i]:
                return i
        return None

    def board(self):
        n, rows = self.w.game.board(0, 64)
        return {"season": self.w.settings.season, "open": self.w.open, "rows": rows,
                "messages": self.w.accept and hasattr(self.w.store, "mail_append")}

    def message(self, item, value):
        """Only what the store cannot do itself: browsers and clients end lines
        in three ways, and the limits are those of the text after that."""
        note, contact, sub = value.get("note"), value.get("contact"), value.get("sub")
        if type(note) is not str or type(contact) is not str or type(sub) is not str:
            return self.err["args"]
        note = note.replace("\r\n", "\n").replace("\r", "\n")
        if len(note.encode()) > NOTE_MAX or len(contact.encode()) > CONTACT_MAX:
            return self.err["args"]
        return self.w.message(item, note, contact, sub)

    def me(self, i):
        if i is None:
            return self.err["sid"]
        w, sid = self.w, self.sids[i]
        ch = [[id, points, done, "%08x" % w.game.seed(sid, id)]
              for id, points, done in w.game.progress(sid) if self.playable(id)]
        return {"nick": w.names[i], "points": w.points(sid, w.names[i]), "ch": ch}

    def join(self, token, nick, n):
        """The browser made the token before it asked. So it can ask again if
        the reply is lost, and gets the session it has. n names one try of the
        page, so a copy of a try that has had its session gets no other one."""
        if token is None:
            return self.err["sid"]
        i = self.slot(token)
        if i is None:
            if type(n) is not str or len(n) > 32:
                n = None
            if n is not None and n in self.spent:
                return ENDED
            r = self.w.join(nick)
            if "err" in r:
                return r
            i = self.w.sids.index(r["sid"])
            self.tokens[i], self.sids[i] = token, r["sid"]
            if n is not None:
                self.spent[self.spot], self.spot = n, (self.spot + 1) % SPENT
        return self.me(i)

    def submit(self, item, i, value):
        if i is None:
            return self.err["sid"]
        id, sid = value.get("id"), self.sids[i]
        seed = self.w.game.seed(sid, id)
        if type(seed) is str:
            return self.err[seed]
        if not self.playable(id):
            return self.err["off"]
        # An answer to a round of another session is no wrong try.
        if value.get("seed") != "%08x" % seed:
            return self.err["args"]
        answer = value.get("answer")
        if id not in live.LIVE:
            return self.w.submit(item, sid, id, "pick", answer)
        if type(answer) is not str:
            return self.err["args"]
        # The game counts the tries. It takes the round's seed for a right
        # answer, and no seed is below 0.
        right = self.live.round(sid, id, seed).check(answer)
        return self.w.submit(item, sid, id, "solved", seed if right else -1)
