# SPDX-License-Identifier: Apache-2.0
#
# CTF Controls (apps/ctf/main.py, docs/ctf-controls.md) under the shell of the
# CTF image, used by button presses only. experiment/launcher/test/run.py
# starts it:
#
#   micropython -X heapsize=96M test_controls.py <src> <fakes> <volumes test dir>
#
# Most cases run the real worker with the real store on the fake flash, one of
# them with a hotspot on fake_znet.py. The other cases about the hotspot, and
# those about a worker that is slow, busy or wrong, run FAKE instead: a small
# service with the replies of docs/ctf-interfaces.md that the fixture can
# disturb.
#
# Every frame of Controls is checked for its fit: no text leaves the panel,
# is cut, or lies on another one. The ticket must never be in a frame or be
# printed, and the hotspot's key only in a frame of the join screen.
#
# The clock is virtual. After the three arguments, names of cases run only
# those. With PICTURES=<file> in the environment, the named frames are written
# there. Prints "test_controls: ok".
import os
import sys

SRC = sys.argv[1]
APP = SRC + "/apps/ctf/"


def _read(name):
    with open(APP + name, "rb") as f:
        return f.read()


def _clocked(name):
    """A module on the virtual clock, from its first line on."""
    raw = _read(name)
    assert raw.count(b"\n_ticks = time.ticks_ms\n") == 1
    return raw.replace(b"\n_ticks = time.ticks_ms\n", b"\n_ticks = z._ticks_ms\n")


FILES = dict([("apps/ctf/" + n, _read(n)) for n in ("app.json", "cqr.py", "game.py", "ranges.py", "relay.py", "rounds.py",
                                               "settings.py", "zones.py")])
for name in ("live.py", "main.py", "web.py", "worker.py"):
    FILES["apps/ctf/" + name] = _clocked(name)
WWW = dict([("apps/ctf/www/" + n, _read("www/" + n)) for n in ("badge.html", "badge.js", "page.js", "rounds.js", "style.css")])
sys.path.insert(0, APP[:-1])
import settings as schema  # noqa: E402

sys.path.pop(0)
del sys.modules["settings"]

import fake_znet  # noqa: E402
import shellkit as k  # noqa: E402
from shellkit import A, B, C, DOWN, FG, HOME, UP, WK, board, check, h, press, run, select, volume, z  # noqa: E402

import zeniba_ipc as ipc  # noqa: E402

k.EXTRA = k.EXTRA + ("zeniba_procman", "zeniba_ctfstore")
NET = fake_znet.install(z, WK)
JSON = "apps/ctf/settings.json"
SECRET = "k7-SECRET;x,y\\9"  # the fake hotspot's key, with characters to escape

FAKE = b"""import _zeniba as z
import zeniba_ipc as ipc
SECRET = %r
S = {"state": "off", "why": "", "mode": "hotspot", "season": "hamburg-1", "open": False, "rev": 1, "players": [],
     "accept": True, "ssid": "ParcelDesk-7", "channel": 5, "dirty": False,
     "rows": [["Settings", True, "valid"], ["Changes", True, "saved"], ["Scores", True, "hamburg-1"],
              ["Mode", True, "hotspot"], ["Rounds", True, "3 of 4 can be played"], ["Hotspot", True, "ready"]],
     "stopped": {"sessions": True, "listeners": True, "radio": True}, "exit": True}
ERR = {}  # verb: the errors of its next requests
MUTE = []  # verbs that get no answer
LATE = []  # verbs whose answer waits in KEPT
KEPT = []
LOG = []  # what was asked, without the ticket
STORE = [None]


def answer(op, a):
    if ERR.get(op):
        return {"err": ERR[op].pop(0)}
    if op == "hello":
        return dict([("v", 1)] + [(f, S[f]) for f in ("state", "why", "mode", "season", "open", "rev", "players")])
    if op == "board":
        return {"n": 0, "rows": []}
    if op == "ready":
        return {"rows": S["rows"]}
    if op == "get":
        return {"mode": S["mode"], "season": S["season"], "players": 2, "ssid": S["ssid"], "channel": S["channel"],
                "accept": S["accept"], "cap": 50, "dirty": S["dirty"], "ch": [["lease", 10], ["cache", 15], ["route", 20],
                ["relay", 0], ["ranges", 0], ["zones", 0]]}
    if op == "site":
        return {"site": "https://ctf.example.org/play/"}
    if op == "key":
        return {"ssid": S["ssid"], "key": SECRET, "url": "http://192.168.4.1/"} if S["state"] == "on" else {"err": "state"}
    if op == "stop":
        return S["stopped"]
    S["rev"] += 1
    if op == "start":
        S["state"], S["open"] = "on", True
        return {"state": "on"}
    if op == "open" or op == "accept":
        S[op] = a[3]
        return {op: a[3]}
    if op == "end":
        S["players"] = [p for p in S["players"] if p[0] != a[3]]
        return {"ok": True}
    if op == "set":
        return {"dirty": True}
    return {"ok": True}


def on_request(ctx, rid, a):
    op = a[0]
    if op == "admin":
        op = a[2]
        LOG.append(tuple(a[2:]))
        if STORE[0] is None or not STORE[0].controls(a[1]):
            ipc.reply(rid, {"err": "denied"})
            return
    else:
        LOG.append(tuple(a))
    if op in MUTE:
        return
    out = answer(op, a)
    if op in LATE:
        KEPT.append((rid, out))
        return
    ipc.reply(rid, out)
    if op == "stop" and "err" not in out and S["exit"]:
        return z.EXIT


def start(ctx):
    ipc.register("ctf", on_request)


def tick(ctx, handle):
    if S.get("die"):
        return z.EXIT


def on_event(ctx, kind, arg):
    if kind == 0x4230 and arg == 0:
        import zeniba_ctfstore
        STORE[0] = zeniba_ctfstore
        z.after(5, tick, 5)
""" % SECRET


def document(**changes):
    d = {"version": 1, "season": "hamburg-1", "mode": "offline", "site": "https://ctf.example.org/play/",
         "ssid": "ParcelDesk-7", "channel": 1, "maxPlayers": 2, "inbox": {"acceptMessages": True, "capacity": 50},
         "challenges": [{"id": "lease", "points": 10}, {"id": "cache", "points": 15}, {"id": "route", "points": 20},
                        {"id": "relay", "points": 30}]}
    d.update(changes)
    return schema.dump(schema.Settings(d))


APPS = dict(k.BASE)
APPS.update(FILES)
APPS[JSON] = document()

# ---- what Controls draws and prints ----

tickets, printed = [], []
bad = []  # defects of frames, each once
shots = {}


