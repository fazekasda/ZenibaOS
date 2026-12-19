# SPDX-License-Identifier: Apache-2.0
#
# Shared helpers for the shell fixtures on the pinned unix port: the U01
# fixture (shell.py), the U01 seam fixture (seams.py) and the fixtures of
# later tasks, which import it as their first module:
#
#   micropython -X heapsize=96M <fixture>.py <src> <fakes> <volumes test dir>
#
# run.py puts this directory on MICROPYPATH, so a fixture elsewhere can
# `import shellkit`. <src> holds what the U01 image freezes: _boot_fat.py,
# main.py and the S02-S06 modules with zeniba_shell. <fakes> holds the S05
# rp2.Flash (with the S02 fake beside it as rp2_s02.py), the generated
# _zeniba_flash and the U01 stand-ins: _zeniba (dispatcher around the real
# Rust supervisor _zsv and loader _zltest), _zeniba_board, _zeniba_net,
# zeniba_ipc, _thread and zeniba_net_device. Every boot runs the image's
# _boot_fat.py; the shell then boots exactly as main.py makes it, with the
# virtual clock of the _zeniba stand-in and the recovery gesture injected.
# Packages are real folders on the public FAT, discovered by
# zeniba_packages and launched by zeniba_loader.c.
#
# What this module offers: the app sources (CLOCK, TICKER, ...) and BASE
# volume; volume() to write one, shell() to boot and run main.py's shell up
# to its loop, disk_boot(); input with press()/select()/run(); ev()/at() on
# Shell.events; frames, clock_seconds() and worker_out(); stuck() to make a
# slot's stop never complete; to_recovery() and live_format(). check(),
# case() and finish() come from s03_harness. A fixture ends with
# h.finish("<name>"), which prints "<name>: ok".
import sys

sys.path.insert(0, sys.argv[3])

# The native-service workflow fixture runs the same shell with the production
# network service. Its port replaces the V1 Python modules, so the V1
# stand-ins are not imported at all there; existing fixtures keep them. The
# optional sixth argument marks that fixture; the older ones pass three.
NATIVE = len(sys.argv) > 6 and sys.argv[6] == "native"

import s03_harness as h  # noqa: E402
from s03_harness import check  # noqa: E402
import _zeniba as z  # noqa: E402
import _zeniba_board as board  # noqa: E402
import _zeniba_disk as zdc  # noqa: E402
import rp2  # noqa: E402
import zeniba_ipc  # noqa: E402,F401 - before any boot mounts the volumes; _zeniba hands it to guests

if NATIVE:
    _zeniba_net = None
    dev = None
else:
    import _zeniba_net  # noqa: E402
    import zeniba_net_device as dev  # noqa: E402

h.MODULES = h.MODULES + ("zeniba_disk",)
EXTRA = ("zeniba_packages", "zeniba_wifi", "zeniba_net", "zeniba_ui", "zeniba_shell")
if NATIVE:
    EXTRA = ("zeniba_packages", "zeniba_wifi", "zeniba_ui", "zeniba_shell", "_thread")
FG, WK = 0, 1
A, B, C, UP, DOWN, HOME = board.A, board.B, board.C, board.UP, board.DOWN, board.HOME
RUNNING, HELD = 2, 3
EV_BUTTONS = 0x4201

CLOCK = b"""import _zeniba as z
import _zeniba_board as b
OUT = [0, None, []]


def draw():
    st, t = b.rtc()
    s = "%02d:%02d:%02d" % (t[3], t[4], t[5])
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    b.text(16, 50, s, 3, 0xFFFF)
    b.present()
    OUT[0] += 1
    OUT[1] = s


def tick(ctx, h):
    draw()


def start(ctx):
    draw()
    z.after(1000, tick, 1000)


def on_event(ctx, kind, arg):
    if kind == 0x4201:
        OUT[2].append(arg)
"""

RAISER = b"""import _zeniba_board as b


def start(ctx):
    raise ValueError("raiser never starts")


def on_event(ctx, kind, arg):
    pass
"""

CRASHER = b"""import _zeniba as z
import _zeniba_board as b


def tick(ctx, h):
    raise ValueError("crasher fails after start")


def start(ctx):
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    b.text(4, 50, "CRASHER", 2, 0xFFFF)
    b.present()
    z.after(500, tick)


def on_event(ctx, kind, arg):
    pass
"""

