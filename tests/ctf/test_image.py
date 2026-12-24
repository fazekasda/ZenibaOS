# SPDX-License-Identifier: Apache-2.0
#
# The parts of the CTF image together (CTF19): the shell with the image's
# extension list, the real store and mailbox on the fake flash, and the real
# worker, Controls and Citizen. The radio is fake_znet.py. One game by button
# presses and HTTP requests. The parts have their own tests. image.nix starts it:
#
#   micropython -X heapsize=96M test_image.py <src> <fakes> <volumes test dir>
#
# Prints "test_image: ok".
import json
import sys

SRC = sys.argv[1]


def _read(path):
    with open(SRC + "/" + path, "rb") as f:
        return f.read()


def _clocked(path):
    """A module of the CTF app on the virtual clock, from its first line on."""
    raw = _read(path)
    assert raw.count(b"\n_ticks = time.ticks_ms\n") == 1
    return raw.replace(b"\n_ticks = time.ticks_ms\n", b"\n_ticks = z._ticks_ms\n")


FILES = dict([(n, _read(n)) for n in
              ["apps/citizen/" + n for n in ("app.json", "cart.py", "circuit.py", "cqr.py", "ctf.py", "escape.py",
                                             "jersey10.bin", "main.py", "runner.py", "settings.py")] +
              ["apps/ctf/" + n for n in ("app.json", "cqr.py", "game.py", "ranges.py", "relay.py", "rounds.py",
                                       "settings.py", "zones.py")] +
              ["apps/ctf/www/" + n for n in ("badge.html", "badge.js", "page.js", "rounds.js", "style.css")]])
for name in ("live.py", "main.py", "web.py", "worker.py"):
    FILES["apps/ctf/" + name] = _clocked("apps/ctf/" + name)
FILES["apps/citizen/settings.json"] = b"""{"name": "PIXEL", "topics": ["ONE"], "motion": false,
"contacts": [{"service": "Email", "enabled": true, "payload": "mailto:pixel@example.org"}]}"""
sys.path.insert(0, SRC + "/apps/ctf")
import rounds  # noqa: E402
import settings as schema  # noqa: E402

sys.path.pop(0)
del sys.modules["settings"]
FILES["apps/ctf/settings.json"] = schema.dump(schema.Settings({
    "version": 1, "season": "hamburg-1", "mode": "hotspot", "site": "https://game.example/", "ssid": "ParcelDesk-7",
    "channel": 9, "maxPlayers": 2, "inbox": {"acceptMessages": False, "capacity": 50},
    "challenges": [{"id": "lease", "points": 10}, {"id": "cache", "points": 15}, {"id": "route", "points": 20},
                   {"id": "relay", "points": 30}]}))

import fake_znet  # noqa: E402
import shellkit as k  # noqa: E402
from shellkit import A, B, DOWN, FG, HOME, UP, WK, board, check, h, open_setting, press, run, select, volume, z  # noqa: E402

k.EXTRA = k.EXTRA + ("zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_power", "zeniba_wifi_page",
                     "zeniba_keyboard", "zeniba_display", "zeniba_device", "zeniba_power_page", "zeniba_time_page",
                     "zeniba_profile", "zeniba_system", "zeniba_ctfstore", "zeniba_mailbox")
# What the shell of tufty2350-ctf attaches, in order. The pages come before
# zeniba_prefs, which attaches them. The image has no zeniba_netapi.
ATTACHED = ["zeniba_procman", "zeniba_display", "zeniba_wifi_page", "zeniba_power_page", "zeniba_time_page",
            "zeniba_profile", "zeniba_system", "zeniba_prefs", "zeniba_files", "zeniba_power", "zeniba_ctfstore",
            "zeniba_mailbox"]
NET = fake_znet.install(z, WK)
HOST, ORIGIN = "192.168.4.1", "http://192.168.4.1"
TOKEN = "1" * 32
DARK = 0x0080


class Clock:
    def ticks_ms(self):
        return z._ticks_ms()

    def ticks_add(self, t, ms):
        return t + ms

    def ticks_diff(self, a, b):
        return a - b


_launch = z._launch


def launch(slot, gen, app):
    r = _launch(slot, gen, app)
    mods = z.modules(slot)
    if slot == FG and hasattr(mods.get("main"), "APP"):
        mods["main"].time = Clock()  # Citizen
    return r


z._launch = launch


def shown():
    return " ".join([o[3] for o in board._state["shown"] if o[0] == "text"])


def has(*parts):
    t = shown()
    return all([p in t for p in parts])


def tap(sh, *masks):
    for m in masks:
        press(sh, m)
        run(sh, 40)


def move_to(sh, label):
    """Selects a row of Controls by its label."""
    for _ in range(20):
        if (">" + label) in [o[3] for o in board._state["shown"] if o[0] == "text"]:
            return
        tap(sh, DOWN)
    check(False, "no row %r (%s)" % (label, shown()))


def boot():
    """A power on. The flash keeps what it has."""
    NET[0] = net = fake_znet.shell_net(z)
    sh = k.shell()
    run(sh, 1000)
    return sh, net