def _boxes(ops):
    """The texts that are on the panel after ops, as (x, y, right, bottom, text)."""
    out = []
    for op in ops:
        if op[0] == "fill":
            x, y, w, t = op[1:5]
            keep = []
            for o in out:
                if o[0] >= x + w or o[2] <= x or o[1] >= y + t or o[3] <= y:
                    keep.append(o)
                elif not (o[0] >= x and o[2] <= x + w and o[1] >= y and o[3] <= y + t):
                    bad.append("half covered: %r" % (o[4],))
            out = keep
        else:
            x, y, s, scale = op[1:5]
            if not s.strip():
                continue
            box = (x, y, x + (len(s) * 6 - 1) * scale, y + 7 * scale, s)
            for o in out:
                if o[0] < box[2] and box[0] < o[2] and o[1] < box[3] and box[1] < o[3]:
                    bad.append("%r lies on %r" % (s, o[4]))
            out.append(box)
    return out


def _judge(ops):
    for x, y, r, t, s in _boxes(ops):
        if x < 0 or y < 0 or r > 160 or t > 120:
            bad.append("leaves the panel: %r" % (s,))
        if s.endswith("..") and s != "...":
            bad.append("is cut: %r" % (s,))
        if min(s) < " " or max(s) > "~":
            bad.append("not ASCII: %r" % (s,))
        if any([t in s for t in tickets]):
            bad.append("shows the ticket")


_present = board.present


def present(vsync=False):
    if board._who() != "shell" and board._who()[0] == FG:
        _judge(board._state["ops"])
    return _present(vsync)


board.present = present
_launch = z._launch


def launch(slot, gen, app):
    r = _launch(slot, gen, app)
    for name, m in z.modules(slot).items():
        if name in ("main", "worker", "cqr"):
            m.print = lambda *args, **kw: printed.append(" ".join([str(a) for a in args]))
    return r


z._launch = launch

# ---- helpers ----


fakes = []  # the module of the fake worker, also after its end


def boot(wk="ctf", ms=300, fake=False, **files):
    h.make_private()
    f = dict(APPS)
    if fake:
        f["apps/ctf/worker.py"] = FAKE
    for name, data in files.items():
        f[JSON if name == "json" else name] = data
    volume(dict([(n, d) for n, d in f.items() if d is not None]), ("ctf", wk))
    sh = k.shell()
    run(sh, ms)
    assert z.modules(FG) is not None, sh.reason
    if ms:
        tickets.append(z.modules(FG)["zeniba_ctfcontrols"].ticket())
    fakes[:] = [worker()] if fake else []
    return sh


def main():
    return z.modules(FG)["main"]


def app():
    return main().APP


def worker():
    return z.modules(WK)["worker"]


def cs():
    return sys.modules["zeniba_ctfstore"]


def text():
    return " ".join([o[3] for o in board._state["shown"] if o[0] == "text"])


def has(*parts):
    t = text()
    return all([p in t for p in parts])


def tap(sh, *masks):
    for m in masks:
        press(sh, m)
        run(sh, 40)


def go(sh, label):
    """Selects a row by its label."""
    for _ in range(20):
        if (">" + label) in [o[3] for o in board._state["shown"] if o[0] == "text"]:
            return True
        tap(sh, DOWN)
    check(False, "no row %r (%s)" % (label, text()))


def rows(sh):
    """All labels of the list, by going through it once."""
    out = []
    for _ in range(20):
        now = [o[3] for o in board._state["shown"] if o[0] == "text" and o[3].startswith(">")]
        if not now or now[0][1:] in out:
            break
        out.append(now[0][1:])
        tap(sh, DOWN)
    return out


def asked(verb):
    """How often the fake was asked for something."""
    return len([q for q in fakes[0].LOG if q[0] == verb])


def shot(name):
    shots[name] = list(board._state["shown"])


def resume(sh):
    """HOME out of the app, then A on the row of the held app. On the launcher,
    HOME would open the status panel instead."""
    if sh.mode != "launcher":
        press(sh, HOME)
        run(sh, 50)
    check(sh.mode == "launcher" and select(sh, "CTF Controls"), "the launcher is there")
    press(sh, A)
    run(sh, 300)


def again(sh):
    """The way back that the screen after a stop describes."""
    press(sh, HOME)
    run(sh, 50)
    check(select(sh, "CTF Controls"), "Controls is listed")
    press(sh, B)
    run(sh, 300)
    press(sh, A)
    run(sh, 1500)


def done():
    check(bad == [], "every frame fits (%r)" % (bad[:4],))
    check(printed == [], "nothing is printed (%r)" % (printed[:2],))
    del bad[:], printed[:]
    h.down()
    NET[0] = None


# ---- the real worker ----


def case_game():
    h.case("an offline game")
    sh = boot()
    check(has("CTF", "offline, NO GAME", "hamburg-1", ">Change settings", "Start game"), "the first screen (%s)" % text())
    shot("home-off")
    check(rows(sh) == ["Change settings", "Start game", "Reset season", "Settings", "Changes", "Scores", "Mode", "Rounds"],
          "what can be done, then the rows of ready (%s)" % text())
    go(sh, "Rounds")
    check(has("3 of 4 can be played", "ok"), "the rows of ready are there (%s)" % text())
    for i in range(7):
        cs().award("hamburg-1", [["lease", 10], ["cache", 15], ["route", 20], ["relay", 30]], "Player number %02d" % i, 1)
    cs().award("hamburg-1", [["lease", 10], ["cache", 15], ["route", 20], ["relay", 30]], "Ada", 3)
    go(sh, "Start game")
    tap(sh, A)
    run(sh, 100)
    check(worker().W.state == "on" and has("offline, GAME ON", "The game is on."), "A starts it (%s)" % text())
    tap(sh, C)
    check(rows(sh) == ["Scores", "New players"], "nobody plays, and there is no hotspot (%s)" % text())
    worker().W.answer(0, ["join", "Ada"])
    worker().W.answer(0, ["join", "M" * 16])
    run(sh, 1200)
    check("End Ada" in rows(sh) and "End " + "M" * 16 in rows(sh), "players come in by themselves (%s)" % text())
    shot("home-on-offline")

    go(sh, "Scores")
    tap(sh, A)
    check(has("SCORES", "1-5 of 8", " 1", "Ada", "30", "Player number 03"), "the scores (%s)" % text())
    shot("scores")
    tap(sh, UP)
    check(has("1-5 of 8"), "nothing is before the first page")
    tap(sh, DOWN)
    check(has("6-8 of 8", "Player number 06"), "the next page (%s)" % text())
    tap(sh, DOWN)
    check(has("6-8 of 8"), "nothing is after the last page")
    tap(sh, C)

    go(sh, "New players")
    tap(sh, A)
    check(worker().W.open is False and has("No new players."), "admissions pause (%s)" % text())
    tap(sh, UP, DOWN, A)
    check(worker().W.open is True and has("New players can join."), "and go on (%s)" % text())

    go(sh, "End " + "M" * 16)
    tap(sh, A)
    check(has("END SESSION?", "M" * 16), "the question names the player (%s)" % text())
    shot("end")
    tap(sh, A, A, DOWN)
    check(worker().W.sids == [1, 2] and has("END SESSION?"), "other buttons end nothing")
    tap(sh, C)
    check(worker().W.sids == [1, 2] and not has("END SESSION?"), "C goes back")
    go(sh, "End Ada")
    tap(sh, A, UP)
    check(worker().W.sids == [0, 2] and has("The session has ended."), "UP ends that one session (%s)" % text())
    go(sh, "End " + "M" * 16)
    tap(sh, A)
    worker().W.end(2)
    tap(sh, UP)
    check(has("This session had ended already."), "one that is gone (%s)" % text())

    tap(sh, B)
    check(has("STOP CTF?", "STOP NOW"), "B asks about the stop (%s)" % text())
    check(has("Ends every session") and not has("hotspot,"), "offline, there is no hotspot to end (%s)" % text())
    shot("stop")
    tap(sh, B, B, UP, DOWN)
    check(worker().W.state == "on", "only A stops")
    tap(sh, C)
    check(worker().W.state == "on" and has("GAME ON"), "C goes back")
    tap(sh, B, A)
    run(sh, 100)
    check(z.occupant(WK) == 0 and has("STOP CTF", "Sessions", "ended", "Web page", "closed", "Hotspot", "off", "To play again:"),
          "B and A stop it (%s)" % text())
    check(has("press B on CTF Controls, then A"), "it says how to start again (%s)" % text())
    shot("stopped")
    run(sh, 5000)
    check(z.occupant(WK) == 0 and has("To play again:"), "nothing starts by itself")
    tap(sh, A)
    check(has("The CTF worker is not running."), "then there is no worker (%s)" % text())
    shot("no-worker")
    tap(sh, A, B, C)
    run(sh, 1000)
    check(has("The CTF worker is not running."), "and that stays")
    again(sh)
    check(worker().W.state == "off" and has("offline, NO GAME"), "B and A in the launcher bring it back, without a game (%s)" % text())
    done()