EXITER = b"""import _zeniba as z


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    return z.EXIT
"""

TICKER = b"""import _zeniba as z
OUT = [0, None]


def tick(ctx, h):
    OUT[0] += 1


def start(ctx):
    OUT[1] = ctx[1]
    z.after(100, tick, 100)


def on_event(ctx, kind, arg):
    pass
"""

BADWORKER = b"""import _zeniba as z


def start(ctx):
    z.after(100, start)
    raise RuntimeError("bad worker")


def on_event(ctx, kind, arg):
    pass
"""


def app(n):
    return ("""import _zeniba_board as b
NAME = "APP %02d"


def start(ctx):
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    b.text(4, 50, NAME, 2, 0xFFFF)
    b.present()


def on_event(ctx, kind, arg):
    pass
""" % n).encode()


BASE = {
    "apps/clock/main.py": CLOCK,
    "apps/ticker/app.json": b'{"worker": "worker.py", "name": "Ticker"}',
    "apps/ticker/worker.py": TICKER,
    "apps/badworker/app.json": b'{"worker": "w.py"}',
    "apps/badworker/w.py": BADWORKER,
    "apps/raiser/main.py": RAISER,
    "apps/crasher/main.py": CRASHER,
    "apps/exiter/main.py": EXITER,
    "apps/eink/app.json": b'{"display": {"width": 296, "height": 128, "format": "mono1"}}',
    "apps/eink/main.py": app(99),
    "apps/badjson/app.json": b"{not json",
    "apps/badjson/main.py": app(98),
    "apps/combo/app.json": b'{"name": "Combo", "foreground": "ui.py", "worker": "bg.py"}',
    "apps/combo/ui.py": app(97),
    "apps/combo/bg.py": TICKER,
}
MANY = 12
WIFI = b'{"v": 1, "selected": "lab-net", "networks": [{"ssid": "lab-net", "key": "synthetic-key-1"}]}'


class Log:
    def __init__(self):
        self.lines = []

    def __call__(self, s):
        self.lines.append(s)

    def has(self, part):
        return any(part in s for s in self.lines)


class Stop(Exception):
    pass


def dirs_of(files):
    out = []
    for name in files:
        parts = name.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            d = "/".join(parts[:i])
            if d not in out:
                out.append(d)
    return out


def volume(files, selection=None, wifi=None, many=0):
    files = dict(files)
    for i in range(many):
        files["apps/app%02d/main.py" % i] = app(i)
    if wifi is not None:
        files["wifi.json"] = wifi
    h.make_vendor_fat(files, dirs_of(files))
    if selection is not None:
        b = boot()
        b.st.save(*selection)
        h.down()


def _fresh(_b):
    # After the S03 modules are re-imported and before anything is
    # unmounted: the U01 image's other frozen modules, fresh.
    for m in EXTRA:
        __import__(m)


def boot(disk=False):
    """A reset: fresh module state, the S05 boot kind, then _boot_fat.py."""
    for m in EXTRA:
        sys.modules.pop(m, None)
    zdc._sim(disk, True, True)
    return h.boot(_fresh)


def shell(held=0, disk=False, **board_state):
    """Boots and runs main.py's zeniba_shell.main() up to its loop.

    Keyword arguments go to board._reset(): a case can boot with a chosen
    chip status (rtc_status=...) or always-on timer start (aon=(y, mo, d,
    h, mi, s))."""
    boot(disk)
    z._clear()
    board._reset(**board_state)
    if NATIVE:
        import _nsvctest
        _nsvctest.set_ticks(0)
    else:
        dev.log[:] = []
        _zeniba_net._inits[0] = 0
    import zeniba_shell

    zeniba_shell._ticks = z._ticks_ms
    zeniba_shell._boot_buttons = lambda: held
    log = Log()
    sh = zeniba_shell.Shell(log=log, console=log)
    sh.boot()
    sh.logged = log
    return sh


def ev(sh, name, n=1):
    """The n-th event called name: (time, fields), or None."""
    seen = 0
    for e in sh.events:
        if e[0] == name:
            seen += 1
            if seen == n:
                return e[1], e[2]
    return None


