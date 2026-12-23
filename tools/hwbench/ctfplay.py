# SPDX-License-Identifier: Apache-2.0
"""The game over HTTP and the refusals, for ctfbench (CTF22).

Routes, the cookie, the limits and the replies are those of docs/ctf-web.md
and docs/ctf-network.md, and they are written down here only. `connect()`
returns a connected socket, so the tests use a server on the loopback.

The session tokens are secrets. They are in no result.
"""

import json
import secrets
import socket
import time

HOST = "192.168.4.1"
ORIGIN = "http://" + HOST
COOKIE = "ctf"
# The whole site: route -> the file in the package's www folder.
FILES = {"/": "badge.html", "/style.css": "style.css", "/rounds.js": "rounds.js", "/badge.js": "badge.js",
         "/page.js": "page.js"}
BOARD, ME, JOIN, ANSWER = "/api/board", "/api/me", "/api/join", "/api/answer"
ROUNDS = ("lease", "cache", "route")
BODY_MAX = 256  # web.py
HEAD_MAX = 2048  # the server's parser
TARGET_MAX = 256
BODY_WAIT_S = 5  # web.py gives the body this long
HEAD_WAIT_S = 5  # and the server the head
CONNECTIONS = 8  # silent ones; the server keeps 5 requests and 4 lasting clients
HELD_ANSWER_S = 30  # silent connections are cut after 10 to 20 s
WAIT_MAX_MS = 30000  # after three wrong answers
# Nothing of these may exist on the player's network.
UNKNOWN = ("/admin", "/api/admin", "/api/stop", "/api/end", "/api/reset", "/api/messages", "/api/inbox",
           "/api/mail", "/settings.json", "/../settings.json")


def exchange(connect, data, timeout=10.0):
    """Sends data on a fresh connection and reads until the server closes it.
    Returns (status, headers, body) or None if there was no reply."""
    try:
        sock = connect()
    except OSError:
        return None
    try:
        sock.settimeout(timeout)
        sock.sendall(data)
        return read_reply(sock)
    except OSError:
        return None
    finally:
        sock.close()


def read_reply(sock):
    got = b""
    while True:
        head, sep, body = got.partition(b"\r\n\r\n")
        if sep:
            length = _headers(head).get("content-length")
            if length is not None and len(body) >= int(length):
                break
        try:
            chunk = sock.recv(4096)
        except OSError:
            break  # a reset, or nothing in time: what came counts
        if not chunk:
            break
        got += chunk
    head, sep, body = got.partition(b"\r\n\r\n")
    words = head.split(None, 2)
    if not sep or len(words) < 2 or not words[0].startswith(b"HTTP/") or not words[1].isdigit():
        return None
    return int(words[1]), _headers(head), body


def _headers(head):
    out = {}
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        out[name.strip().lower().decode("latin-1")] = value.strip().decode("latin-1")
    return out


def request(method, path, body=b"", headers=(), host=HOST):
    lines = ["%s %s HTTP/1.1" % (method, path), "Host: %s" % host, "Connection: close"]
    lines += ["%s: %s" % h for h in headers]
    if body or method == "POST":
        lines.append("Content-Length: %d" % len(body))
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body


class Player:
    def __init__(self, connect, token=None):
        self.connect = connect
        self.token = secrets.token_hex(16) if token is None else token

    def call(self, method, path, value=None, origin=ORIGIN):
        """(status, the reply's JSON). (None, {}) without a reply."""
        headers = [("Cookie", "%s=%s" % (COOKIE, self.token))] if self.token else []
        if method == "POST" and origin:
            headers.append(("Origin", origin))
        body = b"" if value is None else json.dumps(value).encode()
        r = exchange(self.connect, request(method, path, body, headers))
        if r is None:
            return None, {}
        try:
            return r[0], json.loads(r[2])
        except ValueError:
            return r[0], {}

    def get(self, path):
        return self.call("GET", path)[1]

    def post(self, path, value):
        """A POST, sent again while the badge says busy or that nothing is
        saved yet, as docs/ctf-web.md asks."""
        for _ in range(10):
            status, out = self.call("POST", path, value)
            if out.get("err") not in ("busy", "store"):
                break
            time.sleep(1)
        return out


def wrong(id, answer):
    """A wrong answer of the right form."""
    if id == "lease":  # four different cards, in order
        return [answer[1], answer[0]] + answer[2:]
    top = 3 if id == "cache" else 4
    return [(answer[0] + 1) % top] + answer[1:]


# -- the game ---------------------------------------------------------------


def files(connect, expected):
    """expected maps a route to the bytes of the installed file."""
    bad, sizes = [], {}
    for path, name in FILES.items():
        r = exchange(connect, request("GET", path), timeout=40)
        if r is None or r[0] != 200 or r[2] != expected.get(path):
            bad.append(path)
        else:
            sizes[path] = len(r[2])
    note = "differ or missing: %s" % ", ".join(bad) if bad else "the files of the installed package"
    return [("play.files", "fail" if bad else "pass", note, {"bytes": sizes})]