def case_settings():
    h.case("settings")
    sh = boot()
    tap(sh, A)
    check(has("SETTINGS", "Saved", ">Mode", "offline"), "the settings (%s)" % text())
    shot("settings")
    tap(sh, B)
    check(has("Nothing to save."), "a save without a change (%s)" % text())
    W = worker().W
    tap(sh, A)
    check(W.draft.mode == "hotspot" and has("Not saved yet", "hotspot"), "mode (%s)" % text())
    tap(sh, A)
    check(W.draft.mode == "phone" and has("Not saved yet", "phone"), "then phone (%s)" % text())
    tap(sh, A)
    check(W.draft.mode == "offline" and has("Saved"), "and offline again (%s)" % text())
    go(sh, "Season")
    tap(sh, A)
    check(W.draft.season == "hamburg-2" and has("hamburg-2."), "the next season (%s)" % text())
    go(sh, "Players at once")
    tap(sh, A)
    check(W.draft.maxPlayers == 1, "players")
    go(sh, "Messages")
    tap(sh, A)
    check(W.draft.inbox["acceptMessages"] is False and has("no"), "messages")
    go(sh, "lease")
    tap(sh, A)
    check(W.draft.points("lease") == 15 and has("15 points"), "points (%s)" % text())
    shot("settings-changed")
    go(sh, "route")
    for _ in range(12):
        if not W.draft.points("route"):
            break
        tap(sh, A)
    check(W.draft.points("route") is None and has("off"), "off")
    check(W.settings.season == "hamburg-1" and has("Not saved yet"), "nothing is saved so far")
    tap(sh, C)
    check(has(">Changes", "NO", "not saved"), "the first screen says that changes are not saved (%s)" % text())
    shot("home-unsaved")
    go(sh, "Start game")
    tap(sh, A)
    check(W.state == "off" and has("The settings have changes."), "start refuses a draft (%s)" % text())
    go(sh, "Reset season")
    tap(sh, A, UP, UP, UP)
    check(has("The settings have changes."), "so does reset (%s)" % text())
    go(sh, "Change settings")
    tap(sh, A)
    go(sh, "Undo all changes")
    tap(sh, A)
    check(W.draft == W.settings and has("The changes are gone.", "Saved"), "undo (%s)" % text())
    go(sh, "Hotspot name")
    check(has("ParcelDesk-7", "over USB only"), "the network is shown (%s)" % text())
    tap(sh, A)
    check(W.draft == W.settings and has("Changed over USB only"), "and does not change here (%s)" % text())
    go(sh, "Channel")
    check(has("1"), "the channel too")
    go(sh, "Site address")
    check("".join([o[3] for o in board._state["shown"] if o[0] == "text"]).find("https://ctf.example.org/play/") >= 0,
          "the site is shown (%s)" % text())
    shot("settings-site")
    tap(sh, A)
    check(W.draft == W.settings and has("Changed over USB only"), "and does not change here (%s)" % text())
    go(sh, "Season")
    tap(sh, A, B)
    run(sh, 200)
    check(W.settings.season == "hamburg-2" and has("Saved."), "B saves (%s)" % text())
    check(schema.parse(bytes(cs_file()))[0].season == "hamburg-2", "on the volume")

    # Only one challenge is left.
    for id in ("lease", "cache", "route", "relay"):
        go(sh, id)
        for _ in range(12):
            if not W.draft.points(id) or len(W.draft.challenges) == 1:
                break
            tap(sh, A)
    for _ in range(10):
        tap(sh, A)
        check(W.draft.points("relay") and len(W.draft.challenges) == 1 and not has("refused"), "the last one stays on")
    tap(sh, B)
    run(sh, 200)
    tap(sh, C)
    check(has(">Rounds", "NO", "0 of 1 can be played"), "ready says that nothing can be played (%s)" % text())
    done()
    m = {}
    exec(FILES["apps/ctf/main.py"].decode().split("def wifi(")[0].split("def next_season(")[1].join(["SEASON_MAX = 24\ndef next_season(", ""]), m)
    f = m["next_season"]
    for a, want in (("hamburg-1", "hamburg-2"), ("x9", "x10"), ("a", "a-2"), ("a-", "a-2"), ("7", "8"), ("b" * 24, "b" * 22 + "-2"),
                    ("c" * 22 + "99", "c" * 21 + "100"), ("9" * 24, "0" * 24)):
        check(f(a) == want, "the season after %s (%r)" % (a, f(a)))
        schema.parse(document(season=f(a)))[0].season


def cs_file():
    with open("/system/" + JSON, "rb") as f:
        return f.read()


