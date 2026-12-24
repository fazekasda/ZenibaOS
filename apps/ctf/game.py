# SPDX-License-Identifier: Apache-2.0
#
# Sessions, awards and ranking of the CTF (docs/ctf-interfaces.md, with notes
# for the caller in docs/ctf-game.md). Rules only: the worker saves the awards
# and passes the time and the random numbers in.
#
# An award is in one of three states for a nickname and a challenge: open,
# waiting for the store, or done. Points count from done on, and done is final.

import rounds

M32 = 0xFFFFFFFF
TICKS = 0x3FFFFFFF  # ticks_ms wraps at 2^30 on the badge
NICK_MAX = 16
WRONG_MAX = 3
WAIT_MS = 30000
IDLE_MAX = 16  # remembered nicknames without a session or an award


class Player:
    def __init__(self, name):
        self.name = name
        self.live = False  # has a session
        self.done = ()  # challenge IDs
        self.waiting = ()  # challenge IDs whose award is with the store
        self.points = 0
        self.wrong = {}  # {id: (wrong submissions since the last wait, time of the last one)}


class Session:
    def __init__(self, player):
        self.player = player
        self.seeds = {}
        self.facts = {}  # {id: facts of the round}, as making a round is slow
        self.right = {}  # {id: (code, answer)}


def trimmed(nick):
    """The nickname without outer spaces, or None if it is not allowed."""
    if type(nick) is not str:
        return None
    nick = nick.strip(" ")
    if not 1 <= len(nick) <= NICK_MAX or [c for c in nick if not " " <= c <= "~"]:
        return None
    return nick


def well_formed(id, kind, value):
    """Whether the types fit. What a well-formed value says is right or wrong."""
    # "is", because a class can bring its own == through a metaclass.
    if type(kind) is not str:
        return False
    if id not in rounds.PHONE:
        return kind == "solved" and type(value) is int
    if kind == "code":
        return type(value) is str
    # True == 1 and 1.0 == 1, but neither is an answer.
    return kind == "pick" and (type(value) is list or type(value) is tuple) and \
        not [n for n in value if type(n) is not int]