class Game:
    """Two players and a third, one after the other. rounds is
    apps/ctf/rounds.py, points maps a round to its points."""

    def __init__(self, connect, rounds, points, tag, sleep=time.sleep):
        self.connect, self.rounds, self.points, self.sleep = connect, rounds, points, sleep
        self.nicks = ["bench-a-%s" % tag, "bench-b-%s" % tag]
        self.a, self.b, self.third = Player(connect), Player(connect), Player(connect)
        self.seeds = {}
        self.results = []

    def add(self, case, ok, note="", **data):
        self.results.append((case, "pass" if ok else "fail", note, data))
        return ok

    def answer(self, player, id):
        facts = self.rounds.make(id, int(self.seeds[player.token][id], 16))
        return self.rounds.solve(id, facts)

    def send(self, player, id, answer, seed=None):
        return player.post(ANSWER, {"id": id, "seed": seed or self.seeds[player.token][id], "answer": answer})

    def joined(self, player, nick):
        r = player.post(JOIN, {"nick": nick})
        ch = r.get("ch") or []
        self.seeds[player.token] = {c[0]: c[3] for c in ch}
        return r.get("nick") == nick and r.get("points") == 0 and sorted(self.seeds[player.token]) == sorted(ROUNDS)

    def play(self):
        a, b, third = self.a, self.b, self.third
        ok = self.joined(a, self.nicks[0])
        again = a.post(JOIN, {"nick": self.nicks[0]})
        taken = third.post(JOIN, {"nick": self.nicks[0].upper()})
        ok = self.joined(b, self.nicks[1]) and ok
        self.add("play.join", ok and again.get("nick") == self.nicks[0],
                 "two players with their own cookies, a repeated join keeps the session")
        if not ok:
            return self.results
        self.add("play.taken", taken.get("err") == "taken", "a running name is not handed out", reply=taken.get("err"))
        full = third.post(JOIN, {"nick": "bench-c"})
        self.add("play.third", full.get("err") == "full", "a third player is refused", reply=full.get("err"))
        self.sessions()
        self.wrong_and_wait()
        self.solve_all()
        return self.results

    def sessions(self):
        a, b = self.a, self.b
        answer = self.answer(a, "cache")
        # A's round with B's cookie, and no usable session at all.
        stolen = self.send(b, "cache", answer, seed=self.seeds[a.token]["cache"])
        none = Player(self.connect, token="").call("GET", ME)[1]
        made = Player(self.connect).get(ME)
        mine = b.get(ME)
        self.add("play.sessions",
                 stolen.get("err") == "args" and none.get("err") == "sid" and made.get("err") == "sid"
                 and mine.get("nick") == self.nicks[1] and mine.get("points") == 0,
                 "one player cannot use the other's round, and no cookie or a made-up one has no session",
                 replies=[stolen.get("err"), none.get("err"), made.get("err")])

    def wrong_and_wait(self):
        a = self.a
        right = self.answer(a, "lease")
        bad = [self.send(a, "lease", wrong("lease", right)) for _ in range(3)]
        fourth = self.send(a, "lease", right)
        ms = fourth.get("ms", 0)
        ok = all(r.get("ok") is False and r.get("points") == 0 for r in bad)
        ok = ok and fourth.get("err") == "wait" and 0 < ms <= WAIT_MAX_MS
        if ok:
            self.sleep(ms / 1000.0 + 0.5)
            ok = self.send(a, "lease", right).get("new") is True
        self.add("play.wait", ok, "three wrong answers, then a wait, then the right one counts", wait_ms=ms)

    def solve_all(self):
        a, b = self.a, self.b
        total = sum(self.points[i] for i in ROUNDS)
        ok = True
        for player, ids in ((a, ("cache", "route")), (b, ROUNDS)):
            for id in ids:
                r = self.send(player, id, self.answer(player, id))
                ok = ok and r.get("ok") is True and r.get("new") is True and str(r.get("flag", "")).startswith("CTF{")
        self.add("play.rounds", ok, "both players solved all three rounds")
        repeat = self.send(a, "route", self.answer(a, "route"))
        self.add("play.repeat", repeat.get("ok") is True and repeat.get("new") is False
                 and repeat.get("points") == total, "a repeated answer adds nothing", points=repeat.get("points"))
        seen = [a.get(ME).get("points"), b.get(ME).get("points")]
        self.add("play.scores", seen == [total, total], "each has the points of the settings", points=seen,
                 expected=total)
        rows = Player(self.connect, token="").get(BOARD).get("rows") or []
        mine = [r for r in rows if r[1] in self.nicks]
        ranked = all(x[2] >= y[2] and x[0] <= y[0] for x, y in zip(rows, rows[1:]))
        self.add("play.board", ranked and [r[1:] for r in mine] == [[n, total] for n in self.nicks]
                 and mine[0][0] == mine[1][0],
                 "both on the board without a session, equal points share a rank", rows=len(rows))