def at(sh, name):
    e = ev(sh, name)
    return None if e is None else e[0]


def run(sh, ms):
    sh.loop(ms // 5)


def press(sh, mask, steps=2):
    board._press(mask)
    sh.loop(steps)


def select(sh, label):
    labels = [i.label for i in sh.items]
    if label not in labels:
        return False
    for _ in range((labels.index(label) - sh.sel) % len(labels)):
        press(sh, DOWN, 1)
    return sh.items[sh.sel].label == label


def open_setting(sh, label):
    """From the launcher: Settings (SET01), then A on its row called label."""
    if not select(sh, "Settings"):
        return False
    press(sh, A)
    menu = sh.screens["settings"][0]
    labels = [i.label for i in menu.items(sh)]
    if label not in labels:
        return False
    for _ in range((labels.index(label) - menu.sel) % len(labels)):
        press(sh, DOWN)
    press(sh, A)
    return True


def shell_frames(since=0):
    return [f[2] for f in board._frames("shell", since)]


def last_shell_text():
    fs = shell_frames()
    return " ".join(fs[-1]) if fs else ""


def clock_seconds(since=0, until=None):
    """Distinct times the clock drew from slot 0, as HH:MM:SS. The fixture's
    own clock draws that string; apps/clock draws HH:MM and then :SS."""
    out = []
    for t, who, texts in board._state["frames"]:
        if t < since or (until is not None and t > until) or not isinstance(who, tuple) or who[0] != FG:
            continue
        big = [s for s in texts if len(s) == 5 and s[2] == ":"]
        small = [s for s in texts if len(s) == 3 and s[0] == ":"]
        for s in texts + [p + q for p, q in zip(big, small)]:
            if len(s) == 8 and s[2] == ":" and s not in out:
                out.append(s)
    return out


def worker_out():
    m = z.modules(WK)
    return None if m is None or "worker" not in m else m["worker"].OUT



def disk_boot():
    import zeniba_disk  # noqa: F401  (fresh after boot)

    sh = [None]

    def stop(ms):
        raise Stop()

    try:
        boot(True)
        z._clear()
        board._reset()
        import zeniba_disk
        import zeniba_shell

        zeniba_disk._sleep = stop
        zeniba_shell._ticks = z._ticks_ms
        zeniba_shell._boot_buttons = lambda: 0
        s = zeniba_shell.Shell(log=Log())
        sh[0] = s
        s.boot()
    except Stop:
        pass
    return sh[0]


def stuck(slot):
    """Makes the supervisor stop of one slot never complete, as with a
    callback that never returns. Returns the undo."""
    real = z.stop

    def stop(s, gen):
        return 0 if s == slot else real(s, gen)

    z.stop = stop

    def undo():
        z.stop = real

    return undo


def to_recovery(sh, item):
    """Home, then the launcher's "Storage and recovery", then item."""
    if sh.mode == "app":
        press(sh, HOME)
    check(select(sh, "Storage and recovery"), "Storage and recovery listed")
    press(sh, A)
    labels = [i[0] for i in sh.recovery_items]
    check(sh.mode == "recovery" and item in labels, "recovery offers %r (%r)" % (item, labels))
    for _ in range((labels.index(item) - sh.sel) % len(labels)):
        press(sh, DOWN)


def live_format(sh):
    """Formats the public volume from the launcher's recovery. Returns what
    the shell had stopped when zeniba_volumes.format_public() was first
    called (None if it never was) and the write count before the confirm."""
    import zeniba_volumes as zv

    to_recovery(sh, "Format the app volume")
    press(sh, A)
    check(sh.mode == "confirm", "format asks first")
    w0 = h.writes()
    seen = [None]
    real = zv.format_public

    def spy(confirm, log=print):
        if seen[0] is None:
            seen[0] = {"fg": z.occupant(FG), "wk": z.occupant(WK), "writes": h.writes() - w0,
                       "leave": bool(dev is not None and any(e[0] == "leave" for e in dev.log)),
                       "svc": sh.svc is not None}
        return real(confirm, log)

    zv.format_public = spy
    try:
        for _ in range(3):
            press(sh, B)
    finally:
        zv.format_public = real
    return seen[0], w0
