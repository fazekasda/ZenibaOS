# SPDX-License-Identifier: Apache-2.0
#
# The CTF's worker: the IPC service "ctf" (docs/ctf-interfaces.md, with notes
# for its clients in docs/ctf-worker.md). It joins the rules in game.py, the
# rounds, the settings, the firmware's store and, in hotspot mode, the badge's
# own network in web.py.
#
# The worker looks at the public volume only while it loads. Every import is
# therefore up here, built-in modules too. The one below, of the store, is
# answered by the module cache.
#
# Memory can run out at any allocation. A request is then answered with
# "busy" and has changed nothing: its reply is made first and the state changes
# last. The one exception is a join: the game may have forgotten the idle
# nicknames by then. A job, which is work with the store, stays where it was
# and goes on with the next tick.
import os
import time

import _zeniba as z
import zeniba_ipc as ipc

import game
import live
import rounds
import settings as schema
import web
from web import no_memory

EV_STORE = 0x4230
EIO, EAGAIN, EACCES, EBUSY, EINVAL, ENOSPC, ESTALE = 5, 11, 13, 16, 22, 28, 116

TICK_MS = 1000
ROUNDS = 4  # of jobs and requests in one callback
QUIET_MS = 5000  # after a new message, before the next one is taken
REREAD_MS = 5000  # after an award with an uncertain end
DOWN_TRIES = 4  # to see the radio down, a tick apart
READS = 4  # of the settings and of the season, one or two ticks apart
ROWS = 5  # of the board in one reply
LINE = 52

FLAGS = {
    "lease": "CTF{four_messages_one_xid}",
    "cache": "CTF{cached_until_the_ttl}",
    "route": "CTF{longest_prefix_wins}",
    "ranges": "CTF{one_etag_one_edition}",
    "relay": "CTF{sequence_numbers_restore_order}",
    "zones": "CTF{the_lowest_priority_goes_first}",
}

# Made once: an error can be sent without memory.
ERR = dict([(code, {"err": code}) for code in (
    "args", "state", "full", "taken", "nick", "sid", "off", "busy", "dirty", "store", "season", "radio", "denied",
    "unknown")])
OK = {"ok": True}
MAIL_REFUSED = {EINVAL: ERR["args"], EACCES: ERR["state"], ENOSPC: ERR["full"]}  # any other: "store"
STOPPED = {"sessions": True, "listeners": True, "radio": True}
# Made once: "except (A, B)" makes its tuple when the exception arrives. If that
# fails, a result that the store gives only once is lost.
REFUSED = (OSError, ValueError)
NO_GAME = (MemoryError, ValueError)

# Length of each request.
OPS = {"hello": 1, "board": 2, "join": 2, "list": 2, "round": 3, "cards": 4, "picks": 4, "code": 4, "pick": 4,
       "text": 3, "invite": 1, "admin": 0}
# Arguments of each admin verb and the states it is allowed in.
ANY = ("nostore", "invalid", "off", "on", "stopping")
READ = ("off", "on", "stopping")
OFF = ("off",)
ON = ("on",)
VERBS = {"ready": (0, ANY), "get": (0, READ), "site": (0, READ), "set": (2, OFF), "save": (0, OFF),
         "revert": (0, OFF), "start": (0, OFF), "key": (0, ON), "open": (1, ON), "accept": (1, ON), "end": (1, ON),
         "reset": (1, OFF), "stop": (0, ANY)}

_ticks = time.ticks_ms


def rand():
    return int.from_bytes(os.urandom(4), "big")


def unavailable(s):
    """Why the mode of the settings s cannot be played, or None."""
    if s.mode == "hotspot":
        return web.missing()
    if s.mode == "phone" and s.placeholder:
        return "site is a placeholder"
    return None