# -- refusals -----------------------------------------------------------------


def alive(connect, timeout=10.0):
    """True if the game still answers."""
    r = exchange(connect, request("GET", BOARD), timeout)
    return r is not None and r[0] == 200 and b'"rows"' in r[2]


def refused(reply):
    """No reply at all, or a reply that is not a success."""
    return reply is None or reply[0] >= 400


def status(reply):
    return "no reply" if reply is None else reply[0]


def slow(connect, start, wait_s, clock=time.monotonic):
    """Sends the start of a request and nothing more. Returns the seconds
    until the server closed, or None if it did not within wait_s."""
    try:
        sock = connect()
        sock.settimeout(wait_s)
        sock.sendall(start)
    except OSError:
        return None
    began = clock()
    try:
        while sock.recv(4096):
            pass
    except socket.timeout:
        return None
    except OSError:
        pass  # a reset closes it too
    finally:
        sock.close()
    return round(clock() - began, 1)


def refusals(connect, clock=time.monotonic):
    out = []

    def add(case, ok, note, **data):
        answers = alive(connect, HELD_ANSWER_S)
        if not answers:
            note += "; the game did not answer afterwards"
        out.append((case, "pass" if ok and answers else "fail", note, data))

    def send(*requests):
        replies = [exchange(connect, r) for r in requests]
        return all(refused(r) for r in replies), [status(r) for r in replies]

    ok, got = send(b"nonsense\r\n\r\n",
                   b"GET / HTTP/9.9\r\nHost: " + HOST.encode() + b"\r\n\r\n",
                   b"GET / HTTP/1.1\r\nno colon here\r\n\r\n",
                   b"POST %s HTTP/1.1\r\nHost: %s\r\nContent-Length: many\r\n\r\n" % (JOIN.encode(), HOST.encode()))
    add("refuse.malformed", ok, "four broken requests", replies=got)

    ok, got = send(request("GET", "/", headers=[("X-Fill", "a" * HEAD_MAX)]),
                   request("GET", "/" + "a" * TARGET_MAX))
    add("refuse.oversized-head", ok, "a head and a path over the server's limits", replies=got)

    body = json.dumps({"nick": "a" * BODY_MAX}).encode()
    ok, got = send(request("POST", JOIN, body, [("Origin", ORIGIN), ("Cookie", "%s=%s" % (COOKIE, "0" * 32))]))
    add("refuse.oversized-body", ok, "a body of %d bytes, the limit is %d" % (len(body), BODY_MAX), replies=got)

    head = b"GET / HTTP/1.1\r\nHost: " + HOST.encode() + b"\r\n"
    took = slow(connect, head, HEAD_WAIT_S + 20, clock)
    add("refuse.slow-head", took is not None and took <= HEAD_WAIT_S + 3, "a head that never ends is cut",
        closed_after_s=took, limit_s=HEAD_WAIT_S)

    part = request("POST", JOIN, b"x" * 100, [("Origin", ORIGIN)])[:-90]
    took = slow(connect, part, BODY_WAIT_S + 25, clock)
    add("refuse.slow-body", took is not None and took <= BODY_WAIT_S + 3, "a body that stops is cut",
        closed_after_s=took, limit_s=BODY_WAIT_S)

    held = []
    try:
        for _ in range(CONNECTIONS):
            try:
                held.append(connect())
            except OSError:
                break
        began = clock()
        answered = alive(connect, HELD_ANSWER_S)
        took = round(clock() - began, 1)
    finally:
        for sock in held:
            sock.close()
    add("refuse.connections", answered, "a request is served beside silent connections",
        opened=len(held), answered_after_s=took if answered else None)

    player = Player(connect)
    replies = [player.call(m, p, {} if m == "POST" else None) for p in UNKNOWN for m in ("GET", "POST")]
    codes = sorted({str(s) for s, _ in replies})
    add("refuse.unknown", all(s is None or s >= 400 for s, _ in replies),
        "no route for administration, messages or other files", tried=len(replies), statuses=codes)

    nick = {"nick": "bench-x"}
    got = [player.call("POST", JOIN, nick, origin=None)[0],
           player.call("POST", JOIN, nick, origin="http://game.example")[0],
           status(exchange(connect, request("GET", BOARD, host="game.example"))),
           player.call("POST", BOARD, {})[0]]
    add("refuse.host-origin", got == [403, 403, 403, 405],
        "no Origin, a foreign one, a foreign Host and a wrong method", statuses=got)
    return out