def case_refused():
    h.case("refused starts, a reset")
    sh = boot()
    cs().award("hamburg-1", [["lease", 99]], "Eve", 0)
    go(sh, "Start game")
    tap(sh, A)
    run(sh, 100)
    W = worker().W
    check(W.state == "off" and has("This season has scores with other points."), "a frozen season is explained (%s)" % text())
    tap(sh, C, UP, UP, UP, UP, UP, UP, UP, UP)
    go(sh, "Scores")
    check(has("NO", "other scoring rules.", "Take the next season"), "the row says it, too (%s)" % text())
    shot("home-frozen")
    go(sh, "Reset season")
    tap(sh, A)
    check(has("RESET SEASON?", "hamburg-1", "0/3"), "the question names the season (%s)" % text())
    shot("reset")
    tap(sh, UP, UP, A)
    check(not has("RESET SEASON?") and len(cs().season("hamburg-1")["players"]) == 1, "another button cancels")
    go(sh, "Reset season")
    tap(sh, A, UP, UP, B)
    check(not has("RESET SEASON?") and len(cs().season("hamburg-1")["players"]) == 1, "B as well")
    go(sh, "Reset season")
    tap(sh, A)
    board._hold(UP, 5000)
    run(sh, 6000)
    check(has("RESET SEASON?", "1/3"), "a held button counts once (%s)" % text())
    run(sh, 31000)
    check(not has("RESET SEASON?") and len(cs().season("hamburg-1")["players"]) == 1, "a question that nobody answers goes away")
    go(sh, "Reset season")
    tap(sh, A)
    for _ in range(3):
        z.post(FG, z.occupant(FG), 0x4201, UP)
    run(sh, 100)
    check(has("1/3"), "presses that were not made one after another count once (%s)" % text())
    tap(sh, UP, UP)
    run(sh, 200)
    check(cs().season("hamburg-1") == {"rules": None, "players": []} and has("Season hamburg-1 has no scores now."),
          "three of them reset it (%s)" % text())
    go(sh, "Start game")
    real = cs().season
    cs().season = failing
    tap(sh, A)
    run(sh, 100)
    check(W.state == "off" and has("The scores cannot be read."), "damaged scores (%s)" % text())
    cs().season = real
    done()

    sh = boot(json=document(mode="hotspot"))
    go(sh, "Mode")
    check(has("NO", "hotspot not in this image", "Choose another mode"), "ready knows it already (%s)" % text())
    shot("home-no-hotspot")
    go(sh, "Start game")
    tap(sh, A)
    check(has("START THE HOTSPOT?"), "the question")
    tap(sh, UP)
    run(sh, 100)
    check(worker().W.state == "off" and has("This mode cannot be played now."), "radio is explained (%s)" % text())
    done()


def failing(*args):
    raise OSError(5)


def case_unready():
    h.case("settings that are wrong, and no worker")
    sh = boot(json=b'{"version": 1, "season": "hamburg-1", "mode": "offline", "site": 3}')
    v = worker().W.why
    check(has(">Settings", "NO", v.split(": ")[0], "Correct it over USB."), "the field and the reason (%s)" % text())
    shot("home-invalid")
    tap(sh, A, B)
    check(has("STOP CTF?"), "the worker can be stopped (%s)" % text())
    tap(sh, C)
    # The longest reason that settings.py can give.
    worker().W.why = "challenges[5].points" + ": " + "one more than 26 characters"[:26]
    worker().W.rev += 1
    run(sh, 1200)
    check(has("challenges[5].points"), "a long one fits (%s)" % text())
    done()
    sh = boot(json=None)
    check(has("no settings.json"), "no file (%s)" % text())
    done()
    sh = boot(wk=None)
    check(has("The CTF worker is not running.", "press B on CTF Controls"), "no worker (%s)" % text())
    again(sh)
    check(has("NO GAME"), "the way on works (%s)" % text())
    z.stop(WK, z.occupant(WK))
    run(sh, 1200)
    check(has("The CTF worker has stopped."), "a worker that ends in the middle (%s)" % text())
    shot("worker-gone")
    done()
    sh = boot(ms=0)
    real = cs().step
    cs().step = lambda sh: None
    run(sh, 1000)
    check(has("the store") or has("the settings"), "before the store is there (%s)" % text())
    shot("home-waiting")
    cs().step = real
    run(sh, 2500)
    check(has("NO GAME", "Start game"), "then it goes on (%s)" % text())
    W = worker().W
    for state, why in (("nostore", "other scoring rules"), ("nostore", "cannot read the settings"), ("nostore", "waiting for the store"),
                       ("stopping", "")):
        W.state, W.why = state, why
        W.rev += 1
        run(sh, 1200)
        check(has(why or state, "STOP"), "%s, %s (%s)" % (state, why, text()))
    done()


PLACEHOLDER = "https://game.example/"


def case_phone():
    h.case("a phone game")
    net = NET[0] = fake_znet.shell_net(z)
    sh = boot(json=document(mode="phone"))
    go(sh, "Start game")
    before = list(net.calls)
    tap(sh, A)
    run(sh, 1500)
    check(worker().W.state == "on" and not has("START THE HOTSPOT?"), "A starts it without a question (%s)" % text())
    check(has("phone, GAME ON", "The game is on.", "Citizen"), "it says how players get in (%s)" % text())
    shot("phone-started")
    tap(sh, C)
    check(rows(sh) == ["Invitation", "Site address", "Scores", "New players"], "no join screen, no messages (%s)" % text())
    go(sh, "Invitation")
    check(has("In Citizen:", "INVITATION."), "where the invitation is (%s)" % text())
    check(worker().W.invite()["qr"] == "https://ctf.example.org/play/", "the worker invites to the site")
    go(sh, "Site address")
    check("https://ctf.example.org/play/" in "".join([o[3] for o in board._state["shown"] if o[0] == "text"]),
          "the site of the game (%s)" % text())
    shot("phone-home")
    go(sh, "New players")
    tap(sh, A)
    go(sh, "Invitation")
    check(has("paused", "no invitation"), "nobody is invited (%s)" % text())
    tap(sh, B)
    check(has("STOP CTF?", "Ends every session") and not has("hotspot,"), "the question names no hotspot (%s)" % text())
    shot("phone-stop")
    tap(sh, A)
    run(sh, 200)
    check(z.occupant(WK) == 0 and has("To play again:"), "B and A stop it (%s)" % text())
    check(net.calls == before and net.mode == net.MODE_STATION, "the radio is never used (%r)" % (net.calls,))
    done()

    sh = boot(json=document(mode="phone", site=PLACEHOLDER))
    check(has(">Mode", "NO", "needs a real site", "settings.json", "over USB"), "ready says it in plain words (%s)" % text())
    shot("phone-placeholder")
    go(sh, "Start game")
    tap(sh, A)
    run(sh, 1500)
    check(worker().W.state == "off" and app().msg == main().NEEDS_SITE and has("needs a real site", "over USB"),
          "a placeholder says why (%s)" % text())
    done()

    # The longest site that the settings accept.
    long = "https://ctf.example.org/" + "a" * 55 + "/"
    sh = boot(json=document(mode="phone", site=long))
    tap(sh, A)
    go(sh, "Site address")
    check(long in "".join([o[3] for o in board._state["shown"] if o[0] == "text"]), "all of it (%s)" % text())
    done()


# ---- the fake worker ----