def leave(sh):
    if sh.mode != "launcher":
        press(sh, HOME)
        run(sh, 50)


def worker_runs():
    try:
        return bool(z.occupant(WK))
    except RuntimeError:  # nothing was started since the power came on
        return False


def controls(sh):
    """As on the badge: B starts the worker, A opens Controls."""
    leave(sh)
    check(select(sh, "CTF Controls"), "Controls is listed")
    if not worker_runs():  # B on a running worker would stop it
        press(sh, B)
        run(sh, 300)
    press(sh, A)
    run(sh, 1500)


def start(sh, net):
    controls(sh)
    move_to(sh, "Start game")
    tap(sh, A)
    check(has("START THE HOTSPOT?", "ParcelDesk-7", "Channel 9") and net.calls == [], "the question (%s)" % shown())
    tap(sh, UP)
    run(sh, 1000)
    check(has("JOIN") and net.mode == net.MODE_HOTSPOT, "UP starts the hotspot (%s)" % shown())


def leaderboard(sh):
    """Citizen > Games > Capture the flag > Leaderboard."""
    leave(sh)
    check(select(sh, "Model Citizens"), "Citizen is listed")
    press(sh, A)
    run(sh, 300)
    tap(sh, B, DOWN, DOWN, DOWN, B)
    run(sh, 500)
    for _ in range(8):
        row = [o[3] for o in board._state["shown"] if o[0] == "text" and o[-1] == DARK]
        if row and row[0].startswith("LEADERBOARD"):
            break
        tap(sh, DOWN)
    tap(sh, B)
    run(sh, 500)


def http(sh, net, path, body=None):
    fields = {"Host": HOST, "Cookie": "ctf=" + TOKEN}
    if body is not None:
        fields["Origin"] = ORIGIN
        body = json.dumps(body).encode()
    c = fake_znet.Client("GET" if body is None else "POST", path, fields, body or b"")
    check(net.connect(c), "somebody listens")
    for _ in range(8000):
        if c.closed:
            break
        sh.loop(1)
    check(c.whole, "%s gets its reply" % path)
    return c.status, json.loads(c.data) if c.kind == "application/json" else c.data


def nothing_up(sh, net):
    run(sh, 5000)
    check(net.calls == [] and not worker_runs(), "nothing is up after a restart (%r)" % (net.calls,))


h.case("one game over the parts of the image")
h.make_private()
volume(FILES)
sh, net = boot()
check(sh.extensions == ATTACHED, "the extensions of the image (%r)" % (sh.extensions,))
start(sh, net)
worker = z.modules(WK)
check("znet" in worker and "zeniba_ctfstore" in worker and "zeniba_mailbox" not in worker,
      "the worker has the radio and the store")
app = z.modules(FG)
check("zeniba_ctfcontrols" in app and "zeniba_mailbox" not in app and "zeniba_ctfstore" not in app,
      "Controls has its ticket and no store")

status, page = http(sh, net, "/")
check(status == 200 and b"<" in page, "the page comes off the drive")
status, r = http(sh, net, "/api/join", {"nick": "Ada"})
check(status == 200 and "err" not in r, "Ada joins (%r)" % (r,))
status, me = http(sh, net, "/api/me")
seed = [c[3] for c in me["ch"] if c[0] == "lease"][0]
answer = rounds.solve("lease", rounds.make("lease", int(seed, 16)))
status, r = http(sh, net, "/api/answer", {"id": "lease", "seed": seed, "answer": answer})
check(r.get("new") is True and r.get("points") == 10, "one round is solved (%r)" % (r,))
status, r = http(sh, net, "/api/message", {"note": "hello"})
check((status, r) == (200, {"err": "args"}), "an incomplete message is refused")
status, r = http(sh, net, "/api/message", {"note": "hello", "contact": "", "sub": "00000000000000a1"})
check((status, r) == (200, {"err": "state"}), "messages are paused (%r, %r)" % (status, r))

leave(sh)
check(open_setting(sh, "Citizen inbox") and has("Set PIN", "Messages 0, unread 0"),
      "the Settings page of the mailbox (%s)" % shown())
tap(sh, HOME)

leaderboard(sh)
check(has("Ada", "10"), "Citizen's leaderboard has the points (%s)" % shown())
app = z.modules(FG)
check("zeniba_mailbox" in app and "zeniba_ctfstore" not in app and "zeniba_ctfcontrols" not in app and "znet" not in app,
      "Citizen has the mailbox and nothing of the game's")

# The power goes while the hotspot is up.
h.down()
sh, net = boot()
nothing_up(sh, net)
start(sh, net)
leaderboard(sh)
check(has("Ada", "10"), "the points are there after a restart (%s)" % shown())

controls(sh)
tap(sh, B, A)
run(sh, 1000)
check(net.mode == net.MODE_OFF and not worker_runs() and has("Hotspot", "off"), "B and A stop it (%s)" % shown())
h.down()
sh, net = boot()
nothing_up(sh, net)
h.down()
h.finish("test_image")
