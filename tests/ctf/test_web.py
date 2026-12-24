# SPDX-License-Identifier: Apache-2.0
#
# The CTF's hotspot mode (apps/ctf/web.py and worker.py, docs/ctf-web.md)
# under the shell of the CTF image, with the real rules, settings, store
# and page files. fake_znet.py stands in for the radio and the HTTP server. It
# starts like test_worker.py, whose helpers it uses:
#
#   micropython -X heapsize=96M test_web.py <src> <fakes> <volumes test dir>
#
# Every case ends with the check that the worker looked at no volume after its
# start() and forgot no request. Prints "test_web: ok".
import json
import sys

import fake_znet
import test_worker as t
from test_worker import (B, FG, WK, Failing, admin, answer, ask, boot, check, document, h, hello, ipc, open_app, right, run,
                         saved, send, state, ticket, wait, worker, z)

HOST, ORIGIN = "192.168.4.1", "http://192.168.4.1"
FILES = {"/": "badge.html", "/style.css": "style.css", "/rounds.js": "rounds.js", "/badge.js": "badge.js", "/page.js": "page.js"}
WWW = dict([(n, t.VOLUME["apps/ctf/www/" + n]) for n in FILES.values()])
T1, T2, T3 = "1" * 32, "2" * 32, "0123456789abcdef" * 2
MARK = "synthetic-7f3a"  # in texts that must not turn up anywhere else
S1, S2, S3, S4, S5 = ["%016x" % n for n in range(0xa1, 0xa6)]
UP = "hotspot"
ALL = {"sessions": True, "listeners": True, "radio": True}

N = fake_znet.install(z, WK)  # the znet of this boot
_launch = z._launch


def launch(slot, gen, app):
    r = _launch(slot, gen, app)
    if slot == WK and worker() and hasattr(worker(), "W"):
        worker().web._ticks = z._ticks_ms
        worker().live._ticks = z._ticks_ms
        worker().web.print = lambda *args, **kw: t.printed.append(" ".join([str(a) for a in args]))
        worker().live.print = worker().web.print
        app = worker()  # of this boot
        if type(N[0]) is fake_znet.Net:
            N[0].held = lambda: [item.req for item in app.W.web.items]
    return r


z._launch = launch

# ---- helpers ----


def up(sh=None, **changes):
    """The shell in hotspot mode, not started yet."""
    N[0] = fake_znet.shell_net(z)
    fields = {"mode": "hotspot", "channel": 9}
    fields.update(changes)
    return boot(json=document(**fields))


def begin(sh):
    check(admin(sh, "start") == {"state": "on"}, "the hotspot game starts (%r)" % (hello(sh),))


def client(path, body=None, token=None, method=None, **headers):
    fields = {"Host": HOST}
    if body is not None:
        fields["Origin"] = ORIGIN
        if type(body) is not bytes:
            body = json.dumps(body).encode()
    if token:
        fields["Cookie"] = "other=1; ctf=" + token
    for name, value in headers.items():
        fields[name] = value
    return fake_znet.Client(method or ("GET" if body is None else "POST"), path,
                            dict([(n, v) for n, v in fields.items() if v is not None]), body or b"")


def asks(sh, c):
    check(N[0].connect(c), "somebody listens")
    return c