def hotspot(**state):
    """A running hotspot game."""
    sh = boot(fake=True)
    worker().S.update(state)
    go(sh, "Start game")
    tap(sh, A)
    tap(sh, UP)
    check(has("1 OF 2", "JOIN"), "the join screen follows the start (%s)" % text())
    return sh


def secrets():
    """Whether the key is on the panel or in Controls."""
    v = app()
    return SECRET[:12] in text() or v.data is not None and "key" in v.data or v.value is not None and "key" in v.value


def case_hotspot():
    h.case("a hotspot game")
    sh = boot(fake=True)
    F = worker()
    go(sh, "Start game")
    tap(sh, A)
    check(has("START THE HOTSPOT?", "ParcelDesk-7", "Channel 5") and asked("start") == 0, "the question names it (%s)" % text())
    shot("start")
    tap(sh, A, A, B, DOWN)
    check(asked("start") == 0 and has("START THE HOTSPOT?"), "other buttons do not start it")
    tap(sh, C)
    check(asked("start") == 0 and has("NO GAME"), "C goes back")
    F.S["ssid"] = "W" * 32
    go(sh, "Start game")
    tap(sh, A)
    check(has("W" * 26), "a long name fits (%s)" % text())
    tap(sh, C)
    # The name and channel come late, and an UP before they are drawn.
    F.LATE.append("get")
    go(sh, "Start game")
    tap(sh, A)
    run(sh, 300)
    check(has("Asking the CTF worker."), "the question waits for them (%s)" % text())
    ready, board.ready = board.ready, lambda: False
    board_reply(F, *F.KEPT.pop())
    run(sh, 20)
    check(app().data is not None and has("Asking the CTF worker."), "they are there and not on the display")
    press(sh, UP)
    run(sh, 20)
    board.ready = ready
    run(sh, 200)
    check(asked("start") == 0 and has("Channel 5"), "an UP before they are shown starts nothing (%s)" % text())
    F.LATE[:] = []
    tap(sh, C)
    F.S["ssid"] = "A;b,c:\"d\\e"
    check(not secrets(), "no key so far")
    codes = []
    go(sh, "Start game")
    tap(sh, A, UP)
    check(asked("start") == 1 and asked("key") == 1, "UP starts it once")
    cqr = z.modules(FG)["cqr"]
    real = cqr.draw
    cqr.draw = lambda b, s: codes.append(s) or real(b, s)
    shot("join-wifi")
    tap(sh, A)
    check(has("2 OF 2", "OPEN", "THE", "PAGE", "B STOP", "C BACK"), "the second code (%s)" % text())
    shot("join-page")
    tap(sh, A)
    check(has("A;b,c:\"d\\e", SECRET[:12], SECRET[12:], "http://192.168.4.1/"), "all of it as text (%s)" % text())
    shot("join-text")
    tap(sh, A)
    check(codes == ["http://192.168.4.1/", "WIFI:T:WPA;S:A\;b\\,c\\:\\\"d\\\\e;P:k7-SECRET\;x\\,y\\\\9;;"], "the codes (%r)" % (codes,))
    n = asked("key")
    run(sh, 5000)
    check(asked("key") == n == 1, "the key is asked for once")
    F.S["players"] = [[1, "Ada", 10]]
    F.S["rev"] += 1
    tap(sh, C)
    check(not secrets() and has("hotspot, GAME ON", ">Join screen", "Messages", "on"), "C hides the key (%s)" % text())
    shot("home-on")
    go(sh, "Messages")
    tap(sh, A)
    check(("accept", False) in F.LOG and has("Messages are paused"), "messages pause (%s)" % text())
    tap(sh, UP, DOWN)
    check(has("paused"), "the row says so (%s)" % text())
    tap(sh, A)
    check(("accept", True) in F.LOG and has("Visitors can send messages."), "and go on (%s)" % text())
    go(sh, "Join screen")
    tap(sh, A)
    check(has("1 OF 2") and secrets(), "the join screen again")
    F.ERR["hello"] = ["busy"]
    kept = []
    for _ in range(15):
        run(sh, 100)
        kept.append(has("1 OF 2"))
    check(F.ERR["hello"] == [] and all(kept), "a busy hello leaves the code (%s)" % text())
    tap(sh, B)
    check(has("STOP CTF?") and not secrets(), "Stop drops the key (%s)" % text())
    check(has("Ends the hotspot,"), "and names the hotspot (%s)" % text())
    tap(sh, A)
    run(sh, 50)
    check(has("Hotspot", "off", "closed", "To play again:"), "and stops (%s)" % text())
    done()


def real_hotspot(**fail):
    """The real worker in hotspot mode, with a radio that fails as told."""
    net = NET[0] = fake_znet.shell_net(z)
    net.fail = fail
    return boot(json=document(mode="hotspot", channel=9), **WWW), net


def ask_start(sh):
    go(sh, "Start game")
    tap(sh, A)
    check(has("START THE HOTSPOT?", "ParcelDesk-7", "Channel 9"), "the question (%s)" % text())


