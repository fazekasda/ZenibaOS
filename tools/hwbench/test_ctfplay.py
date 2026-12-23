# SPDX-License-Identifier: Apache-2.0
"""ctfplay against a small fake badge on the loopback, with the game's own
rounds (apps/ctf/rounds.py)."""

import json
import socket
import socketserver
import sys
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "apps" / "ctf"))

import ctfplay  # noqa: E402
import rounds  # noqa: E402

POINTS = {"lease": 10, "cache": 15, "route": 20}
PAGES = {route: ("page " + name).encode() for route, name in ctfplay.FILES.items()}


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        badge = self.server.badge
        self.request.settimeout(0.3)  # an unfinished request is cut
        got = b""
        try:
            while b"\r\n\r\n" not in got:
                chunk = self.request.recv(4096)
                if not chunk:
                    return
                got += chunk
                if len(got) > ctfplay.HEAD_MAX and not badge.sloppy:
                    return
            head, _, body = got.partition(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            words = lines[0].split()
            headers = {k.lower(): v.strip() for k, _, v in (x.partition(":") for x in lines[1:])}
            if len(words) != 3 or words[2] != "HTTP/1.1":
                return self.reply(400, {"err": "args"})
            size = headers.get("content-length", "0")
            if not size.isdigit() or int(size) > ctfplay.BODY_MAX and not badge.sloppy:
                return
            while len(body) < int(size):
                chunk = self.request.recv(4096)
                if not chunk:
                    return
                body += chunk
        except socket.timeout:
            return
        if len(words[1]) > ctfplay.TARGET_MAX and not badge.sloppy:
            return self.reply(414, {})
        with badge.lock:
            self.reply(*badge.act(words[0], words[1], headers, body))

    def reply(self, status, out):
        data = out if isinstance(out, bytes) else json.dumps(out).encode()
        try:
            self.request.sendall(b"HTTP/1.1 %d X\r\nContent-Length: %d\r\n\r\n%s" % (status, len(data), data))
        except OSError:
            pass


class FakeBadge:
    def __init__(self, sloppy=False):
        self.sloppy = sloppy  # accepts what is over the limits
        self.lock = threading.Lock()
        self.players = {}  # token -> {"nick", "done", "wrong"}
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.badge = self
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def connect(self):
        return socket.create_connection(self.server.server_address, 5)

    def seed(self, token, id):
        return "%08x" % rounds.fnv(token + id)

    def points(self, p):
        return sum(POINTS[i] for i in p["done"])

    def me(self, token):
        p = self.players[token]
        return {"nick": p["nick"], "points": self.points(p),
                "ch": [[i, POINTS[i], i in p["done"], self.seed(token, i)] for i in POINTS]}

    def act(self, method, path, headers, body):
        want = "GET" if path in PAGES else {ctfplay.BOARD: "GET", ctfplay.ME: "GET", ctfplay.JOIN: "POST",
                                            ctfplay.ANSWER: "POST"}.get(path)
        if want is None:
            return 404, {"err": "unknown"}
        if method != want:
            return 405, {"err": "args"}
        if headers.get("host") != ctfplay.HOST or want == "POST" and headers.get("origin") != ctfplay.ORIGIN:
            return 403, {"err": "denied"}
        if path in PAGES:
            return 200, PAGES[path]
        if path == ctfplay.BOARD:
            ordered = sorted(self.players.values(), key=lambda p: (-self.points(p), p["nick"]))
            scores = [self.points(p) for p in ordered]
            return 200, {"rows": [[scores.index(self.points(p)) + 1, p["nick"], self.points(p)] for p in ordered]}
        token = headers.get("cookie", "").partition("ctf=")[2]
        if path == ctfplay.ME:
            return (200, self.me(token)) if token in self.players else (200, {"err": "sid"})
        value = json.loads(body)
        if path == ctfplay.JOIN:
            nick = value["nick"]
            if token not in self.players:
                if nick.lower() in [p["nick"].lower() for p in self.players.values()]:
                    return 200, {"err": "taken"}
                if len(self.players) >= 2:
                    return 200, {"err": "full"}
                self.players[token] = {"nick": nick, "done": set(), "wrong": 0}
            return 200, self.me(token)
        p, id = self.players.get(token), value["id"]
        if p is None:
            return 200, {"err": "sid"}
        if value["seed"] != self.seed(token, id):
            return 200, {"err": "args"}
        if p["wrong"] >= 3:
            p["wrong"] = 0
            return 200, {"err": "wait", "ms": 20}
        if value["answer"] != rounds.solve(id, rounds.make(id, int(value["seed"], 16))):
            p["wrong"] += 1
            return 200, {"ok": False, "points": self.points(p)}
        new = id not in p["done"]
        p["done"].add(id)
        return 200, {"ok": True, "new": new, "points": self.points(p), "flag": "CTF{%s}" % id}


class Case(unittest.TestCase):
    def badge(self, sloppy=False):
        badge = FakeBadge(sloppy)
        self.addCleanup(badge.close)
        return badge

    def test_page_files(self):
        badge = self.badge()
        self.assertEqual(ctfplay.files(badge.connect, PAGES)[0][1], "pass")
        other = dict(PAGES)
        other["/page.js"] = b"old"
        self.assertEqual(ctfplay.files(badge.connect, other)[0][1], "fail")

    def test_a_whole_game(self):
        badge = self.badge()
        waits = []
        game = ctfplay.Game(badge.connect, rounds, POINTS, "t1", waits.append)
        rows = game.play()
        self.assertEqual([r for r in rows if r[1] != "pass"], [])
        self.assertEqual([r[0] for r in rows], ["play.join", "play.taken", "play.third", "play.sessions",
                                                "play.wait", "play.rounds", "play.repeat", "play.scores",
                                                "play.board"])
        self.assertEqual(waits, [0.52])
        for player in (game.a, game.b, game.third):
            self.assertNotIn(player.token, json.dumps(rows))

    def test_a_game_that_cannot_be_joined(self):
        badge = self.badge()
        badge.players = {"x": {"nick": "x", "done": set(), "wrong": 0}, "y": {"nick": "y", "done": set(), "wrong": 0}}
        rows = ctfplay.Game(badge.connect, rounds, POINTS, "t2", lambda s: None).play()
        self.assertEqual([(r[0], r[1]) for r in rows], [("play.join", "fail")])

    def test_refusals(self):
        rows = ctfplay.refusals(self.badge().connect)
        self.assertEqual([r for r in rows if r[1] != "pass"], [])
        self.assertEqual(len(rows), 8)

    def test_a_badge_that_accepts_too_much_fails(self):
        got = {r[0]: r[1] for r in ctfplay.refusals(self.badge(sloppy=True).connect)}
        self.assertEqual(got["refuse.oversized-head"], "fail")

    def test_a_dead_badge_fails_every_case(self):
        def nobody():
            raise ConnectionRefusedError

        self.assertEqual({r[1] for r in ctfplay.refusals(nobody)}, {"fail"})

    def test_wrong_answers_differ(self):
        for id in ctfplay.ROUNDS:
            for seed in range(20):
                right = rounds.solve(id, rounds.make(id, seed))
                bad = ctfplay.wrong(id, right)
                self.assertNotEqual(bad, right)
                self.assertEqual(len(bad), len(right))


if __name__ == "__main__":
    unittest.main()