class Job:
    """Work with the store. One job at a time has a request there."""

    def __init__(self, kind, rid=0):
        self.kind = kind  # settings, season, save, start, hotspot, fall, stop, reset, award, check, mail or message
        self.rid = rid  # the request to answer, a web.Item, or 0 for none
        self.out = None  # the answer once the settings are loaded
        self.due = None  # not before this time
        self.tries = 0
        self.n = 0  # the store's number while it has the request
        self.have = False  # the result is in value and error
        self.value = None
        self.error = 0  # an errno, or "season" for other rules
        self.sid = self.nick = self.id = None  # of an award
        self.season = None  # of a start, until the network is up
        self.text = None  # (note, contact, sub) of a message, until the store has it


class Worker:
    def __init__(self):
        self.state = "nostore"
        self.why = "waiting for the store"
        self.rev = 0
        self.given = False  # EV_STORE with 0 has arrived
        self.store = None
        self.jobs = []
        self.job = None  # the one the store has, or whose result waits
        self.settings = self.draft = self.token = None
        self.scores = None  # whether the season's rules are those of the settings
        self.game = None  # one for each run: a stop ends the worker
        self.open = False
        self.accept = False
        self.taken = None  # when the last new message was stored
        self.limits = False  # to be passed on to the mailbox
        self.sids = [0, 0]
        self.names = ["", ""]
        self.web = web.Web(self, ERR, self.playable)
        self.gone = False  # after a stop
        self.made = {}  # {sid: {what + id: cards or picks}}, as making a round is slow

    # ---- requests ----

    def answer(self, rid, a):
        """The reply, None if it comes later, or EXIT."""
        if type(a) is not list or not a:
            return ERR["args"]
        op = a[0]
        if type(op) is not str or op not in OPS:
            return ERR["unknown"]
        if op == "admin":
            return self.admin(rid, a)
        if len(a) != OPS[op]:
            return ERR["args"]
        if op == "hello":
            return self.hello()
        if op == "invite":
            return self.invite()
        if op == "text":
            return self.text(a[1], a[2])
        if self.state != "on":
            return ERR["state"]
        if op == "board":
            r = self.game.board(a[1], ROWS)
            return ERR[r] if type(r) is str else {"n": r[0], "rows": r[1]}
        if op == "join":
            return self.join(a[1])
        if op == "list":
            r = self.game.progress(a[1])
            if type(r) is str:
                return ERR[r]
            return {"ch": [[id, points, done, self.playable(id)] for id, points, done in r]}
        seed = self.game.seed(a[1], a[2])
        if type(seed) is str:
            return ERR[seed]
        if not self.playable(a[2]):
            return ERR["off"]
        if op == "round":
            return self.round(a[1], a[2], seed)
        if a[2] in live.LIVE:  # there are no cards: it is played on a laptop
            return ERR["off"]
        if op == "code" or op == "pick":
            return self.submit(rid, a[1], a[2], op, a[3])
        pages = self.pages(op, a[1], a[2], seed)
        if type(a[3]) is not int or not 0 <= a[3] < len(pages):
            return ERR["args"]
        page = pages[a[3]]
        if op == "cards":
            return {"n": len(pages), "lines": page}
        return {"n": len(pages), "prompt": page[0], "labels": page[1]}

    def playable(self, id):
        """Whether the challenge can be played with the settings in force. The
        live rounds need the badge's own network and an image with UDP."""
        if id in rounds.PHONE:
            return True
        s = self.settings
        return id in live.LIVE and s is not None and s.mode == "hotspot" and web.live_ready()

    def hello(self):
        s = self.settings
        players = [[sid, name, self.points(sid, name)] for sid, name in zip(self.sids, self.names) if sid]
        out = {"v": 1, "state": self.state, "why": self.why, "mode": s and s.mode, "season": s and s.season,
               "open": self.open, "rev": self.rev, "players": players}
        # Only there, so that every other reply stays as it was.
        if s is not None and [1 for id, points in s.rules() if id in live.LIVE and self.playable(id)]:
            out["live"] = True
        return out

    def invite(self):
        s = self.settings
        if self.state != "on":
            line = "no game is running"
        elif not self.open:
            line = "no new players now"
        elif s.mode == "phone":
            line = s.site[8:]
            return {"on": True, "qr": s.site, "line": line if len(line) <= LINE else "scan the code"}
        elif s.mode == "hotspot":
            return {"on": True, "qr": web.URL, "line": web.HOST}
        else:
            line = "play on this badge"
        return {"on": False, "qr": "", "line": line}

    def text(self, id, which):
        if type(id) is not str or which not in ("hint", "lesson"):
            return ERR["args"]
        if not self.playable(id):
            return ERR["off"]
        if id in live.LIVE:
            rules = live.RULES[id]
            return {"text": rules.HINT if which == "hint" else rules.LESSON}
        return {"text": rounds.hint(id) if which == "hint" else rounds.lesson(id)}

    def join(self, nick):
        if not self.open:
            return ERR["state"]
        out = {"sid": 0, "nick": "", "points": 0}
        r = self.game.join(nick)
        if type(r) is str:
            return ERR[r]
        i = self.sids.index(0)  # the game has no more slots than two
        self.sids[i], self.names[i], out["points"] = r
        out["sid"], out["nick"] = self.sids[i], self.names[i]
        self.rev += 1
        return out

    def round(self, sid, id, seed):
        s = self.settings
        site = {"phone": s.site, "hotspot": web.URL}.get(s.mode)
        text = "%08x" % seed
        return {"seed": text, "done": [done for i, points, done in self.game.progress(sid) if i == id][0],
                "url": "%s#%s.%s" % (site, id, text) if site else None}

    def pages(self, what, sid, id, seed):
        # At most two sessions with three rounds each, and the seed of a
        # round stays the same until its session ends.
        made = self.made.get(sid)
        if made is None:
            made = self.made[sid] = {}
        key = what + id
        if key not in made:
            facts = self.game.facts(sid, id)
            made[key] = rounds.cards(id, seed, facts) if what == "cards" else rounds.picks(id, seed, facts)
        return made[key]

    def submit(self, rid, sid, id, kind, value):
        # The job and the reply to a wrong answer come first: an award without
        # a job would wait for ever, and a try that counts is not "busy".
        wrong = {"ok": False, "new": False, "points": self.points(sid, "")}
        job = Job("award", rid)
        self.jobs.append(job)
        r = None
        try:
            r = self.game.submit(sid, id, kind, value, _ticks())
        finally:
            if r is None or r[0] != "award":
                self.jobs.pop()
        if r[0] == "award":
            job.sid, job.nick, job.id = sid, r[1], r[2]
            return None
        if r[0] == "err":
            return ERR[r[1]]
        if r[0] == "wait":
            return {"err": "wait", "ms": r[1]}
        if r[0] == "done":
            return self.solved(sid, "", id, False)
        return wrong

    def message(self, rid, note, contact, sub):
        """A visitor's message for the wearer. The store takes or refuses it."""
        if not hasattr(self.store, "mail_append"):
            return ERR["off"]
        for job in self.jobs:
            if job.kind == "message":  # one at a time, so awards go on
                return ERR["busy"]
        # A script must not fill the mailbox in seconds. A difference below 0
        # means that the ticks have gone round since, long ago.
        if self.taken is not None and 0 <= time.ticks_diff(_ticks(), self.taken) < QUIET_MS:
            return ERR["busy"]
        job = Job("message", rid)
        job.text = (note, contact, sub)
        self.jobs.append(job)
        return None

    def points(self, sid, name):
        """A player's total. Without the session, which can end while its
        award is saved, the board has it."""
        r = self.game.progress(sid)
        if type(r) is not str:
            return sum([points for id, points, done in r if done])
        n = self.game.board(0, 0)[0]
        return sum([row[2] for row in self.game.board(0, n)[1] if row[1] == name])

    def solved(self, sid, name, id, new):
        return {"ok": True, "new": new, "points": self.points(sid, name), "flag": FLAGS[id]}

    # ---- requests of Controls ----

    def admin(self, rid, a):
        if self.store is None or len(a) < 2 or not self.store.controls(a[1]):
            return ERR["denied"]
        if len(a) < 3:
            return ERR["args"]
        verb = a[2]
        if type(verb) is not str or verb not in VERBS:
            return ERR["unknown"]
        count, states = VERBS[verb]
        if len(a) != 3 + count:
            return ERR["args"]
        if states is OFF and self.state != "on" and self.jobs and self.jobs[0].rid:
            return ERR["busy"]  # a save, reset or start is under way, or reads again
        if self.state not in states:
            return ERR["state"]
        s = self.settings
        if verb == "ready":
            return {"rows": self.ready()}
        if verb == "get":
            return self.get()
        if verb == "site":
            return {"site": s.site}
        if verb == "set":
            return self.set(a[3], a[4])
        if verb == "save":
            # Also without a change: the file may have one.
            self.jobs.append(Job("save", rid))
            return None
        if verb == "revert":
            out = {"dirty": False}
            self.draft = s
            self.rev += 1
            return out
        if verb == "start":
            if not self.draft == s:
                return self.refuse("dirty")
            why = unavailable(s)
            if why:
                return self.refuse("busy" if why == web.BUSY else "radio")
            self.jobs.append(Job("start", rid))
            return None
        if verb == "reset":
            if type(a[3]) is not str or a[3] != s.season:
                return ERR["args"]
            if not self.draft == s:
                return ERR["dirty"]  # it would be gone
            self.jobs.append(Job("reset", rid))
            return None
        if verb == "key":
            if not self.web.up:
                return ERR["radio"]
            return {"ssid": s.ssid, "key": self.web.key, "url": web.URL}
        if verb == "end":
            return self.end(a[3])
        if verb == "stop":
            return self.stop(rid)
        # open and accept
        if type(a[3]) is not bool:
            return ERR["args"]
        out = {verb: a[3]}
        if verb == "open":
            if a[3] and s.mode == "hotspot" and not self.web.up:
                return ERR["radio"]  # the network went down
            self.open = a[3]
        else:
            self.accept = a[3]
            self.limits = True
        self.rev += 1
        return out

    def refuse(self, code):
        """A start that is refused at once. The reason of an earlier start of
        the hotspot must not be read as this one's. Without scores "why" says
        what is wrong with them and stays."""
        if self.why and self.scores:
            self.why = ""
            self.rev += 1
        return ERR[code]

    def ready(self):
        s = self.settings
        rows = [["Settings", s is not None, "valid" if s else self.why.split(": ")[-1][:26]]]
        if not s:
            return rows
        why = unavailable(s)
        playable = len([1 for id, points in s.rules() if self.playable(id)])
        rows += [
            ["Changes", self.draft == s, "saved" if self.draft == s else "not saved"],
            ["Scores", bool(self.scores), s.season if self.scores else self.why or "other scoring rules"],
            ["Mode", not why, why or s.mode],
            ["Rounds", playable > 0, "%d of %d can be played" % (playable, len(s.challenges))],
        ]
        if s.mode == "hotspot" and not why:
            rows.append(self.web.row(self.state == "on"))
        return rows

    def get(self):
        d = self.draft
        return {"mode": d.mode, "season": d.season, "players": d.maxPlayers, "ssid": d.ssid, "channel": d.channel,
                "accept": d.inbox["acceptMessages"] if self.state == "off" else self.accept,
                "cap": d.inbox["capacity"], "dirty": not d == self.settings,
                "ch": [[id, d.points(id) or 0] for id in schema.CHALLENGES]}

    def set(self, field, value):
        d = self.draft
        if type(field) is not str:
            return ERR["args"]
        if field == "mode" or field == "season":
            change = {field: value}
        elif field == "players":
            change = {"maxPlayers": value}
        elif field == "accept":
            change = {"inbox": {"acceptMessages": value, "capacity": d.inbox["capacity"]}}
        elif field in schema.CHALLENGES:
            ch = [c for c in d.challenges if c["id"] != field]
            if type(value) is not int or value != 0:
                ch.append({"id": field, "points": value})
            change = {"challenges": ch}
        else:
            return ERR["args"]
        try:
            d = d.replace(**change)
        except ValueError:  # also without arguments it is a refusal
            return ERR["args"]
        out = {"dirty": not d == self.settings}
        self.draft = d
        self.rev += 1
        return out

    def end(self, sid):
        r = self.game.end(sid)
        if r is not None:
            return ERR[r]
        i = self.sids.index(sid)
        self.sids[i], self.names[i] = 0, ""
        self.made.pop(sid, None)
        self.web.live.drop(sid)
        self.rev += 1
        return OK

    def stop(self, rid):
        # Nothing here waits for the store. A request that it has not begun
        # is dropped, and the player asks again after the next start.
        if self.state == "stopping":
            ipc.reply(self.jobs[0].rid, ERR["busy"])  # one asked again, or a new Controls
            self.jobs[0].rid = rid
            return None
        job = Job("stop", rid)
        self.state, self.why, self.open = "stopping", "", False
        self.jobs.clear()
        self.jobs.append(job)
        self.job = None
        self.rev += 1
        return None

    def end_game(self):
        """Ends admissions and every session. True if none is left."""
        self.open = False
        ended = True
        for i in (0, 1):
            sid = self.sids[i]
            if sid:
                self.game.end(sid)
                ended = self.game.end(sid) == "sid" and ended
                self.sids[i], self.names[i] = 0, ""
        self.made.clear()
        self.game = None
        return ended

    # ---- jobs ----

    def run(self):
        """Goes on with the jobs until each waits for the store, the clock or
        memory. Requests can bring new jobs without an end, so the rest of
        them waits for a moment after some rounds."""
        try:
            self.web.live.budget = live.EACH
            for _ in range(ROUNDS):
                while self.step():
                    pass
                if self.gone or not self.web.turn():
                    return
            self.web.later()
        except Exception as e:  # noqa: BLE001
            if not no_memory(e):
                raise

    def go(self):
        self.run()
        return z.EXIT if self.gone else None

    def step(self):
        if self.store is None:
            if not self.given:
                return False
            job = Job("settings")
            import zeniba_ctfstore

            self.jobs.append(job)
            self.why = "reading the settings"
            self.store = zeniba_ctfstore
        if self.job is None:
            self.job = self.next()
            if self.job is None:
                return False
        if self.job.kind == "hotspot":
            return self.rise(self.job)
        if self.job.kind == "fall" or self.job.kind == "stop":
            return self.fall(self.job)
        if not self.job.have and not self.call(self.job):
            return False
        self.apply(self.job)
        return True

    def next(self):
        for job in self.jobs:
            if job.due is None or time.ticks_diff(_ticks(), job.due) >= 0:
                return job
        if self.limits:
            job = None
            if hasattr(self.store, "mail_limit"):  # not in every image
                job = Job("mail")
                self.jobs.append(job)
            self.limits = False
            return job
        return None

    def ask(self, job):
        """Makes the job's request and returns its number."""
        s, kind = self.settings, job.kind
        if kind == "settings":
            return self.store.settings()
        if kind == "save":
            return self.store.save_settings(schema.dump(self.draft), self.token)
        if kind == "award":
            return self.store.award(s.season, s.rules(), job.nick, job.id)
        if kind == "reset":
            return self.store.reset_season(s.season)
        if kind == "mail":
            return self.store.mail_limit(self.accept, s.inbox["capacity"])
        if kind == "message":
            n = self.store.mail_append(*job.text)
            job.text = None  # the store has it now, and no copy stays here
            return n
        return self.store.season(s.season)

    def call(self, job):
        """True once the job has its result. It is taken once, so a second
        event for it finds nothing to do."""
        try:
            if not job.n:
                job.n = self.ask(job)
                return False
            job.value = self.store.result(job.n)
            job.error = 0
        except REFUSED as e:
            if no_memory(e):
                raise
            job.error = "season" if isinstance(e, ValueError) else e.errno
            if job.error == EAGAIN or job.error == EBUSY:
                return False
        job.n = 0
        job.have = True
        return True

    def again(self, job, kind, ms=None):
        """The job goes on with another request, after ms if given."""
        job.kind = kind
        job.due = None if ms is None else time.ticks_add(_ticks(), ms)
        job.value = None
        job.have = False
        self.job = None

    def reply(self, job, out):
        # False from ipc.reply() means that nobody waits any more.
        if job.rid:
            if type(job.rid) is int:
                ipc.reply(job.rid, out)
            else:
                job.rid.answer(out)
            job.rid = 0

    def finish(self, job, out):
        self.reply(job, out)
        self.jobs.remove(job)
        self.job = None

    def apply(self, job):
        """Uses the job's result. It may run again after a MemoryError, so
        every step before the last can be repeated."""
        kind, error = job.kind, job.error
        refused = ERR["full"] if error == ENOSPC else ERR["store"]
        if kind == "award":
            self.awarded(job, refused)
        elif kind == "check":
            self.checked(job)
        elif kind == "settings":
            self.loaded(job)
        elif kind == "season":
            if error:
                return self.unread(job, "cannot read the scores")
            rules = job.value["rules"]
            self.scores = rules is None or rules == self.settings.rules()
            self.state, self.why = "off", ""
            self.rev += 1
            self.finish(job, job.out)
        elif kind == "start":
            if error:
                self.scores, self.why = False, "cannot read the scores"
                self.rev += 1
                self.finish(job, refused)
            else:
                self.begin(job)
        elif kind == "mail":
            self.finish(job, None)  # messages are refused or kept without it, too
        elif kind == "message":  # True or False: it is on flash, now or before
            if not error and job.value:
                self.taken = _ticks()
            self.finish(job, MAIL_REFUSED.get(error, ERR["store"]) if error else OK)
        elif not error:  # save and reset
            self.load(job, OK)
        elif error == ESTALE or error == EIO:
            self.load(job, refused)  # the draft is gone
        else:
            self.finish(job, refused)

    def load(self, job, out):
        """Reads settings and season as after the hand-over, then answers."""
        self.state, self.why = "nostore", "reading the settings"
        self.settings = self.draft = self.scores = None
        self.rev += 1
        job.out = out
        self.again(job, "settings")

    def loaded(self, job):
        why = None
        if job.error == EINVAL:
            why = "larger than %d bytes" % schema.SIZE_MAX
        elif job.error:
            return self.unread(job, "cannot read the settings")
        elif job.value[0] is None:
            why = "no settings.json"
        else:
            s, bad = schema.parse(job.value[0])
            if bad:
                why = (bad[0] + ": " + bad[1] if bad[0] else bad[1])[:LINE]
        if why:
            self.state, self.why = "invalid", why
            self.rev += 1
            self.finish(job, job.out)
            return
        self.settings = self.draft = s
        self.token = job.value[1]
        self.why = "reading the scores"
        job.tries = 0
        self.again(job, "season")

    def unread(self, job, why):
        # Also ENODEV can mean that memory ran out for a moment.
        job.tries += 1
        if job.tries < READS:
            self.again(job, job.kind, TICK_MS)
            return
        self.why = why  # without settings the state stays nostore
        if job.kind == "season":  # start and reset try again
            self.state, self.scores = "off", False
        self.rev += 1
        self.finish(job, job.out)

    def begin(self, job):
        """Starts the game, or the network that it needs first."""
        out = {"state": "on"}
        s, season = self.settings, job.value
        try:
            if s.mode != "hotspot":
                g = game.Game(s, season, rand)
            elif season["rules"] is not None and season["rules"] != s.rules():
                raise ValueError("season")
        except NO_GAME as e:
            if no_memory(e):
                return self.finish(job, ERR["busy"])
            self.scores, self.why = False, ""
            self.rev += 1
            return self.finish(job, ERR["season"])
        if s.mode != "hotspot":
            return self.opened(job, g, out)
        job.season, job.out = season, out
        self.why = "starting the hotspot"
        self.rev += 1
        self.web.begin()
        self.again(job, "hotspot")

    def rise(self, job):
        """The next step of the network. The game and admissions follow the
        last one."""
        r = self.web.up or self.web.rise(self.settings, self.store)
        if r is None:
            return False
        if r is True:
            self.opened(job, game.Game(self.settings, job.season, rand), job.out)
        elif type(r) is int:
            self.again(job, "hotspot", r)
        else:
            self.why = r
            self.rev += 1
            job.tries, job.out = 0, ERR["store"] if self.web.stored else ERR["radio"]
            self.again(job, "fall")
        return True

    def fall(self, job):
        """Takes the network down, for a stop or after a start that failed,
        and says what was seen."""
        down = self.web.fall()
        stop = job.kind == "stop"
        if stop and self.game is not None:
            STOPPED["sessions"] = self.end_game()
        if not down:
            job.tries += 1
            if job.tries < DOWN_TRIES:
                self.again(job, job.kind, TICK_MS // 2)
                return True
        if not stop:
            if not down:
                self.why = "the radio did not go down"
                self.rev += 1
            self.finish(job, job.out)
            return True
        STOPPED["radio"] = down
        STOPPED["listeners"] = self.web.server is None or self.web.server.closed
        for part, why in (("sessions", "a session did not end"), ("listeners", "the server did not close"),
                          ("radio", "the radio did not go down")):
            if not STOPPED[part]:
                STOPPED["why"] = why
        self.gone = True
        self.reply(job, STOPPED)
        return False

    def opened(self, job, g, out):
        self.game = g
        self.state, self.why, self.open = "on", "", True
        self.scores = True  # it was read again
        self.accept = self.settings.inbox["acceptMessages"]
        self.limits = True
        self.rev += 1
        self.finish(job, out)

    def awarded(self, job, refused):
        if job.error == EIO:
            # Nobody knows yet: it may be on flash.
            self.reply(job, refused)
            self.again(job, "check")
        elif job.error:
            self.game.failed(job.nick, job.id)
            self.finish(job, refused)
        else:
            self.game.committed(job.nick, job.id)
            out = self.solved(job.sid, job.nick, job.id, job.value)
            self.rev += 1
            self.finish(job, out)

    def checked(self, job):
        """The season was read again after an award with EIO."""
        if job.error:
            self.again(job, "check", REREAD_MS)
            return
        try:
            self.game.reload(job.value)
        except ValueError as e:
            if no_memory(e):
                raise
            self.lost()
            return
        # Without effect if the season has the award: reload() settled it.
        self.game.failed(job.nick, job.id)
        self.rev += 1
        self.finish(job, None)

    def lost(self):
        """Something else wrote the season, so its scores are not this
        game's. The wearer has to stop the worker."""
        self.state, self.why = "nostore", "other scoring rules"
        self.scores = False
        self.web.fall()  # tick() goes on until the radio is seen down
        self.end_game()
        for job in self.jobs:
            self.reply(job, ERR["store"])
        self.jobs.clear()
        self.job = None
        self.rev += 1


W = Worker()


def on_request(ctx, rid, value):
    try:
        out = W.answer(rid, value)
    except Exception as e:  # noqa: BLE001
        if not no_memory(e):
            raise
        out = ERR["busy"]
    if out is not None:
        ipc.reply(rid, out)
    return W.go()


def tick(ctx, handle):
    try:
        W.web.tick()
    except Exception as e:  # noqa: BLE001
        if not no_memory(e):
            raise
    return W.go()


def start(ctx):
    if ipc.register("ctf", on_request) != ipc.OK:
        raise RuntimeError("the service ctf is taken")
    z.after(TICK_MS, tick, TICK_MS)


def on_event(ctx, kind, arg):
    if kind == EV_STORE:
        if arg == 0:
            W.given = True
        return W.go()