def case_real_hotspot():
    h.case("a hotspot game with the real worker")
    sh, net = real_hotspot()
    ask_start(sh)
    check(net.calls == [], "nothing has started")
    tap(sh, UP)
    run(sh, 500)
    check(has("1 OF 2", "JOIN") and net.mode == net.MODE_HOTSPOT and worker().W.open, "UP starts it (%s)" % text())
    tap(sh, A, A)
    check(has("ParcelDesk-7", net.key, "http://192.168.4.1/"), "the key of the radio (%s)" % text())
    tap(sh, B, A)
    run(sh, 200)
    check(net.mode == net.MODE_OFF and z.occupant(WK) == 0 and has("Hotspot", "off", "To play again:"), "B and A stop it (%s)" % text())
    done()

    h.case("the network goes away")
    sh, net = real_hotspot()
    ask_start(sh)
    tap(sh, UP)
    run(sh, 500)
    tap(sh, A, A)
    key = net.key
    check(has(key), "the key is shown (%s)" % text())
    net.gone()
    run(sh, 2500)
    check(has("The hotspot went down.", "B STOP") and not has(key) and app().data is None, "the key goes with it (%s)" % text())
    shot("join-gone")
    tap(sh, C)
    check(has(">Join screen", "GONE", "start again"), "the first screen says so (%s)" % text())
    go(sh, "New players")
    tap(sh, A)
    check(has("The hotspot went down."), "nobody can be let in (%s)" % text())
    go(sh, "Join screen")
    tap(sh, A)
    run(sh, 1500)
    check(has("The hotspot went down.") and not has("busy"), "the join screen again (%s)" % text())
    tap(sh, B, A)
    run(sh, 200)
    check(has("To play again:"), "Stop works (%s)" % text())
    done()

    h.case("a start that takes longer than 15 seconds")
    sh, net = real_hotspot(claim=[fake_znet.EBUSY] * 4, hotspot=["never"], listen=[fake_znet.EIO] * 4)
    ask_start(sh)
    tap(sh, UP)
    check(has("Starting the hotspot.", "30 seconds", "STOP"), "it says what it does (%s)" % text())
    shot("starting")
    run(sh, 12500)
    net.phase = net.PHASE_UP
    run(sh, 3000)
    check(has("Starting the hotspot."), "it still waits (%s)" % text())
    resume(sh)
    check(has("starting the hotspot", "STOP") and not has("Start game"), "also after HOME (%s)" % text())
    run(sh, 4000)
    check(worker().W.state == "on" and has("GAME ON", "Join screen"), "then the game is there (%s)" % text())
    done()

    h.case("starts that fail")
    for fail, words in (({"hotspot": [fake_znet.EBUSY] * 9}, ("the radio refused.", "Try again.")),
                        ({"hotspot": ["silent"]}, ("the radio failed, the USB log says why.",)),
                        ({"listen": [fake_znet.EIO] * 9, "off": ["stuck"] * 99}, ("The radio did not go down", "switch the badge off"))):
        sh, net = real_hotspot(**fail)
        ask_start(sh)
        tap(sh, UP)
        run(sh, 12000)
        check(has("NO GAME") and has(*words) and not has("row Mode"), "%r: the reason (%s)" % (fail, text()))
        done()

    h.case("a start that fails while nobody looks")
    for name, hide, back in (("HOME", lambda sh: tap(sh, HOME), resume),
                             ("the Stop question", lambda sh: tap(sh, B), lambda sh: tap(sh, C))):
        sh, net = real_hotspot(hotspot=[fake_znet.EBUSY] * 9)
        ask_start(sh)
        tap(sh, UP)
        hide(sh)
        run(sh, 12000)
        check(worker().W.state == "off" and worker().W.why == "the radio refused", "%s: it has failed" % name)
        back(sh)
        run(sh, 1500)
        check(has("the radio refused.", "Try again."), "%s: the reason is there (%s)" % (name, text()))
        # A refusal for another reason does not repeat it.
        net.protected = False
        go(sh, "Start game")
        tap(sh, A, UP)
        run(sh, 1500)
        check(has("This mode cannot be played now.") and not has("the radio refused"), "%s: the next refusal (%s)" % (name, text()))
        done()

    h.case("a start the worker never took")
    sh = boot(fake=True)
    worker().S["why"] = "the radio refused"  # an older start
    worker().MUTE.append("start")
    go(sh, "Start game")
    tap(sh, A, UP, B, C)
    run(sh, 1500)
    check(has("Start game") and not has("the radio refused"), "the older reason is not said (%s)" % text())
    done()

    h.case("Stop during a start")
    sh, net = real_hotspot(hotspot=["never"])
    ask_start(sh)
    tap(sh, UP)
    run(sh, 1500)
    tap(sh, B)
    check(has("STOP CTF?"), "B asks (%s)" % text())
    tap(sh, A)
    run(sh, 300)
    check(has("Hotspot", "off", "To play again:") and z.occupant(WK) == 0 and net.mode != net.MODE_HOTSPOT, "and A stops it (%s)" % text())
    done()

    h.case("a radio that is busy")
    sh, net = real_hotspot(capabilities=[fake_znet.EBUSY])
    go(sh, "Mode")
    check(has("NO", "the radio is busy", "Try again in a moment.") and not has("Choose another mode"), "it passes (%s)" % text())
    done()


def case_stop():
    h.case("Stop from every screen")
    ways = (("home", (C,)), ("join", ()), ("join 2", (A,)), ("join text", (A, A)), ("scores", (C, DOWN, A)), ("a message", (C, DOWN, DOWN, A)))
    for name, masks in ways:
        sh = hotspot(players=[[1, "Ada", 10]])
        tap(sh, *masks)
        tap(sh, B, A)
        check(asked("stop") == 1, "from %s (%s)" % (name, text()))
        run(sh, 100)
        check(has("To play again:"), "stopped from %s (%s)" % (name, text()))
        done()
    sh = hotspot(players=[[1, "Ada", 10]])
    tap(sh, C)
    go(sh, "End Ada")
    tap(sh, A, B)
    check(has("STOP CTF?"), "from the question about a session (%s)" % text())
    tap(sh, B)
    F = worker()
    check(F.S["players"] != [] and asked("stop") == 0, "a second B is no answer")
    # Two presses at once: nobody has read the question.
    tap(sh, C)
    for m in (B, A):
        z.post(FG, z.occupant(FG), 0x4201, m)
    run(sh, 50)
    check(asked("stop") == 0 and has("STOP CTF?"), "B and A before the question is shown do not stop (%s)" % text())
    F.MUTE.append("hello")
    run(sh, 4000)
    check(has("STOP CTF?"), "a silent worker leaves the question (%s)" % text())
    tap(sh, A)
    check(asked("stop") == 1, "and A still answers it")
    done()

    # While a request of the wearer waits.
    sh = boot(fake=True)
    F = worker()
    F.MUTE.append("start")
    go(sh, "Start game")
    tap(sh, A, UP)
    check(has("Starting the hotspot.", "STOP"), "a start that takes long (%s)" % text())
    shot("starting")
    tap(sh, B, A)
    run(sh, 50)
    check(asked("stop") == 1 and has("To play again:"), "can be stopped (%s)" % text())
    done()

    h.case("a stop that is not verified")
    for name, change, words in (
            ("radio", {"stopped": {"sessions": True, "listeners": True, "radio": False, "why": "the access point is still up now, for sure"}},
             ("NOT VERIFIED", "the access point is still", "Switch the badge off")),
            ("exit", {"exit": False}, ("STILL RUNS", "In Processes, select WK and press B. Or switch the badge off."))):
        sh = hotspot(**change)
        tap(sh, B, A)
        run(sh, 3200)
        check(has(*words) and not has("To play again"), "%s (%s)" % (name, text()))
        shot("unverified-" + name)
        if name == "exit":
            worker().S["exit"] = True
            tap(sh, A)
            run(sh, 100)
            check(has("To play again"), "another try (%s)" % text())
        done()
    sh = hotspot()
    F = worker()
    F.MUTE.append("stop")
    tap(sh, B, A)
    check(has("Stopping.", "..."), "it waits (%s)" % text())
    shot("stopping")
    run(sh, 5200)
    check(has("NOT VERIFIED", "In Processes, select WK and press B. Or switch the badge off.", "TRY AGAIN") and not has("To play again"), "no answer (%s)" % text())
    shot("unverified")
    tap(sh, C)
    run(sh, 1000)
    check(has("GAME ON"), "C shows what is there (%s)" % text())
    F.MUTE.remove("stop")
    F.ERR["stop"] = ["busy", "busy"]
    tap(sh, B, A)
    run(sh, 1000)
    check(asked("stop") == 4 and has("To play again"), "busy is repeated (%s)" % text())
    done()
    sh = hotspot()
    worker().MUTE.append("stop")
    tap(sh, B, A)
    run(sh, 5200)
    controls = z.occupant(FG)
    press(sh, HOME)
    run(sh, 50)
    check(select(sh, "Processes"), "Processes is listed")
    tap(sh, A, DOWN, B)
    check(z.occupant(WK) == 0 and z.occupant(FG) == controls, "the advice, followed to the letter, ends the worker (%s)" % text())
    done()
    sh = hotspot()
    F = worker()
    tap(sh, B)
    F.MUTE.append("stop")
    F.S["die"] = False
    tap(sh, A)
    F.S["die"] = True
    run(sh, 100)
    check(has("NOT VERIFIED", "ended", "Switch the badge off") and not has("To play again"), "a crash verifies nothing (%s)" % text())
    done()