class Game:
    def __init__(self, settings, season, rand):
        self._rules = settings.rules()
        self._points = dict([(id, points) for id, points in self._rules])
        self._slots = settings.maxPlayers
        self._hotspot = settings.mode == "hotspot"
        self._rand = rand
        self._sid = 0  # the last one given out
        self._sessions = {}  # by session ID
        self._players = {}  # by nickname in lower case
        self._ranking = None  # the whole board, until the points change
        self.reload(season)

    def join(self, nick):
        nick = trimmed(nick)
        if nick is None:
            return "nick"
        p = self._players.get(nick.lower())
        if p and p.live:
            return "taken"
        if len(self._sessions) >= self._slots:
            return "full"
        if not p:
            self._forget()
            p = self._player(nick)
        # Memory can run out at any allocation, so here and below the reply is
        # made first and the state changes last: the call can be made again.
        sid = self._sid + 1
        reply = sid, p.name, p.points
        self._sessions[sid] = Session(p)
        self._sid = sid
        p.live = True
        return reply

    def end(self, sid):
        s = self._session(sid)
        if not s:
            return "sid"
        s.player.live = False
        del self._sessions[sid]

    def seed(self, sid, id):
        s = self._session(sid)
        if not s:
            return "sid"
        if not self._on(id):
            return "off"
        return self._seed(s, id)

    def find(self, id, seed):
        """The session whose seed for a challenge this is, or None. It draws
        no seed: one that nobody was told names no session."""
        for sid, s in self._sessions.items():
            if s.seeds.get(id) == seed:
                return sid
        return None

    def facts(self, sid, id):
        """The facts of a round whose seed the session has been given."""
        return self._facts(self._session(sid), id)

    def submit(self, sid, id, kind, value, now_ms):
        s = self._session(sid)
        if not s:
            return "err", "sid"
        if not self._on(id):
            return "err", "off"
        if not well_formed(id, kind, value):
            return "err", "args"
        p = s.player
        if id in p.done:
            return ("done",)
        if id in p.waiting:
            return "err", "busy"
        wrong, since = p.wrong.get(id, (0, 0))
        if wrong >= WRONG_MAX:
            gone = (now_ms - since) & TICKS
            if gone < WAIT_MS:
                return "wait", WAIT_MS - gone
            wrong = 0
        if not self._right(s, id, kind, value):
            p.wrong[id] = (wrong + 1, now_ms)
            return ("wrong",)
        reply = "award", p.name, id
        p.waiting += (id,)
        return reply

    def committed(self, nick, id):
        nick = trimmed(nick)
        if nick is not None and type(id) is str and id in self._points:
            self._add(self._player(nick), id)

    def failed(self, nick, id):
        nick = trimmed(nick)
        p = self._players.get(nick.lower()) if nick else None
        if p:
            p.waiting = tuple([i for i in p.waiting if i != id])

    def reload(self, season):
        if season["rules"] is not None and season["rules"] != self._rules:
            raise ValueError("season")
        for nick, ids in season["players"]:
            p = self._player(nick)
            for id in ids:
                self._add(p, id)

    def board(self, offset, limit):
        if type(offset) is not int or type(limit) is not int or offset < 0 or limit < 0:
            return "args"
        if self._ranking is None:
            self._ranking = self._rank()
        total = len(self._ranking)
        offset = min(offset, total)  # a slice of a very large number raises on the badge
        return total, [list(row) for row in self._ranking[offset:offset + min(limit, total)]]

    def progress(self, sid):
        s = self._session(sid)
        if not s:
            return "sid"
        return [[id, points, id in s.player.done] for id, points in self._rules]

    def _session(self, sid):
        # True and 1.0 would find session 1.
        return self._sessions.get(sid) if type(sid) is int else None

    def _on(self, id):
        # A live round needs the badge's own network.
        return type(id) is str and id in self._points and (self._hotspot or id in rounds.PHONE)

    def _player(self, nick):
        key = nick.lower()
        if key not in self._players:
            self._players[key] = Player(nick)
        return self._players[key]

    def _forget(self):
        # Bounds the memory over a long run. A nickname that is forgotten here
        # loses its wrong submissions and its spelling, never an award.
        idle = [key for key, p in self._players.items() if not (p.live or p.done or p.waiting)]
        if len(idle) >= IDLE_MAX:
            for key in idle:
                del self._players[key]

    def _add(self, p, id):
        points = self._points[id]
        waiting = tuple([i for i in p.waiting if i != id])
        if id not in p.done:
            p.done += (id,)
            p.points += points
            self._ranking = None
        p.waiting = waiting

    def _seed(self, s, id):
        if id not in s.seeds:
            seed = self._rand() & M32
            # With one seed, two players could use each other's codes. There
            # is only one other session, so the next number is free.
            if seed in [o.seeds.get(id) for o in self._sessions.values()]:
                seed = (seed + 1) & M32
            s.seeds[id] = seed
        return s.seeds[id]

    def _facts(self, s, id):
        # Made once, and gone with the session.
        if id not in s.facts:
            s.facts[id] = rounds.make(id, self._seed(s, id))
        return s.facts[id]

    def _right(self, s, id, kind, value):
        seed = self._seed(s, id)
        if kind == "solved":
            return value == seed
        if id not in s.right:
            answer = rounds.solve(id, self._facts(s, id))
            s.right[id] = (rounds.code(id, seed, answer), answer)
        code, answer = s.right[id]
        return value == code if kind == "code" else list(value) == answer

    def _rank(self):
        # Only players with an award, as after a restart. The key is unique,
        # so the order does not depend on the sort being stable.
        order = sorted([(-p.points, key, p.name) for key, p in self._players.items() if p.done])
        rows = []
        for n, (minus, key, name) in enumerate(order):
            rank = rows[-1][0] if rows and rows[-1][2] == -minus else n + 1
            rows.append((rank, name, -minus))
        return rows