def ended(sh, c, ms=40000):
    for _ in range(ms // 5):
        if c.closed:
            break
        sh.loop(1)
    return c


def http(sh, *args, **kw):
    """The reply to a request as (status, value). The value is a dict, or None
    if the badge closed the connection without a whole reply."""
    c = ended(sh, asks(sh, client(*args, **kw)))
    if not c.whole:
        return c.status, None
    check(c.method == "HEAD" or c.length == len(c.data), "the length is right")
    return c.status, json.loads(c.data) if c.kind == "application/json" and c.data else c.data


def api(sh, *args, **kw):
    status, value = http(sh, *args, **kw)
    check(status == 200, "status 200 (%r, %r)" % (status, value))
    return value


def join(sh, nick, token):
    return api(sh, "/api/join", {"nick": nick}, token)


def solution(me, which, **changes):
    seed = [ch[3] for ch in me["ch"] if ch[0] == which][0]
    out = {"id": which, "seed": seed, "answer": right(which, seed, "pick")}
    out.update(changes)
    return out


def message(sh, note="", contact="", sub=S1, token=None):
    return api(sh, "/api/message", {"note": note, "contact": contact, "sub": sub}, token)


def begin_at_once(sh):
    """A game whose messages follow each other without the pause, which
    case_message_quiet has."""
    begin(sh)
    worker().QUIET_MS = 0


def mail():
    """What the flash says: (note, contact) of each stored message."""
    cs = t.cs()
    out = []
    for m in cs.mailbox()[cs.MSGS]:
        contact, note = str(cs._read(cs.mail_file(m[0]), 500), "utf-8").split("\n", 1)
        out.append((note, contact))
    return out


def escaped(note, contact, sub):
    """A body as JSON.stringify() writes it, for quotes, backslashes and line
    feeds, which is all it escapes of a text that the store takes."""
    def text(s):
        return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

    return ('{"note":"%s","contact":"%s","sub":"%s"}' % (text(note), text(contact), sub)).encode()


def is_down():
    return N[0].mode == N[0].MODE_STATION or N[0].mode == N[0].MODE_OFF and N[0].phase == N[0].PHASE_DOWN


def stop(sh):
    """The reply of Stop and whether the worker has gone. It must match what
    the radio really did."""
    r = admin(sh, "stop")
    check(type(r) is dict and r.get("radio") is (N[0].mode != N[0].MODE_HOTSPOT), "Stop says what the radio did (%r)" % (r,))
    run(sh, 30)
    check(z.occupant(WK) == 0, "then the worker exits")
    return r


def done(sh):
    net = N[0]
    run(sh, 100)
    if net and net.server and not net.server.closed:
        left = [c for c in net.server.clients if not c.replied]
        check(left == [], "no request is forgotten (%r)" % ([c.path for c in left],))
    t.done()
    N[0] = None


# ---- cases ----


def case_game():
    h.case("hotspot: two players and a visitor")
    sh = up()
    net = N[0]
    check(["Radio", True, "off"] in admin(sh, "ready").get("rows", ()) and net.calls == [] and net.mode == net.MODE_STATION,
          "nothing starts by itself (%r)" % (net.calls,))
    check(admin(sh, "key") == {"err": "state"}, "no key without a game")
    begin(sh)
    check(net.calls == ["claim", "hotspot", "listen"] + ["udp_listen"] * 3, "claimed, started, listened, ports last (%r)" % (net.calls,))
    k = admin(sh, "key")
    check(k == {"ssid": "ParcelDesk-7", "key": net.key, "url": "http://192.168.4.1/"} and net.channel == 9, "the join credential (%r)" % (k,))
    check(8 <= len(k["key"]) <= 16 and not [c for c in k["key"] if c not in "abcdefghijkmnpqrstuvwxyz23456789"], "a key that is easy to type")
    check(["Radio", True, "hotspot is on"] in admin(sh, "ready").get("rows", ()), "ready says that it is on")
    check(ask(sh, "invite") == {"on": True, "qr": "http://192.168.4.1/", "line": "192.168.4.1"}, "the invitation")
    r = api(sh, "/api/board")
    check(r == {"season": "hamburg-1", "open": True, "rows": [], "messages": True}, "a visitor reads the leaderboard (%r)" % (r,))
    check(api(sh, "/api/me") == {"err": "sid"}, "and has no rounds")

    a, b = join(sh, " Ada ", T1), join(sh, "<b>Bob</b>", T2)
    check(a["nick"] == "Ada" and a["points"] == 0 and [c[:3] for c in a["ch"]] ==
          [["lease", 10, False], ["cache", 15, False], ["route", 20, False], ["relay", 30, False]],
          "a player gets the rounds (%r)" % (a,))
    check(b["nick"] == "<b>Bob</b>" and not set([c[3] for c in a["ch"]]) & set([c[3] for c in b["ch"]]), "each player has own seeds")
    check(join(sh, "Cyd", T3) == {"err": "full"} and api(sh, "/api/me", token=T3) == {"err": "sid"}, "no place for a third player")
    check(ask(sh, "round", 1, "lease") == {"seed": a["ch"][0][3], "done": False, "url": "http://192.168.4.1/#lease." + a["ch"][0][3]},
          "the badge shows the same round")

    r = api(sh, "/api/answer", solution(a, "lease"), T1)
    check(r == {"ok": True, "new": True, "points": 10, "flag": "CTF{four_messages_one_xid}"} and saved(sh) == {"Ada": ["lease"]},
          "a right answer is on flash (%r)" % (r,))
    r = api(sh, "/api/answer", solution(a, "lease"), T1)
    check(r["ok"] is True and r["new"] is False and r["points"] == 10, "a repeated one adds nothing")
    check(api(sh, "/api/answer", solution(b, "lease", answer=[0, 0, 0, 0]), T2) == {"ok": False, "new": False, "points": 0}, "a wrong one")
    check(api(sh, "/api/answer", solution(b, "lease"), T2)["new"] is True, "then the right one")
    check(api(sh, "/api/board")["rows"] == [[1, "<b>Bob</b>", 10], [1, "Ada", 10]], "the leaderboard has both")
    me = api(sh, "/api/me", token=T1)
    check(me["points"] == 10 and me["ch"][0] == ["lease", 10, True, a["ch"][0][3]] and me["ch"][1:] == a["ch"][1:],
          "a reload has the same rounds (%r)" % (me,))
    check(admin(sh, "open", False) == {"open": False} and ask(sh, "invite")["on"] is False and api(sh, "/api/board")["open"] is False and
          api(sh, "/api/answer", solution(a, "route"), T1)["points"] == 30, "without admissions the players go on")
    check(admin(sh, "end", 2) == {"ok": True} and join(sh, "Cyd", T3) == {"err": "state"}, "nobody can join then")
    check(stop(sh) == ALL and net.holder is None, "Stop")
    check(ask(sh, "hello") == ipc.MISSING and net.mode == net.MODE_OFF, "and nothing is left")
    t.done_restart(sh)
    check(state(sh) == ("off", "") and net.mode == net.MODE_OFF, "a new worker starts nothing")
    done(sh)


def case_pages():
    h.case("the pages and the list of routes")
    sh = up()
    begin(sh)
    for path, name in FILES.items():
        status, data = http(sh, path)
        check(status == 200 and data == WWW[name], "%s is %s" % (path, name))
    kinds = [ended(sh, asks(sh, client(p))).kind for p in ("/", "/page.js", "/style.css")]
    check(kinds == ["text/html; charset=utf-8", "text/javascript; charset=utf-8", "text/css; charset=utf-8"], "their types (%r)" % (kinds,))
    for path in ("/index.html", "/badge.html", "/settings.json", "/../settings.json", "/%2e%2e/settings.json", "/www/page.js", "//", "/page.js/",
                 "/worker.py", "/api", "/api/admin", "/api/stop", "/admin", "/api/key", "/api/me/", ""):
        check(http(sh, path)[0] == 404 and http(sh, path, {"nick": "x"}, T1)[0] == 404, "%r is no route" % path)
    for path, body in (("/", {}), ("/api/me", {}), ("/api/board", {}), ("/api/join", None), ("/api/answer", None)):
        check(http(sh, path, body, T1)[0] == 405, "%s has one method" % path)
    check(http(sh, "/", method="HEAD")[0] == 405, "no HEAD")
    done(sh)


def case_origin():
    h.case("another site, another name")
    sh = up()
    begin(sh)
    a = join(sh, "Ada", T1)
    for host in ("evil.example", "192.168.4.1.evil.example", "192.168.4.1:8080", "", None):
        check(http(sh, "/api/me", token=T1, Host=host) == (403, {"err": "denied"}), "Host %r reads nothing" % host)
        check(http(sh, "/api/join", {"nick": "Eve"}, T2, Host=host)[0] == 403, "Host %r changes nothing" % host)
    for origin in ("http://evil.example", "https://192.168.4.1", "http://192.168.4.1.evil.example", "null", None):
        check(http(sh, "/api/join", {"nick": "Eve"}, T2, Origin=origin)[0] == 403, "Origin %r does not join" % origin)
        check(http(sh, "/api/answer", solution(a, "lease"), T1, Origin=origin)[0] == 403, "Origin %r does not answer" % origin)
    check(len(hello(sh)["players"]) == 1 and saved(sh) == {}, "nothing has changed")
    check(api(sh, "/api/me", token=T1, Host="192.168.4.1:80")["nick"] == "Ada", "the port may be named")
    done(sh)


def case_cookie():
    h.case("stolen and stale cookies")
    sh = up()
    begin(sh)
    key = N[0].key
    a = join(sh, "Ada", T1)
    for token in (None, T2, T1[:31], T1 + "1", "A" * 32, "g" * 32, "1"):
        check(api(sh, "/api/me", token=token) == {"err": "sid"} and
              api(sh, "/api/answer", solution(a, "lease"), token) == {"err": "sid"}, "the cookie %r is nobody's" % token)
    check(join(sh, "Bob", T2[:31]) == {"err": "sid"} and join(sh, "Bob", None) == {"err": "sid"}, "no join without a whole token")
    check(join(sh, "ADA", T2) == {"err": "taken"}, "the nickname does not take over a session")
    check(ask(sh, "join", "Bob")["sid"] == 2 and join(sh, "Bob", T2) == {"err": "taken"}, "nor one from the badge's own screen")
    check(admin(sh, "end", 1) == {"ok": True}, "the wearer ends the session")
    check(api(sh, "/api/me", token=T1) == {"err": "sid"} and api(sh, "/api/answer", solution(a, "lease"), T1) == {"err": "sid"},
          "and with it the cookie, stolen or not")
    c = join(sh, "Ada", T3)
    check(c["nick"] == "Ada" and api(sh, "/api/me", token=T1) == {"err": "sid"}, "also after the player has joined again")
    check(api(sh, "/api/answer", solution(a, "lease"), T3) == {"err": "args"}, "a round of the old session is not the new one")
    check(stop(sh) == ALL, "Stop")
    t.done_restart(sh)
    N[0].watches = 0
    begin(sh)
    check(api(sh, "/api/me", token=T3) == {"err": "sid"}, "a cookie ends with the game")
    check(N[0].key != key, "every game has a new key")
    done(sh)


def case_repeats():
    h.case("lost replies and repeats")
    sh = up()
    begin(sh)
    c = asks(sh, client("/api/join", {"nick": "Ada"}, T1))
    c.takes = False
    run(sh, 60)
    check(c.replied and not c.data, "the reply to the join is lost")
    c.leave()
    a = join(sh, "Ada", T1)
    check(a.get("nick") == "Ada" and len(hello(sh)["players"]) == 1, "the same request gets the same session (%r)" % (a,))
    slow = Failing("award", late=True)
    c = asks(sh, client("/api/answer", solution(a, "lease"), T1))
    for _ in range(100):
        if worker().W.jobs:
            break
        sh.loop(1)
    c.leave()
    run(sh, 200)
    slow.end()
    check(saved(sh) == {"Ada": ["lease"]}, "the award is saved although the player has gone")
    r = api(sh, "/api/answer", solution(a, "lease"), T1)
    check(r["ok"] and not r["new"] and r["points"] == 10, "and the repeated answer hears it")
    # Two at once: one waits for the store, the other is told to come back.
    two = [asks(sh, client("/api/answer", solution(a, "cache"), T1)) for _ in range(2)]
    out = [json.loads(ended(sh, c).data) for c in two]
    check([x for x in out if x.get("new")] and len([x for x in out if x.get("new")]) == 1 and saved(sh) == {"Ada": ["lease", "cache"]},
          "two at once give one award (%r)" % (out,))
    done(sh)


def case_abandoned():
    h.case("an abandoned request next to its retry")
    # A request can wait for a place while its page gives up and asks again.
    # The badge then serves both.
    sh = up()
    begin_at_once(sh)

    def twice(path, body, token=None):
        two = [client(path, body, token), client(path, body, token)]
        two[0].takes = False
        for c in two:
            asks(sh, c)
        out = json.loads(ended(sh, two[1]).data)
        two[0].leave()
        return out

    a = twice("/api/join", {"nick": "Ada"}, T1)
    check(a.get("nick") == "Ada" and len(hello(sh)["players"]) == 1, "a join runs twice and gives one session (%r)" % (a,))
    b = join(sh, "Bob", T2)
    check(b.get("nick") == "Bob", "the other place is still free (%r)" % (b,))
    twice("/api/answer", solution(a, "lease"), T1)
    run(sh, 200)
    r = api(sh, "/api/answer", solution(a, "lease"), T1)
    check(r["ok"] and r["points"] == 10 and saved(sh) == {"Ada": ["lease"]}, "an answer gives its points once (%r)" % (r,))
    body = {"note": "once", "contact": "", "sub": S1}
    twice("/api/message", body)
    run(sh, 200)
    check(api(sh, "/api/message", body) == {"ok": True} and mail() == [("once", "")], "a message is stored once (%r)" % (mail(),))
    done(sh)


def case_late_join():
    h.case("a late copy of a join after the session was ended")
    # The copy can wait for a place while the wearer ends the session.
    sh = up()
    begin(sh)
    body = {"nick": "Ada", "n": "0123456789abcdef"}
    a = api(sh, "/api/join", body, T1)
    check(a.get("nick") == "Ada" and api(sh, "/api/join", body, T1) == a, "a repeat gets the same session")
    check(admin(sh, "end", 1) == {"ok": True}, "the wearer ends it")
    check(api(sh, "/api/join", body, T1) == {"err": "ended"} and api(sh, "/api/me", token=T1) == {"err": "sid"},
          "the copy brings nothing back")
    b = api(sh, "/api/join", {"nick": "Ada", "n": "fedcba9876543210"}, T1)
    check(b.get("nick") == "Ada", "a new try joins (%r)" % (b,))
    done(sh)


def case_bad_requests():
    h.case("malformed, large and slow requests")
    sh = up()
    begin(sh)
    a = join(sh, "Ada", T1)
    for body in (b"", b"{", b"[]", b"1", b"null", b"\xff\xfe", b"[" * 200, b'{"nick": "Bob"} x'):
        check(http(sh, "/api/join", body, T2) == (400, {"err": "args"}), "%r is no request" % body[:20])
    # Bytes that are not UTF-8, five at once: none of them may keep its place.
    for bad in (lambda: client("/api/join", b'{"nick": "\xff"}', T2), lambda: client("/api/me", token=T1, Cookie=b"ctf=\xff"),
                lambda: client("/api/me", Host=b"\xff"), lambda: client("/api/join", {"nick": "Bob"}, T2, Origin=b"\xff")):
        for c in [asks(sh, bad()) for _ in range(5)]:
            ended(sh, c, 2000)
            check(c.whole and (c.status, json.loads(c.data)) == (400, {"err": "args"}), "bytes that are no text (%r)" % (c.status,))
        check(api(sh, "/api/me", token=T1)["nick"] == "Ada", "and the next request gets its reply")
    # Whatever else fails without arguments does not keep a place for ever.
    real = fake_znet.Request.header

    def broken(*args):
        raise OSError()

    fake_znet.Request.header = broken
    c = ended(sh, asks(sh, client("/api/me", token=T1)))
    fake_znet.Request.header = real
    check(c.closed and c.status is None and worker().W.web.items == [], "a request that cannot be worked on is given up")
    for nick in (None, 5, "", " ", "x" * 17, "é", ["Bob"], {"a": 1}):
        check(join(sh, nick, T2) == {"err": "nick"}, "%r is no nickname" % (nick,))
    for change, code in (({"id": "nope"}, "off"), ({"id": "ranges"}, "off"), ({"id": None}, "off"), ({"id": ["lease"]}, "off"),
                         ({"seed": "00000000"}, "args"), ({"seed": None}, "args"), ({"answer": None}, "args"),
                         ({"answer": "UUUUUU"}, "args"), ({"answer": [1.5]}, "args"), ({"answer": [True]}, "args")):
        check(api(sh, "/api/answer", solution(a, "lease", **change), T1) == {"err": code}, "%r is %s" % (change, code))
    c = ended(sh, asks(sh, client("/api/join", b'{"nick": "Bob", "x": "' + b"x" * 5000 + b'"}', T2)))
    check(c.closed and c.status is None and len(hello(sh)["players"]) == 1, "a large body is cut off")
    c = client("/api/join", {"nick": "Bob"}, T2)
    c.pace = 0
    t0 = z._ticks_ms()
    ended(sh, asks(sh, c))
    check(c.status is None and 4900 < z._ticks_ms() - t0 < 7000, "a body that does not come is given up")

    # Five that do nothing hold every place, and only for a time.
    idle = [client("/api/join", {"nick": "Bob"}, T2) for _ in range(5)]
    for c in idle:
        c.pace = 0
        asks(sh, c)
    check(api(sh, "/api/me", token=T1)["nick"] == "Ada", "the next client gets its reply after them")
    stalled = [asks(sh, client("/page.js")) for _ in range(5)]
    for c in stalled:
        c.takes = False
    check(api(sh, "/api/me", token=T1)["nick"] == "Ada" and not [c for c in stalled if c.whole], "also after five that read nothing")
    check(N[0].most == 5 and worker().W.web.items == [], "never more than five")
    done(sh)


def case_store():
    h.case("the store fails during a game")
    sh = up()
    begin(sh)
    a = join(sh, "Ada", T1)
    f = Failing("award", t.ENOSPC, t.ENODEV)
    check(api(sh, "/api/answer", solution(a, "lease"), T1) == {"err": "full"} and
          api(sh, "/api/answer", solution(a, "lease"), T1) == {"err": "store"} and saved(sh) == {}, "no success without the award")
    f.end()
    check(api(sh, "/api/answer", solution(a, "lease"), T1)["new"] is True, "and it can be sent again")
    f, g = Failing("award", t.EIO, late=True), Failing("season", t.EIO)
    check(api(sh, "/api/answer", solution(a, "cache"), T1) == {"err": "store"}, "an uncertain end is no success")
    check(api(sh, "/api/answer", solution(a, "cache"), T1) == {"err": "busy"}, "it waits for a new look")
    run(sh, 7000)
    f.end()
    g.end()
    r = api(sh, "/api/answer", solution(a, "cache"), T1)
    check(r["ok"] and not r["new"] and r["points"] == 25, "which finds the award")
    # An award that takes longer than a client should wait.
    real = t.store().result

    def never(n):
        raise OSError(11)

    t.store().result = never
    t0 = z._ticks_ms()
    check(api(sh, "/api/answer", solution(a, "route"), T1) == {"err": "busy"} and 9900 < z._ticks_ms() - t0 < 12000, "a slow store is busy")
    t.store().result = real
    run(sh, 2000)
    check(api(sh, "/api/answer", solution(a, "route"), T1)["points"] == 45, "and the award was not lost")

    h.case("other scoring rules during a game")
    other = {"rules": [["lease", 99]], "players": []}
    b = join(sh, "Bob", T2)
    f, real = Failing("award", t.EIO), t.cs().season
    t.cs().season = lambda name: other
    N[0].fail["off"] = [fake_znet.EBUSY, fake_znet.EBUSY]
    api(sh, "/api/answer", solution(b, "lease"), T2)
    run(sh, 6000)
    check(state(sh) == ("nostore", "other scoring rules") and is_down() and N[0].holder is None, "the game and its network end")
    t.cs().season = real
    check(stop(sh) == ALL, "Stop works")
    done(sh)


def case_start_fails():
    h.case("a start that fails")
    refused = "the radio refused"
    for fail, why, code in (
            ({"claim": [fake_znet.EPERM]}, refused, "radio"), ({"claim": [fake_znet.EBUSY] * 9}, refused, "radio"),
            ({"hotspot": [fake_znet.ENOTSUP]}, refused, "radio"), ({"hotspot": [fake_znet.EBUSY] * 9}, refused, "radio"),
            ({"hotspot": ["silent"]}, "the radio failed, the USB log says why", "radio"), ({"hotspot": ["never"]}, "the network did not start", "radio"),
            ({"listen": [fake_znet.EIO] * 9}, "the server did not start", "radio"),
            ({"page": [t.EIO]}, "cannot read the pages", "store"), ({"page": [None]}, " is missing", "store")):
        sh = up()
        net, page = N[0], t.cs().page
        name = list(fail)[0]
        if name == "page":
            if fail["page"][0]:
                Failing("page", *fail["page"])
            else:
                t.cs().page = lambda name: None
        else:
            net.fail = dict([(n, list(x)) for n, x in fail.items()])
        q = send(["admin", ticket(), "start"], 60000)
        wait(sh, q)
        check(q[3] == (0, {"err": code}), "%r: %s (%r)" % (fail, code, q[3]))
        check(state(sh)[0] == "off" and state(sh)[1].endswith(why) and hello(sh)["open"] is False, "and says why (%r)" % (state(sh),))
        check((net.mode == net.MODE_STATION) == (name in ("claim", "hotspot") and type(fail[name][0]) is int),
              "without a hotspot the saved network stays")
        check(net.mode != net.MODE_HOTSPOT and net.holder is None and (net.server is None or net.server.closed), "the radio is down")
        net.fail = {}
        t.cs().page = page
        begin(sh)
        check(hello(sh)["why"] == "" and http(sh, "/")[0] == 200, "the next start works")
        check(stop(sh) == ALL, "and stops")
        done(sh)

    h.case("a start that needs time")
    sh = up()
    N[0].fail = {"claim": [fake_znet.EBUSY], "hotspot": [fake_znet.EBUSY, "slow"], "listen": [fake_znet.EIO]}
    q = send(["admin", ticket(), "start"], 60000)
    run(sh, 1500)
    check(q[3] is None and hello(sh)["open"] is False and state(sh) == ("off", "starting the hotspot"), "no admissions before it is up")
    check(admin(sh, "start") == {"err": "busy"} and admin(sh, "set", "players", 1) == {"err": "busy"}, "the start is under way")
    wait(sh, q)
    check(q[3] == (0, {"state": "on"}) and N[0].calls == ["claim", "claim", "hotspot", "hotspot", "listen", "listen"] + ["udp_listen"] * 3,
          "it works in the end")
    done(sh)

    h.case("a start that raises EBUSY and still runs")
    sh = up()
    N[0].fail = {"hotspot": ["late"]}
    q = send(["admin", ticket(), "start"], 60000)
    wait(sh, q)
    check(q[3] == (0, {"state": "on"}), "it works in the end (%r)" % (q[3],))
    check(N[0].calls.count("hotspot") == 1 and len(N[0].keys) == 1, "it is not started again (%r)" % (N[0].calls,))
    check(admin(sh, "key")["key"] == N[0].keys[0], "and the key is the one of the network")
    check(stop(sh) == ALL, "and stops")
    done(sh)

    h.case("a radio that does not go down after a failed start")
    sh = up()
    N[0].fail = {"listen": [fake_znet.EIO] * 5, "off": ["stuck"] * 12}
    q = send(["admin", ticket(), "start"], 60000)
    wait(sh, q)
    check(q[3] == (0, {"err": "radio"}) and state(sh) == ("off", "the radio did not go down"), "the wearer is told (%r)" % (state(sh),))
    check(["Radio", False, "did not go down"] in admin(sh, "ready").get("rows", ()), "ready says so")
    run(sh, 12000)
    check(is_down() and ["Radio", True, "off"] in admin(sh, "ready").get("rows", ()), "it goes on trying")
    done(sh)

    h.case("a radio that is busy")
    sh = up()
    N[0].fail = {"capabilities": [fake_znet.EBUSY] * 2}
    check(admin(sh, "start") == {"err": "busy"} and ["Mode", False, "the radio is busy"] in admin(sh, "ready").get("rows", ()),
          "is no missing hotspot")
    begin(sh)
    check(stop(sh) == ALL, "and starts later")
    done(sh)

    h.case("images without a hotspot")
    for net in (None, fake_znet, fake_znet.shell_net(z)):
        sh = up()
        N[0] = net
        if type(net) is fake_znet.Net:
            net.protected = False
        t.press(sh, t.HOME)
        z.stop(WK, z.occupant(WK))
        run(sh, 50)
        open_app(sh, "CTF Controls", B)
        open_app(sh, "CTF Controls")
        run(sh, 100)
        check(admin(sh, "start") == {"err": "radio"} and state(sh) == ("off", "") and
              ["Mode", False, "hotspot not in this image"] in admin(sh, "ready").get("rows", ()), "start answers radio")
        check(admin(sh, "stop") == ALL, "and Stop works")
        N[0] = None
        run(sh, 30)
        t.done()


def case_link_loss():
    h.case("the network goes away")
    sh = up()
    begin(sh)
    net = N[0]
    a = join(sh, "Ada", T1)
    c = asks(sh, client("/page.js"))
    c.takes = False
    run(sh, 60)
    net.gone()
    run(sh, 100)
    calls = net.calls[:]
    check(hello(sh)["open"] is False and state(sh) == ("on", "the hotspot went down"), "no admissions (%r)" % (state(sh),))
    check(["Radio", False, "hotspot went down"] in admin(sh, "ready").get("rows", ()) and admin(sh, "key") == {"err": "radio"} and
          admin(sh, "open", True) == {"err": "radio"} and ask(sh, "invite")["on"] is False, "and no invitation")
    check(t.solve(sh, 1, "lease")["ok"] is True, "the player can go on at the badge")
    run(sh, 20000)
    check(net.mode == net.MODE_OFF and "hotspot" not in net.calls[len(calls):] and net.calls.count("hotspot") == 1, "nothing starts it again")
    check(stop(sh) == ALL, "Stop")
    check(a["nick"] == "Ada", "(the player had joined)")
    done(sh)

    h.case("another network in its place")
    sh = up()
    begin(sh)
    N[0].epoch += 1
    run(sh, 2500)
    check(is_down() and hello(sh)["open"] is False, "a network that is not the one started is taken down")
    done(sh)


def case_stop():
    h.case("Stop in every state")
    # Before a game, in each step of a start, in a game with work under way.
    sh = up()
    check(stop(sh) == ALL and N[0].calls == [] and N[0].mode == N[0].MODE_STATION, "before a game it leaves the saved network alone")
    done(sh)
    for fail in ({"claim": [16] * 9}, {"hotspot": [16] * 9}, {"hotspot": ["never"]}, {"listen": [5] * 9}, {}):
        sh = up()
        N[0].fail = fail
        send(["admin", ticket(), "start"], 60000)
        run(sh, 300 if fail else 6)
        check(state(sh)[0] == "off", "%r: the start is under way" % (fail,))
        before = N[0].mode
        check(stop(sh) == ALL and N[0].holder is None, "Stop ends it")
        check((N[0].mode == N[0].MODE_STATION) == (before == N[0].MODE_STATION), "and leaves the saved network alone if there was no hotspot")
        run(sh, 3000)
        check("hotspot" not in N[0].calls or is_down(), "and it stays down")
        done(sh)

    sh = up()
    begin(sh)
    a = join(sh, "Ada", T1)
    busy = [asks(sh, client("/page.js")) for _ in range(2)]
    late = client("/api/join", {"nick": "Bob"}, T2)
    late.pace = 0
    asks(sh, late)
    run(sh, 60)
    asks(sh, client("/api/answer", solution(a, "lease"), T1))
    sh.loop(2)
    server = N[0].server
    check(stop(sh) == ALL and server.closed and not [c for c in busy + [late] if not c.closed], "in a game, with requests under way")
    done(sh)

    h.case("Stop with a radio that is slow to go down")
    sh = up()
    begin(sh)
    server = N[0].server
    N[0].fail["off"] = [fake_znet.EBUSY, "stuck"]
    q = send(["admin", ticket(), "stop"], 20000)
    run(sh, 500)
    check(q[3] is None and state(sh)[0] == "stopping" and hello(sh)["open"] is False and worker().W.sids == [0, 0] and server.closed,
          "admissions, sessions and the server end at once")
    check(ask(sh, "join", "Bob") == {"err": "state"}, "nobody joins")
    q2 = send(["admin", ticket(), "stop"], 20000)
    wait(sh, q, q2)
    check(q[3] == (0, {"err": "busy"}) and q2[3] == (0, ALL) and is_down(), "the last one who asks gets the reply (%r, %r)" % (q[3], q2[3]))
    run(sh, 30)
    check(z.occupant(WK) == 0, "then the worker exits")
    done(sh)

    h.case("Stop with a radio that does not go down")
    for what in ("stuck", fake_znet.EBUSY):
        sh = up()
        begin(sh)
        N[0].fail["off"] = [what] * 99
        q = send(["admin", ticket(), "stop"], 20000)
        wait(sh, q)
        check(q[3] == (0, {"sessions": True, "listeners": True, "radio": False, "why": "the radio did not go down"}) and not is_down(),
              "%r is no success (%r)" % (what, q[3]))
        run(sh, 30)
        check(z.occupant(WK) == 0, "the worker exits, and the firmware ends the network")
        done(sh)


def case_memory():
    h.case("memory runs out at the calls of the radio and the server")
    sh = up()
    begin(sh)
    a = join(sh, "Ada", T1)
    web, net = worker().web, N[0]
    for name in ("reply", "readinto", "header"):
        real = getattr(fake_znet.Request, name)
        left = [2]

        def short(*args, **kw):
            if left[0]:
                left[0] -= 1
                raise MemoryError() if left[0] else OSError()
            return real(*args, **kw)

        setattr(fake_znet.Request, name, short)
        check(api(sh, "/api/answer", solution(a, "lease"), T1)["points"] == 10, "%s() is made again" % name)
        setattr(fake_znet.Request, name, real)
    real, left = net.info, [3]

    def info():
        if left[0]:
            left[0] -= 1
            raise MemoryError()
        return real()

    net.info = info
    q = send(["admin", ticket(), "stop"], 20000)
    wait(sh, q)
    check(q[3] == (0, ALL) and is_down() and web is not None, "Stop goes on until it knows")
    run(sh, 30)
    done(sh)


def several(sh, n, path="/api/board"):
    """n requests that reach the worker in one batch."""
    qs = [asks(sh, client(path)) for _ in range(n)]
    N[0].step()
    return qs


def settled(sh, qs, what):
    """Each request was answered or its connection closed, soon."""
    for c in qs:
        ended(sh, c, 2000)
    check([c.closed for c in qs] == [True] * len(qs), "%s: every request is answered or closed (%r)" % (what, [(c.status, c.closed) for c in qs]))


class NoAppend:
    """The worker's list of requests, with no memory for the first append.
    MicroPython lets a subclass of list append nothing."""

    def __init__(self):
        self.all, self.left = [], 1

    def append(self, item):
        if self.left:
            self.left -= 1
            raise MemoryError()
        self.all.append(item)

    def __getitem__(self, at):
        return self.all[at]

    def __len__(self):
        return len(self.all)

    def remove(self, item):
        self.all.remove(item)

    def clear(self):
        self.all.clear()


def case_intake_memory():
    h.case("memory runs out while requests are taken in")
    sh = up()
    begin(sh)
    web, mod, net = worker().W.web, worker().web, N[0]
    real_item = mod.Item
    for failing in ((1,), (2,), (1, 2, 3, 4, 5)):
        made = [0]

        def item(req):
            made[0] += 1
            if made[0] in failing:
                raise MemoryError()
            return real_item(req)

        mod.Item = item
        qs = several(sh, 5)
        settled(sh, qs, "no memory for the Item %r" % (failing,))
        mod.Item = real_item
        check(len([c for c in qs if c.whole]) == 5 - len(failing), "and the others are answered (%r)" % (failing,))

    web.items = NoAppend()
    qs = several(sh, 3)
    settled(sh, qs, "no memory to append")
    check(len([c for c in qs if c.whole]) == 2 and web.items.left == 0, "and the others are answered")
    web.items = []

    # A look at the link that fails for lack of memory loses no request.
    real_info, left = net.info, [1]

    def info():
        if left[0]:
            left[0] -= 1
            raise MemoryError()
        return real_info()

    net.info = info
    net.post(fake_znet.Record(0, 1, None))
    qs = several(sh, 3)
    settled(sh, qs, "no memory at the link")
    check(left == [0] and len([c for c in qs if c.whole]) == 3, "all three are answered")
    net.info = real_info
    check(worker().W.web.items == [] and http(sh, "/api/board")[0] == 200, "and the server goes on")
    done(sh)


def case_full():
    h.case("a request while every place of the worker is taken")
    sh = up()
    begin(sh)
    a, b = join(sh, "Ada", T1), join(sh, "Bob", T2)
    real = t.store().result

    def never(n):
        raise OSError(11)

    def answers():
        return [asks(sh, client("/api/answer", solution(me, which), token)) for me, token, which in
                ((a, T1, "lease"), (a, T1, "cache"), (a, T1, "route"), (b, T2, "lease"), (b, T2, "cache"))]

    t.store().result = never
    qs = answers()
    run(sh, 200)
    check(len(worker().W.web.items) == 5 and not [c for c in qs if c.closed], "five wait for the store")
    fake_znet.PLACES = 7
    c = ended(sh, asks(sh, client("/api/board")), 1000)
    check(c.closed and c.status is None and c not in N[0].dropped, "a request over the limit is closed (%r)" % (c.status,))
    fake_znet.PLACES = 5
    for q in qs:
        q.leave()
    c = ended(sh, asks(sh, client("/api/board")), 1000)
    check(c.whole and c.status == 200, "clients that have gone hold no place (%r, %r)" % (c.status, c.closed))
    t.store().result = real
    run(sh, 2000)
    check(worker().W.jobs == [], "the store has done its work")
    done(sh)


def case_late_answer():
    h.case("an answer that comes after its deadline")
    sh = up()
    begin(sh)
    a = join(sh, "Ada", T1)
    mod = worker().web
    real = mod.Item.answer

    def late(item, out):
        real(item, out)
        item.due = worker().time.ticks_add(mod._ticks(), -1)

    mod.Item.answer = late
    c = ended(sh, asks(sh, client("/api/answer", solution(a, "lease"), T1)))
    check(c.whole and json.loads(c.data).get("new") is True, "is still sent (%r, %r)" % (c.status, c.data))
    # And nothing goes on for ever.
    reply = fake_znet.Request.reply

    def short(*args, **kw):
        raise MemoryError()

    fake_znet.Request.reply = short
    t0 = z._ticks_ms()
    c = ended(sh, asks(sh, client("/api/answer", solution(a, "cache"), T1)))
    check(c.closed and c.status is None and z._ticks_ms() - t0 < 12000 and worker().W.web.items == [],
          "one that cannot be sent is given up (%d)" % (z._ticks_ms() - t0))
    fake_znet.Request.reply, mod.Item.answer = reply, real
    done(sh)


def case_quiet():
    h.case("the timer runs only while something is to be written")
    sh = up()
    begin(sh)
    web, turns = worker().W.web, [0]
    real = web.later

    def later():
        turns[0] += 1
        real()

    web.later = later
    api(sh, "/api/board")
    run(sh, 100)
    c = client("/api/join", {"nick": "Ada"}, T1)
    c.pace = 0
    asks(sh, c)
    run(sh, 100)
    turns[0] = 0
    run(sh, 1000)
    check(turns[0] == 0 and not web.timer and web.items != [], "a body that is waited for costs nothing (%d)" % turns[0])
    web.later = real
    c.leave()
    done(sh)


def case_message():
    h.case("a message to the wearer")
    sh = up()
    begin_at_once(sh)
    a = join(sh, "Ada", T1)
    join(sh, "Bob", T2)
    check(api(sh, "/api/board")["messages"] is True and join(sh, "Cyd", T3) == {"err": "full"}, "both places are taken")
    ok = {"ok": True}
    check(message(sh, note="note only " + MARK) == ok, "a visitor leaves a note")
    check(message(sh, contact="contact only " + MARK, sub=S2) == ok, "or a contact")
    check(message(sh, "both " + MARK, MARK + "@example.org", S3, T1) == ok, "or both, also as a player")
    script = '<script>x()</script>\' " & \\ \u00e9\u20ac'
    check(message(sh, script, "<img src=x onerror=y>", S4) == ok, "markup is text")
    check(mail() == [("note only " + MARK, ""), ("", "contact only " + MARK), ("both " + MARK, MARK + "@example.org"),
                     (script, "<img src=x onerror=y>")], "they are on flash, as sent (%r)" % (mail(),))
    check(message(sh, note="note only " + MARK) == ok and len(mail()) == 4, "a repeat is a success and stores nothing")
    check(admin(sh, "open", False) == {"open": False} and message(sh, "no new players", sub=S5) == ok, "also without admissions")
    seen = [hello(sh), api(sh, "/api/board"), api(sh, "/api/me", token=T1), saved(sh), admin(sh, "ready"), t.printed]
    check(MARK not in repr(seen) and t.printed == [], "nothing printed, and no text in a reply, event or score")

    # What is no message.
    before = mail()
    for change in ({"note": "\u00e9" * 140 + "x"}, {"note": "x" * 281}, {"contact": "x" * 121}, {"contact": "\u20ac" * 41},
                   {"note": "a\tb"}, {"note": "a\x00b"}, {"contact": "a\nb"}, {"note": " ", "contact": " "}, {"note": None},
                   {"contact": 5}, {"note": ["x"]}, {"sub": None}, {"sub": 5}, {"sub": ""}, {"sub": "0" * 15}, {"sub": "0" * 17},
                   {"sub": "g" * 16}, {"sub": " " + "0" * 15}):
        value = {"note": "x", "contact": "", "sub": "f" * 16}
        value.update(change)
        check(api(sh, "/api/message", value) == {"err": "args"}, "%r is args" % (change,))
    for body in (b"", b"[]", b'{"note":"\xff","contact":"","sub":"' + b"0" * 16 + b'"}', b'{"note":"x"'):
        check(http(sh, "/api/message", body) == (400, {"err": "args"}), "%r is no request" % body[:20])
    check(http(sh, "/api/message", b'{"note":"\\ud800","contact":"","sub":"' + b"0" * 16 + b'"}')[1] == {"err": "args"},
          "a surrogate alone is no text")
    full = {"note": "x", "contact": "", "sub": "f" * 16}
    for host in ("evil.example", None):
        check(http(sh, "/api/message", full, Host=host)[0] == 403, "Host %r leaves nothing" % host)
    for origin in ("http://evil.example", "null", None):
        check(http(sh, "/api/message", full, Origin=origin)[0] == 403, "Origin %r does not leave a message" % origin)
    check(http(sh, "/api/message")[0] == 405 and http(sh, "/api/message", method="DELETE")[0] == 405, "one method")
    for path in ("/api/messages", "/api/message/1", "/api/mail", "/api/inbox"):
        check(http(sh, path)[0] == 404 and http(sh, path, full)[0] == 404, "%s is no route" % path)
    check(mail() == before, "none of this is stored")

    # Lines, and the largest message.
    check(message(sh, "a\r\nb\rc\n\nd", sub="1" * 16) == ok and mail()[-1] == ("a\nb\nc\n\nd", ""), "lines end in LF")
    check(message(sh, "x" * 278 + "\r\ny", sub="2" * 16) == ok and len(mail()[-1][0]) == 280, "280 bytes after that")
    note, contact = '"' * 279 + "\n", "\\" * 120
    body = escaped(note, "\\" * 120, "3" * 16)
    check(len(body) == 849 and json.loads(body)["note"] == note, "the longest the page can send (%d)" % len(body))
    check(api(sh, "/api/message", body) == ok and mail()[-1] == (note, contact), "is stored")
    body = escaped("padded", "", "4" * 16)
    check(api(sh, "/api/message", body + b" " * (1024 - len(body))) == ok, "1024 bytes are read")
    body = escaped("one more byte", "", "5" * 16)
    check(http(sh, "/api/message", body + b" " * (1025 - len(body))) == (None, None), "1025 bytes are not")
    check(http(sh, "/api/join", b'{"nick": "Cyd"}' + b" " * 242, T3) == (None, None), "the other routes keep their 256")
    check(len(mail()) == len(before) + 4, "nothing else was stored")
    done(sh)


def case_message_refused():
    h.case("messages paused and a full mailbox")
    sh = up(inbox={"acceptMessages": False, "capacity": 1})
    begin_at_once(sh)
    ok = {"ok": True}
    check(api(sh, "/api/board")["messages"] is False and message(sh, "x") == {"err": "state"} and mail() == [], "paused at the start")
    check(admin(sh, "accept", True) == {"accept": True} and api(sh, "/api/board")["messages"] is True and message(sh, "x") == ok,
          "the wearer opens them")
    check(message(sh, "y", sub=S2) == {"err": "full"} and message(sh, "x") == ok, "full, but a repeat is a success")
    check(admin(sh, "accept", False) == {"accept": False} and message(sh, "y", sub=S2) == {"err": "state"} and message(sh, "x") == ok,
          "and so while paused")
    check(mail() == [("x", "")], "one message")
    done(sh)

    h.case("the store fails a message")
    sh = up()
    begin_at_once(sh)
    for errors, late in (((t.EIO,), False), ((t.ENODEV,), False), ((t.EIO,), True)):
        f = Failing("mail_append", *errors, late=late)
        check(message(sh, "x") == {"err": "store"}, "no success before the store has it (%r, %r)" % (errors, late))
        f.end()
    check(len(mail()) == 1 and message(sh, "x") == {"ok": True} and len(mail()) == 1, "the repeat of a stored one adds nothing")

    # A reply that is lost, and a slow store.
    c = asks(sh, client("/api/message", {"note": "lost", "contact": "", "sub": S2}))
    c.takes = False
    run(sh, 60)
    check(c.replied and not c.data, "the reply is lost")
    c.leave()
    check(message(sh, "lost", sub=S2) == {"ok": True} and len(mail()) == 2, "the repeat stores one message")
    real = t.store().result

    def never(n):
        raise OSError(11)

    t.store().result = never
    c = asks(sh, client("/api/message", {"note": "slow " + MARK, "contact": "", "sub": S3}))
    run(sh, 300)
    check([j.text for j in worker().W.jobs] == [None] and [i.body for i in worker().W.web.items] == [None],
          "the store has the text, and the worker keeps no copy")
    check(message(sh, "other", sub=S4) == {"err": "busy"}, "one message at a time")
    t0 = z._ticks_ms()
    ended(sh, c)
    check(c.whole and json.loads(c.data) == {"err": "busy"} and 9000 < z._ticks_ms() - t0 + 1500 < 13000, "a slow store is busy")
    t.store().result = real
    run(sh, 2000)
    check(worker().W.jobs == [] and message(sh, "slow " + MARK, sub=S3) == {"ok": True} and len(mail()) == 3, "and the message was not lost")
    done(sh)

    h.case("a store without a mailbox")
    sh = up()
    real = t.cs().Store.mail_append
    del t.cs().Store.mail_append
    begin_at_once(sh)
    check(api(sh, "/api/board")["messages"] is False and message(sh, "x") == {"err": "off"}, "off")
    t.cs().Store.mail_append = real
    done(sh)


def case_message_burst():
    h.case("five at once, with an award between them")
    sh = up()
    begin_at_once(sh)
    a = join(sh, "Ada", T1)
    subs = (S1, S2, S3, S4)
    bodies = [{"note": "burst", "contact": "", "sub": s} for s in subs]
    qs = [asks(sh, client("/api/message", bodies[0])), asks(sh, client("/api/message", bodies[1])),
          asks(sh, client("/api/answer", solution(a, "lease"), T1)),
          asks(sh, client("/api/message", bodies[2])), asks(sh, client("/api/message", bodies[3]))]
    out = [json.loads(ended(sh, c).data) for c in qs]
    award, rest = out.pop(2), out
    check(award.get("new") is True and saved(sh) == {"Ada": ["lease"]}, "the award is not held up (%r)" % (award,))
    check(rest.count({"ok": True}) == 1 and rest.count({"err": "busy"}) == 3 and len(mail()) == 1, "one message job (%r)" % (rest,))
    check([message(sh, "burst", sub=s) for s in subs] == [{"ok": True}] * 4 and len(mail()) == 4, "the others come again")

    # Messages whose body is slow.
    c = client("/api/message", {"note": "never", "contact": "", "sub": S5})
    c.pace = 0
    t0 = z._ticks_ms()
    ended(sh, asks(sh, c))
    check(c.status is None and 4900 < z._ticks_ms() - t0 < 7000 and len(mail()) == 4, "is given up")
    c = client("/api/message", {"note": "in pieces", "contact": "", "sub": S5})
    c.pace = 7
    ended(sh, asks(sh, c))
    check(c.whole and json.loads(c.data) == {"ok": True} and mail()[-1] == ("in pieces", ""), "or read in pieces")
    idle = [client("/api/message", {"note": "never", "contact": "", "sub": S5}) for _ in range(5)]
    for c in idle:
        c.pace = 0
        asks(sh, c)
    check(api(sh, "/api/me", token=T1)["nick"] == "Ada" and worker().W.web.items == [], "five such hold the places for a time only")
    done(sh)


def case_message_quiet():
    h.case("a pause after each new message")
    sh = up()
    begin(sh)
    a = join(sh, "Ada", T1)
    ok, busy = {"ok": True}, {"err": "busy"}
    check(message(sh, "a") == ok and message(sh, "b", sub=S2) == busy and len(mail()) == 1, "the next one has to wait")
    check(message(sh, "a") == busy, "also a repeat of the stored one, for now")
    check(api(sh, "/api/answer", solution(a, "lease"), T1)["new"] is True, "awards do not wait")
    run(sh, 4000)
    check(message(sh, "b", sub=S2) == busy, "4 seconds are not enough")
    run(sh, 1000)
    check(message(sh, "a") == ok and message(sh, "b", sub=S2) == ok and len(mail()) == 2, "5 are, and a repeat starts no pause")
    run(sh, 5000)
    check(admin(sh, "accept", False) == {"accept": False} and message(sh, "c", sub=S3) == {"err": "state"} and
          admin(sh, "accept", True) == {"accept": True} and message(sh, "c", sub=S3) == ok, "nor does a refused one")
    worker().W.taken = worker().time.ticks_add(worker()._ticks(), 60000)
    check(message(sh, "d", sub=S4) == ok, "ticks that have gone round keep nobody out")
    done(sh)


def case_message_flood():
    h.case("messages that are refused at once, without an end")
    sh = up()
    begin(sh)
    w, net = worker().W, N[0]
    turn, job, events = w.web.turn, w.run, net.events
    flood, turns, most = [], [0], [0]

    def refused():
        return client("/api/message", {"note": "a\tb", "contact": "", "sub": S1})

    def counted_turn():
        turns[0] += 1
        return turn()

    def counted_run():
        turns[0] = 0
        job()
        most[0] = max(most[0], turns[0])

    def another(handle, limit=8):
        # A new request at every look, and no signal with it: only the
        # worker's own timer can go on with what is left.
        if len(flood) < 40:
            signal, net.signal = net.signal, lambda: None
            flood.append(refused())
            net.connect(flood[-1])
            net.step()
            net.signal = signal
        return events(handle, limit)

    w.web.turn, w.run, net.events = counted_turn, counted_run, another
    first = asks(sh, refused())
    run(sh, 1500)
    w.web.turn, w.run, net.events = turn, job, events
    check(most[0] == 4, "4 rounds in one callback (%d)" % most[0])
    out = [json.loads(c.data) if c.whole else None for c in [first] + flood]
    check(len(flood) == 40 and not [x for x in out if x not in ({"err": "args"}, {"err": "busy"})] and w.jobs == [],
          "and the rest is soon done, every request of it (%d, %r)" % (len(flood), out[-6:]))
    check(message(sh, "real", sub=S2) == {"ok": True} and mail() == [("real", "")], "then a message is taken")
    done(sh)



# ---- the live rounds ----

LIVE_IDS = ("ranges", "relay", "zones")
SIX = [{"id": id, "points": n} for id, n in (("lease", 10), ("cache", 15), ("route", 20), ("relay", 30),
                                            ("ranges", 30), ("zones", 30))]
LIVE_FLAGS = {"relay": "CTF{sequence_numbers_restore_order}", "ranges": "CTF{one_etag_one_edition}",
              "zones": "CTF{the_lowest_priority_goes_first}"}
SEEN = []  # everything that the badge sent, to look for a secret


def live_game(sh=None, **changes):
    sh = up(challenges=SIX, **changes)
    begin(sh)
    return sh


def lv():
    return worker().W.web.live


def datagram(sh, port, data, who=5001, ms=100):
    """Sends one datagram and returns what comes back to `who` within ms."""
    del N[0].sent[:]
    N[0].datagram(port, data, source_port=who)
    run(sh, ms)
    out = [(p, d) for p, d, to in N[0].sent if to[1] == who]
    SEEN.extend([d for p, d in out])
    return [d for p, d in out]


def fetch(sh, path, method=None, **headers):
    c = ended(sh, asks(sh, client(path, method=method, **headers)))
    SEEN.append(c.data)
    SEEN.extend([(n + ": " + v).encode() for n, v in c.sent_headers])
    return c


def header(c, name):
    for n, v in c.sent_headers:
        if n == name:
            return v


def solve_ranges(sh, seed):
    path = "/ranges/" + seed
    while True:
        h_ = fetch(sh, path, method="HEAD")
        check(h_.whole and h_.status == 200 and h_.data == b"" and header(h_, "Accept-Ranges") == "bytes",
              "HEAD is answered and has no body (%r %r)" % (h_.status, h_.whole))
        size, tag, data = h_.length, header(h_, "ETag"), b""
        while len(data) < size:
            c = fetch(sh, path, Range="bytes=%d-%d" % (len(data), len(data) + 511), **{"If-Match": tag})
            if c.status == 412:
                break
            check(c.status == 206 and c.whole and header(c, "ETag") == tag, "a part (%r)" % (c.status,))
            data += c.data
        else:
            return "".join([line[-1] for line in str(data, "ascii").split("\n")[:-1]])


def gather(parts, got):
    for d in got:
        head, _, text = str(d, "ascii").strip().partition(" ")
        if "/" in head:
            parts[int(head.split("/")[0])] = text


def solve_relay(sh, seed, who):
    parts = {}
    gather(parts, datagram(sh, 4210, ("HELLO %s\n" % seed).encode(), who, 800))
    missing = [n for n in range(1, 13) if n not in parts]
    check(len(missing) == 1, "one part is missing (%r)" % (missing,))
    for n in missing:
        gather(parts, datagram(sh, 4210, ("AGAIN %s %d" % (seed, n)).encode(), who))
    return "".join([parts[n] for n in range(1, 13)])


def query(name, qtype):
    wire = b"".join([bytes((len(x),)) + x.encode() for x in name.split(".")]) + b"\0"
    return b"\x12\x34\0\0\0\1\0\0\0\0\0\0" + wire + bytes((0, qtype, 0, 1))


def dns_name(data, at):
    labels = []
    while True:
        n = data[at]
        if n == 0:
            return ".".join(labels), at + 1
        if n & 0xC0:
            return ".".join(labels + [dns_name(data, (n & 0x3F) << 8 | data[at + 1])[0]]), at + 2
        labels.append(str(data[at + 1:at + 1 + n], "ascii"))
        at += 1 + n


def dns(sh, port, name, qtype, who=5300):
    """(rcode, answer, authority, additional) with (owner, type, rdata)."""
    got = datagram(sh, port, query(name, qtype), who)
    check(len(got) == 1, "one reply to %s (%d)" % (name, len(got)))
    d = got[0]
    _, at = dns_name(d, 12)
    at += 4
    sections = []
    for count in (d[7], d[9], d[11]):
        records = []
        for _ in range(count):
            owner, at = dns_name(d, at)
            kind, length = d[at + 1], d[at + 8] << 8 | d[at + 9]
            at += 10
            rdata = d[at:at + length]
            if kind == 5:
                rdata = dns_name(d, at)[0]
            elif kind == 33:
                rdata = (d[at] << 8 | d[at + 1], d[at + 4] << 8 | d[at + 5], dns_name(d, at + 6)[0])
            elif kind == 16:
                rdata = str(rdata[1:], "ascii")
            records.append((owner, kind, rdata))
            at += length
        sections.append(records)
    return (d[3] & 15,) + tuple(sections)


def solve_zones(sh, seed, who):
    name = "_parcel._tcp.%s.example" % seed
    rcode, answer_, authority, additional = dns(sh, 5300, name, 33, who)
    check(not answer_ and authority[0][1] == 2 and ("port=5301" in [r for _, k, r in additional if k == 16]),
          "a referral to the other server")
    _, answer_, _, _ = dns(sh, 5301, name, 33, who)
    check(answer_[0][1] == 5, "an alias")
    _, answer_, _, _ = dns(sh, 5300, answer_[0][2], 33, who)
    records = sorted([r for _, k, r in answer_ if k == 33])
    target = records[0][2]
    path = dns(sh, 5300, target, 16, who)[1][0][2]
    check(path.startswith("path=/zones/"), "a path (%r)" % (path,))
    c = fetch(sh, path[5:])
    check(c.status == 200 and c.whole, "the receipt (%r)" % (c.status,))
    return str(c.data, "ascii").split()[-1]


SOLVE = {"ranges": lambda sh, seed, who: solve_ranges(sh, seed), "relay": solve_relay, "zones": solve_zones}


def seed_in(me, id):
    return [c[3] for c in me["ch"] if c[0] == id][0]


def secrets_stay_in():
    """No reply, datagram or log has a secret."""
    text = b"".join(SEEN) + " ".join(t.printed).encode()
    keys = [made[0] for made in lv().made.values()]
    check(keys, "there are secrets to look for")
    for key in keys:
        hex_ = "".join(["%02x" % b for b in key])
        check(key not in text and hex_.encode() not in text and hex_.upper().encode() not in text,
              "a secret is in nothing that the badge sends or logs")


def case_live_game():
    h.case("live: two players solve all six rounds")
    del SEEN[:]
    sh = live_game()
    a, b = join(sh, "Ada", T1), join(sh, "Bob", T2)
    check([c[0] for c in a["ch"]] == ["lease", "cache", "route", "relay", "ranges", "zones"], "all six (%r)" % (a["ch"],))
    check(not set([c[3] for c in a["ch"]]) & set([c[3] for c in b["ch"]]), "each player has own seeds")
    check(hello(sh).get("live") is True, "hello says that a live round is played")
    for id in LIVE_IDS:
        r = ask(sh, "round", 1, id)
        check(r == {"seed": seed_in(a, id), "done": False, "url": "http://192.168.4.1/#%s.%s" % (id, seed_in(a, id))},
              "the badge shows the round (%r)" % (r,))
        check(ask(sh, "text", id, "hint") == {"text": worker().live.RULES[id].HINT} and
              ask(sh, "text", id, "lesson") == {"text": worker().live.RULES[id].LESSON}, "hint and lesson")
        for op, value in (("cards", 0), ("picks", 0), ("code", "XXXXXX"), ("pick", [1])):
            check(ask(sh, op, 1, id, value) == {"err": "off"}, "%s is off for %s" % (op, id))
    for n, (me, token, who) in enumerate(((a, T1, 5001), (b, T2, 5002))):
        points = 0
        for id in PHONE_IDS:
            points += dict([(c["id"], c["points"]) for c in SIX])[id]
            r = api(sh, "/api/answer", solution(me, id), token)
            check(r["ok"] and r["points"] == points, "%s (%r)" % (id, r))
        for id in LIVE_IDS:
            seed = seed_in(me, id)
            wrong = api(sh, "/api/answer", {"id": id, "seed": seed, "answer": "nonsense"}, token)
            check(wrong == {"ok": False, "new": False, "points": points}, "a wrong %s (%r)" % (id, wrong))
            check(api(sh, "/api/answer", {"id": id, "seed": seed, "answer": [1]}, token) == {"err": "args"},
                  "an answer that is no text")
            text = SOLVE[id](sh, seed, who)
            points += 30
            r = api(sh, "/api/answer", {"id": id, "seed": seed, "answer": " %s %s\n" % (text[:4].lower(), text[4:])}, token)
            check(r == {"ok": True, "new": True, "points": points, "flag": LIVE_FLAGS[id]}, "%s is solved (%r)" % (id, r))
            SEEN.append(json.dumps(r).encode())
    check(api(sh, "/api/board")["rows"] == [[1, "Ada", 135], [1, "Bob", 135]], "both have all points")
    every = sorted([c["id"] for c in SIX])
    check({n: sorted(ids) for n, ids in saved(sh).items()} == {"Ada": every, "Bob": every}, "and they are on flash")
    check(len(lv().made) == 2 and len(lv().streams) == 2 and lv().waiting == [], "bounded state")
    secrets_stay_in()
    check(stop(sh) == ALL, "Stop")
    check(N[0].endpoints == [], "no port is left")
    done(sh)


def case_live_wrong():
    h.case("live: three wrong answers wait, as in a phone round")
    sh = live_game()
    a = join(sh, "Ada", T1)
    body = {"id": "relay", "seed": seed_in(a, "relay"), "answer": "no"}
    for _ in range(3):
        check(api(sh, "/api/answer", body, T1)["ok"] is False, "wrong")
    check(api(sh, "/api/answer", body, T1)["err"] == "wait", "then a wait")
    done(sh)


def stamped(sh, ms):
    """(virtual time, datagram) of each that leaves in the next ms."""
    out, seen = [], len(N[0].sent)
    for _ in range(ms // 5):
        sh.loop(1)
        for p, d, to in N[0].sent[seen:]:
            out.append((z._ticks_ms(), d))
        seen = len(N[0].sent)
    return out


def case_live_stream():
    h.case("live: the pace of the stream and of AGAIN")
    sh = live_game()
    a = join(sh, "Ada", T1)
    seed = seed_in(a, "relay").encode()
    del N[0].sent[:]
    N[0].datagram(4210, b"HELLO " + seed)
    sh.loop(10)
    N[0].datagram(4210, b"HELLO " + seed)  # during the stream
    got = stamped(sh, 800)
    check(len(N[0].sent) == 14 and N[0].sent[-1][1] == b"END 12\n", "one stream of 14 (%d)" % len(N[0].sent))
    times = [t_ for t_, d in got]
    check(min([y - x for x, y in zip(times, times[1:])]) >= 40, "40 ms apart (%r)" % (times,))
    check(datagram(sh, 4210, b"HELLO " + seed, ms=50) == [], "none within 1 s after it")
    run(sh, 1100)
    check(len(datagram(sh, 4210, b"HELLO " + seed, ms=800)) == 14, "then the next one")
    part = b"AGAIN " + seed + b" 1"
    count = 0
    for _ in range(14):
        count += len(datagram(sh, 4210, part, ms=20))
    check(count == 10, "10 parts a second for AGAIN (%d)" % count)
    run(sh, 1100)
    check(len(datagram(sh, 4210, part)) == 1, "and again after a second")
    # A seed of no session is nobody's.
    check(datagram(sh, 4210, b"HELLO 00000000") == [] and datagram(sh, 4210, b"AGAIN 00000000 1") == [] and
          datagram(sh, 4210, b"junk") == [], "no reply to a seed of no session")
    r = dns(sh, 5300, "_parcel._tcp.00000000.example", 33)
    check(r[0] == 3 and fetch(sh, "/ranges/00000000").status == 404 and fetch(sh, "/zones/aaaaaaaa").status == 404,
          "nor a round for it")
    check(list(lv().made) == [1], "one set of rounds (%r)" % (list(lv().made),))
    done(sh)


def case_live_callback():
    h.case("live: 4 datagrams for each callback, then the web server")
    sh = live_game()
    join(sh, "Ada", T1)
    w = worker().W
    live_, per = lv(), []
    real_run, real_take = w.run, live_.take

    def run_():
        per.append(0)
        return real_run()

    def take(*args):
        per[-1] += 1
        return real_take(*args)

    w.run, live_.take = run_, take
    for n in range(2):
        for port in (4210, 5300, 5301):
            N[0].datagram(port, query("example", 6), source_port=6000 + n)
    c = asks(sh, client("/api/board"))
    run(sh, 100)
    w.run, live_.take = real_run, real_take
    check(sum(per) == 6 and max(per) <= 4 and 4 in per, "at most 4 in one (%r)" % (per,))
    check(c.whole, "and the web server went on")
    done(sh)


def case_live_busy_radio():
    h.case("live: sendto without room")
    sh = live_game()
    a = join(sh, "Ada", T1)
    seed = seed_in(a, "relay").encode()
    name = "_parcel._tcp.%s.example" % seed_in(a, "zones")
    N[0].fail = {"sendto": ["full"] * 3}
    check(len(datagram(sh, 5300, query(name, 33))) == 1, "a reply is sent again")
    N[0].fail = {"sendto": ["full"] * 5}
    check(len(datagram(sh, 4210, b"HELLO " + seed, ms=1500)) == 14, "so is a part of the stream")
    run(sh, 2000)
    N[0].fail = {"sendto": ["full"] * 100000}
    check(datagram(sh, 5300, query(name, 33), ms=2000) == [] and lv().waiting == [], "a reply is given up")
    check(datagram(sh, 4210, b"HELLO " + seed, ms=2000) == [] and lv().streams[1].datagrams is None, "and a stream")
    for _ in range(8):
        N[0].datagram(5300, query(name, 33))
        sh.loop(3)
    check(len(lv().waiting) <= 4, "a bounded list (%d)" % len(lv().waiting))
    N[0].fail = {}
    run(sh, 100)
    done(sh)


def case_live_ports():
    h.case("live: the ports end with the hotspot")
    sh = live_game()
    a = join(sh, "Ada", T1)
    datagram(sh, 4210, b"HELLO " + seed_in(a, "relay").encode(), ms=50)
    live_ = lv()
    check(len(N[0].endpoints) == 3 and live_.made and live_.streams, "three ports and a round")
    check(admin(sh, "end", 1) == {"ok": True}, "the session ends")
    check(not live_.made and not live_.streams and datagram(sh, 4210, b"HELLO " + seed_in(a, "relay").encode()) == [],
          "and its rounds with it")
    N[0].gone()
    run(sh, 1500)
    check(live_.ends == [None] * 3 and not live_.made and N[0].endpoints == [], "a network that goes down")
    check(stop(sh) == ALL, "Stop")
    done(sh)
    sh = live_game()
    join(sh, "Ada", T1)
    live_, calls = lv(), N[0].calls
    del calls[:]
    check(stop(sh) == ALL, "Stop")
    check(calls.count("udp_close") == 3 and calls.index("udp_close") < calls.index("off") and live_.ends == [None] * 3,
          "Stop closes the ports before the radio goes (%r)" % (calls,))
    done(sh)


def case_live_listen():
    h.case("live: a port that cannot be opened")
    for errors, ok, opens in (([5, 5], True, 5), ([None, None, 5], True, 4), ([5] * 5, False, 5),
                              ([None, fake_znet.EADDRINUSE], False, 2), ([fake_znet.ENOMEM], False, 1)):
        sh = up(challenges=SIX)
        N[0].fail = {"udp_listen": list(errors)}
        q = send(["admin", ticket(), "start"], 60000)
        wait(sh, q)
        check(N[0].calls.count("udp_listen") == opens, "%r: %d tries (%r)" % (errors, opens, N[0].calls))
        if ok:
            check(q[3] == (0, {"state": "on"}) and len(N[0].endpoints) == 3, "%r: it starts (%r)" % (errors, q[3]))
        else:
            check(q[3] == (0, {"err": "radio"}) and N[0].endpoints == [] and N[0].holder is None and
                  state(sh) == ("off", "the server did not start"), "%r: no game (%r %r)" % (errors, q[3], state(sh)))
        check(stop(sh) == ALL, "Stop")
        done(sh)


def case_live_head():
    h.case("live: HEAD, and the routes without a cookie")
    sh = live_game()
    a = join(sh, "Ada", T1)
    path = "/ranges/" + seed_in(a, "ranges")
    c = asks(sh, client(path, method="HEAD"))
    c.takes = False
    run(sh, 300)
    check(c.replied and not c.closed, "a slow client keeps its request")
    check(http(sh, "/api/board")[0] == 200, "others are served meanwhile")
    c.takes = True
    ended(sh, c)
    check(c.whole and c.data == b"" and c.length > 3000 and header(c, "ETag"), "then the head is out")
    tag = header(c, "ETag")
    c = fetch(sh, path, method="HEAD", **{"If-Match": '"x"'})
    check(c.whole and c.status == 412 and header(c, "ETag") == tag, "412")
    c = fetch(sh, path, method="HEAD", **{"If-None-Match": tag})
    check(c.whole and c.status == 304, "304")
    c = fetch(sh, path, method="POST")
    check(c.status == 405 and header(c, "Allow") == "GET, HEAD", "405 with Allow")
    check(fetch(sh, path, Host="evil.example").status == 403 and fetch(sh, "/zones/x", Host="evil.example").status == 403,
          "the Host is checked")
    check(fetch(sh, "/ranges/ABCDEF12").status == 404 and fetch(sh, "/ranges/1").status == 404 and
          fetch(sh, "/zones/x", method="POST").status == 405, "no other paths")
    done(sh)


def case_live_off():
    h.case("live: an image without UDP, and another mode")
    sh = up(challenges=SIX)
    N[0].without_udp()
    begin(sh)
    a = join(sh, "Ada", T1)
    check([c[0] for c in a["ch"]] == ["lease", "cache", "route"] and "live" not in hello(sh), "not listed (%r)" % (a,))
    r = ask(sh, "list", 1)
    check([c[3] for c in r["ch"]] == [True, True, True, False, False, False], "listed as not available (%r)" % (r,))
    check(ask(sh, "text", "relay", "hint") == {"err": "off"} and ask(sh, "round", 1, "relay") == {"err": "off"}, "off")
    check(http(sh, "/ranges/00000000")[0] == 404 and http(sh, "/zones/aaaaaaaa")[0] == 404, "no routes")
    check(api(sh, "/api/answer", {"id": "relay", "seed": "00000000", "answer": "x"}, T1) == {"err": "off"}, "no answer")
    check(["Rounds", True, "3 of 6 can be played"] in admin(sh, "ready").get("rows", ()), "ready counts three")
    check(N[0].calls.count("udp_listen") == 0, "no port")
    done(sh)


PHONE_IDS = ("lease", "cache", "route")


if __name__ == "__main__":
    t.play(globals(), "test_web")