def case_errors():
    h.case("busy, silent and wrong answers")
    texts = {
        "start": (("busy", "still busy"), ("dirty", "settings have changes"), ("radio", "cannot be played now"), ("season", "other points"),
                  ("store", "cannot be read"), ("full", "no room"), ("state", "The state has changed"), ("denied", "does not know Controls"),
                  ("args", "Refused: args.")),
        "save": (("busy", "still busy"), ("store", "Not saved, or not certain."), ("full", "Not saved: the badge"), ("state", "The state has changed"),
                 ("denied", "does not know")),
        "reset": (("busy", "still busy"), ("dirty", "settings have changes"), ("store", "The reset failed"), ("args", "The season has changed."),
                  ("full", "Refused: full"), ("state", "The state has changed"), ("denied", "does not know")),
        "set": (("busy", "still busy"), ("args", "refused this value"), ("state", "The state has changed"), ("denied", "does not know")),
        "revert": (("busy", "still busy"), ("state", "The state has changed")),
    }
    ways = {"start": ("Start game", (A, UP)), "save": ("Change settings", (A, B)), "reset": ("Reset season", (A, UP, UP, UP)),
            "set": ("Change settings", (A, A)), "revert": ("Change settings", (A,))}
    sh = boot(fake=True)
    F = worker()
    F.S["dirty"] = True
    for verb in ("start", "save", "reset", "set", "revert"):
        label, masks = ways[verb]
        for err, want in texts[verb]:
            resume(sh)
            go(sh, label)
            F.ERR[verb] = [err] * (11 if err == "busy" else 1)
            n = asked(verb)
            tap(sh, *masks)
            if verb == "revert":
                go(sh, "Undo all changes")
                tap(sh, A)
            if err == "busy":
                run(sh, 12000)
            check(has(want), "%s: %s (%s)" % (verb, err, text()))
            check(asked(verb) - n == (11 if err == "busy" else 1), "%s: %s is asked %d times" % (verb, err, asked(verb) - n))
            check(F.S["state"] == "off", "no game")
        # It works again, after one "busy".
        resume(sh)
        F.ERR[verb] = ["busy"]
        if verb != "start":
            go(sh, label)
            tap(sh, *masks)
            if verb == "revert":
                go(sh, "Undo all changes")
                tap(sh, A)
            run(sh, 1200)
            check(app().good is True, "%s after busy (%s)" % (verb, text())) if verb != "set" else None
        F.ERR[verb] = []

    # No answer in time.
    for verb in ("start", "save", "reset", "set"):
        label, masks = ways[verb]
        resume(sh)
        F.MUTE.append(verb)
        go(sh, label)
        tap(sh, *masks)
        run(sh, 5000 if verb == "set" else 9900)
        check(verb == "set" or app().doing != "", "%s has more than 10 seconds" % verb)
        run(sh, 36000 if verb == "start" else 6000)  # a hotspot start gets 45 seconds
        check(has("No answer in time."), "%s without an answer (%s)" % (verb, text()))
        F.MUTE.remove(verb)

    # Reading.
    resume(sh)
    F.ERR["hello"] = ["busy"]
    run(sh, 1200)
    check(has("The worker is busy."), "a busy worker (%s)" % text())
    run(sh, 1200)
    check(not has("The worker is busy.") and has("NO GAME"), "then it goes on (%s)" % text())
    F.MUTE.append("hello")
    run(sh, 4500)
    check(has("The worker does not answer.", "STOP"), "a silent worker (%s)" % text())
    shot("silent")
    F.MUTE.remove("hello")
    run(sh, 4500)
    check(has("NO GAME", "Start game") and not has("does not answer"), "it is back (%s)" % text())
    F.ERR["ready"] = ["denied"]
    F.S["rev"] += 1
    run(sh, 1200)
    check(has("The firmware does not know Controls yet."), "no ticket yet (%s)" % text())
    run(sh, 1500)
    check(not has("does not know"), "it passes")
    F.S["players"] = [[1, "Ada", 0]]
    go(sh, "Start game")
    tap(sh, A, UP, C)
    for verb, masks in (("open", ()), ("accept", ()), ("end", (UP,))):
        for err in ("state", "busy", "sid"):
            go(sh, {"open": "New players", "accept": "Messages", "end": "End Ada"}[verb])
            F.ERR[verb] = [err] * (11 if err == "busy" else 1)
            tap(sh, A, *masks)
            run(sh, 12000 if err == "busy" else 50)
            check(has({"state": "The state has changed", "busy": "still busy", "sid": "Refused: sid" if verb != "end" else "had ended already"}[err]),
                  "%s: %s (%s)" % (verb, err, text()))
            tap(sh, C)
    F.ERR["key"] = ["busy"]
    go(sh, "Join screen")
    tap(sh, A)
    check(has("The worker is busy.") and not secrets(), "no key yet (%s)" % text())
    run(sh, 1500)
    check(has("1 OF 2"), "then it is there (%s)" % text())
    done()


def case_late():
    h.case("answers that come late")
    sh = hotspot()
    F = worker()
    tap(sh, C)
    F.LATE.append("board")
    go(sh, "Scores")
    tap(sh, A)
    run(sh, 300)
    check(has("Asking the CTF worker."), "the scores wait (%s)" % text())
    tap(sh, C)
    go(sh, "New players")
    before = text()
    rid, out = F.KEPT.pop()
    board_reply(F, rid, out)
    run(sh, 100)
    check(text() == before and app().screen == main().HOME, "a late answer does not change the next screen (%s)" % text())
    F.LATE[:] = ["key"]
    go(sh, "Join screen")
    tap(sh, A, C)
    for rid, out in F.KEPT:
        board_reply(F, rid, out)
    run(sh, 100)
    check(not secrets(), "a late key is not kept (%s)" % text())
    F.LATE[:] = []
    # A stop is not undone by the answer to what came before it.
    F.LATE.append("open")
    go(sh, "New players")
    tap(sh, A)
    check(has("One moment."), "it waits (%s)" % text())
    tap(sh, B)
    for rid, out in F.KEPT:
        board_reply(F, rid, out)
    run(sh, 50)
    check(has("STOP CTF?"), "the question stays (%s)" % text())
    done()


def board_reply(F, rid, out):
    z._s["cur"] = (WK, z.occupant(WK))
    try:
        ipc.reply(rid, out)
    finally:
        z._s["cur"] = None


def case_home():
    h.case("HOME and resume")
    ways = (("home", (C,)), ("join", ()), ("join text", (A, A)), ("scores", (C, DOWN, A)), ("end", (C, UP, A)), ("stop", (B,)))
    for name, masks in ways:
        sh = hotspot(players=[[1, "Ada", 10]])
        F = worker()
        tap(sh, *masks)
        n = asked("hello")
        press(sh, HOME)
        run(sh, 200)
        # What was pressed before the hold comes first after it.
        for m in (UP, A, A):
            z.post(FG, z.occupant(FG), 0x4201, m)
        F.S["players"] = [[2, "Bob", 0]]
        F.S["rev"] += 1
        check(select(sh, "CTF Controls"), "listed")
        press(sh, A)
        run(sh, 300)
        check(app().screen == main().HOME and has("GAME ON", "Join screen", "End Bob") and not has("Ada"), "%s: the first screen, asked again (%s)" % (name, text()))
        check(asked("hello") > n and asked("stop") == asked("end") == 0, "%s: no question goes on" % name)
        check(not secrets(), "%s: no key" % name)
        done()
    for name, masks in (("start", ("Start game", A)), ("reset", ("Reset season", A, UP, UP)), ("settings", ("Change settings", A))):
        sh = boot(fake=True)
        go(sh, masks[0])
        tap(sh, *masks[1:])
        press(sh, HOME)
        run(sh, 100)
        z.post(FG, z.occupant(FG), 0x4201, UP)
        select(sh, "CTF Controls")
        press(sh, A)
        run(sh, 200)
        tap(sh, UP)
        check(app().screen == main().HOME and has("NO GAME") and asked("start") == asked("reset") == asked("set") == 0,
              "%s: nothing goes on (%s)" % (name, text()))
        done()

    # The worker ended and a new one runs, and a request was under way.
    sh = boot()
    go(sh, "Start game")
    tap(sh, A)
    old = app().token
    press(sh, HOME)
    run(sh, 50)
    z.stop(WK, z.occupant(WK))
    run(sh, 100)
    select(sh, "CTF Controls")
    press(sh, B)
    run(sh, 300)
    press(sh, A)
    run(sh, 300)
    check(app().token != old and has("NO GAME", "Start game"), "a new worker is found (%s)" % text())
    done()
    sh = hotspot()
    F = worker()
    F.LATE.append("stop")
    tap(sh, B, A)
    press(sh, HOME)
    run(sh, 100)
    for rid, out in F.KEPT:
        board_reply(F, rid, out)
    select(sh, "CTF Controls")
    press(sh, A)
    run(sh, 300)
    check(has("HOME came before the answer.", "GAME ON"), "a stop that HOME cut off is not taken for done (%s)" % text())
    F.S["die"] = True
    run(sh, 1500)
    advice = "The stop was not verified.", "In Processes, select WK and press B. Or switch the badge off."
    check(has(*advice), "the worker ends after the resume (%s)" % text())
    shot("cut-off")
    again(sh)
    check(has("NO GAME"), "a new worker (%s)" % text())
    z.stop(WK, z.occupant(WK))
    run(sh, 1200)
    check(has("There is no game.") and not has("not verified"), "whose end is not about that stop (%s)" % text())
    done()
    sh = hotspot()
    F = worker()
    F.LATE.append("stop")
    tap(sh, B, A)
    press(sh, HOME)
    F.S["die"] = True
    run(sh, 100)
    check(z.occupant(WK) == 0 and select(sh, "CTF Controls"), "the worker ends during the hold")
    press(sh, A)
    run(sh, 300)
    check(has(*advice) and not has("There is no game."), "the resumed app says so (%s)" % text())
    done()


def case_queue():
    h.case("a full queue")
    sh = hotspot()
    F = worker()
    tap(sh, B)
    check(has("STOP CTF?"), "the question")
    seen, gen = [], z.occupant(FG)
    for _ in range(12):
        seen.append(z.post(FG, gen, 0x4201, A))
    check(-5 in seen, "the queue was full (%r)" % (seen,))
    run(sh, 300)
    check(asked("stop") == 0 and app().screen == main().HOME and has("GAME ON"), "no press of it counts (%s)" % text())
    tap(sh, B, A)
    run(sh, 50)
    check(has("To play again"), "then Stop works")
    done()


def case_blank():
    h.case("a dark display")
    sh = hotspot()
    F = worker()
    sh.set_auto_blank(10000)
    tap(sh, B)
    run(sh, 11000)
    check(sh.blanked and has("STOP CTF?"), "the display is dark while the question is open")
    tap(sh, A)
    check(not sh.blanked and asked("stop") == 0 and has("STOP CTF?"), "the press that lights it does not answer")
    tap(sh, A)
    check(asked("stop") == 1, "the next one does")
    done()


def case_memory():
    h.case("no memory")
    m_error = MemoryError()

    def short(where, name, times=1):
        """The next calls of a function run out of memory."""
        real, left = getattr(where, name), [times]

        def call(*args, **kw):
            if left[0]:
                left[0] -= 1
                raise m_error
            setattr(where, name, real)
            return real(*args, **kw)

        setattr(where, name, call)

    sh = hotspot(players=[[1, "Ada", 10]])
    F = worker()
    tap(sh, C)
    m = main()
    for name in ("lines", "row", "frame", "fold"):
        short(m, name, 3)
        app().fresh = True
        run(sh, 600)
        check(has("GAME ON", "Join screen"), "drawing goes on after %s (%s)" % (name, text()))
    short(m, "ticket")
    go(sh, "New players")
    tap(sh, A)
    run(sh, 200)
    check(asked("open") == 0 and has("Memory ran out.", "GAME ON"), "a change that was not made says so (%s)" % text())
    tap(sh, B)
    short(m, "ticket")
    tap(sh, A)
    run(sh, 200)
    check(asked("stop") == 0 and has("Memory ran out.", "GAME ON") and not has("To play again"), "a stop that was not sent says so (%s)" % text())
    real = ipc.request
    short(ipc, "request")
    run(sh, 1500)
    check(has("GAME ON"), "a poll without memory (%s)" % text())
    ipc.request = real
    tap(sh, B, A)
    run(sh, 100)
    check(has("To play again"), "then Stop works (%s)" % text())
    done()


only = sys.argv[4:]
for name in sorted([n for n in globals() if n.startswith("case_")], key=lambda n: (n != "case_game", n)):
    if not only or name[5:] in only:
        try:
            globals()[name]()
        except Exception as e:  # noqa: BLE001
            sys.print_exception(e)
            check(False, "%s was cut short: %r" % (name, e))
            del bad[:], printed[:]
            h.down()
if os.getenv("PICTURES"):
    with open(os.getenv("PICTURES"), "w") as f:
        for name in sorted(shots):
            f.write("%s\t%r\n" % (name, shots[name]))
h.finish("test_controls")
