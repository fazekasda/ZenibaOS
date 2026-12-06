# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS P08 guest packages. The badge experiment (zeniba_p08.py) writes
# each package into its own fresh fixture directory and launches it through
# the P05 per-instance loader. The host scenario test runs the same sources.
# NetFacade, at the end, is the system-side object both hand to a worker.
#
# Guests keep every value system code reads in lists allocated at import and
# only replace items, as in P05, so core 0 never reads a list or dict that
# core 1 is resizing.
#
# Event kinds that system code posts (below the adapter's 0x8000 range).
START = 1  # worker: start the download
INPUT = 2  # foreground: a button press, arg = seq << 8 | mask
TICK = 3  # foreground: system tick, arg = counter
WORK = 4  # long-callback foreground: one long allocating callback

# AppRefs. The registry holds eight.
CLOCK = 1
BUTTONS = 2
WORKER = 3
RAISER = 4
OWNER = 5
OWNED = 6
BADBOOT = 7
LONG = 8

# Index names of the worker's OUT list.
W_GEN = 0
W_TOKEN = 1
W_OPEN_US = 2
W_FIRST_US = 3
W_FINAL_US = 4
W_BYTES = 5
W_SHA = 6
W_CODE = 7
W_DETAIL = 8
W_HEADER_OK = 9
W_CALLBACKS = 10
W_OP = 11
W_REQUEST = 12
W_ERROR = 13
W_FIRST_BYTES = 14
W_LEN = 15

# The worker. System code puts the network facade into this instance's
# module cache as `zeniba_net` before it posts START, then START opens one
# transfer with a completion callback. The callback runs on the worker's
# dispatcher: it reads what is waiting, hashes it incrementally and records
# the times of the first and the final bytes. It never retries.
WORKER_MAIN = """
import binascii
import hashlib
import os
import time
import _zeniba as z

OUT = [None] * %(W_LEN)d
OUT[%(W_BYTES)d] = 0
OUT[%(W_CALLBACKS)d] = 0
T = [None]
H = [None]
BUF = bytearray(512)


def start(ctx):
    OUT[%(W_GEN)d] = ctx[1]
    OUT[%(W_TOKEN)d] = binascii.hexlify(os.urandom(4)).decode()


def done(ctx, handle):
    t = T[0]
    if t is None:
        return
    OUT[%(W_CALLBACKS)d] += 1
    while True:
        n = t.readinto(BUF)
        if not n:
            break
        if OUT[%(W_FIRST_US)d] is None:
            OUT[%(W_FIRST_BYTES)d] = n
            OUT[%(W_FIRST_US)d] = time.ticks_us()
        H[0].update(memoryview(BUF)[:n])
        OUT[%(W_BYTES)d] += n
    if t.ended:
        code, detail = t.result()
        OUT[%(W_FINAL_US)d] = time.ticks_us()
        OUT[%(W_DETAIL)d] = detail
        OUT[%(W_SHA)d] = binascii.hexlify(H[0].digest()).decode()
        OUT[%(W_HEADER_OK)d] = t.header("x-zeniba-body-sha256") == OUT[%(W_SHA)d]
        OUT[%(W_CODE)d] = code
        t.close()
        T[0] = None


def on_event(ctx, kind, arg):
    if kind == %(START)d and T[0] is None and OUT[%(W_OPEN_US)d] is None:
        import zeniba_net
        H[0] = hashlib.sha256()
        OUT[%(W_REQUEST)d] = zeniba_net.request
        # Stamped before open(): the service may start the request on core 0
        # at once, and the correlator relies on open preceding the server's
        # request.
        t_open = time.ticks_us()
        try:
            T[0] = zeniba_net.open(zeniba_net.url, done)
        except Exception as e:
            OUT[%(W_ERROR)d] = repr(e)
            return
        OUT[%(W_OP)d] = T[0].op
        OUT[%(W_OPEN_US)d] = t_open
""" % dict(globals())

# Shared drawing helpers of the two well-behaved foregrounds.
SCREEN = """
import _zeniba_board as b

BLACK = 0
WHITE = 0xFFFF
GREEN = b.rgb(0, 200, 0)
AMBER = b.rgb(255, 176, 0)


def show(title, line1, line2, color):
    b.fill(0, 0, b.WIDTH, b.HEIGHT, BLACK)
    b.text(4, 4, title, 1, WHITE)
    b.text(4, 40, line1, 3, color)
    b.text(4, 96, line2, 1, WHITE)
    b.present()
"""

# Clock: the RTC time, redrawn every second from its own periodic timer.
CLOCK_MAIN = """
import time
import _zeniba as z
import _zeniba_board as b
import screen

OUT = [0, 0, None, None]  # frames, inputs, last status, last input (seq, us)


def tick(ctx, handle):
    st, t = b.rtc()
    OUT[2] = st
    screen.show("CLOCK %%d" %% ctx[1], "%%02d:%%02d:%%02d" %% (t[3], t[4], t[5]),
                "RTC OK" if st == 0 else "RTC UNSET - SET OVER USB", screen.WHITE if st == 0 else screen.AMBER)
    OUT[0] += 1


def start(ctx):
    tick(ctx, 0)
    z.after(1000, tick, 1000)


def on_event(ctx, kind, arg):
    if kind == %(INPUT)d:
        OUT[1] += 1
        OUT[3] = (arg >> 8, time.ticks_us())
""" % dict(globals())

# Buttons: the replacement foreground. It records when it handled each
# press and allocates garbage on every tick, so collections run while the
# worker downloads.
BUTTONS_MAIN = """
import time
import _zeniba_board as b
import screen

OUT = [0, None, 0, 0]  # inputs, last (seq, mask, us), ticks, garbage bytes
JUNK = [None]


def start(ctx):
    screen.show("BUTTONS %%d" %% ctx[1], "PRESS A", "replacement foreground", screen.GREEN)


def on_event(ctx, kind, arg):
    if kind == %(INPUT)d:
        now = time.ticks_us()
        OUT[1] = (arg >> 8, arg & 0xFF, now)
        OUT[0] += 1
        screen.show("BUTTONS %%d" %% ctx[1], "GOT %%02X" %% (arg & 0xFF), "input %%d handled" %% (arg >> 8), screen.GREEN)
    elif kind == %(TICK)d:
        JUNK[0] = [bytearray(64) for _ in range(16)]
        OUT[2] += 1
        OUT[3] += 64 * 16
""" % dict(globals())

# Raises an ordinary exception from its first tick.
RAISER_MAIN = """
OUT = [0]


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    OUT[0] += 1
    raise ValueError("P08 raiser")
"""

# Spawns a worker it owns from start(). Replacing it must stop that worker.
OWNER_MAIN = """
import _zeniba as z

OUT = [None, None]  # child generation, error


def start(ctx):
    try:
        OUT[0] = z.spawn_worker(%(OWNED)d)
    except Exception as e:
        OUT[1] = repr(e)


def on_event(ctx, kind, arg):
    pass
""" % dict(globals())

# A worker whose start() raises.
BADBOOT_MAIN = """
def start(ctx):
    raise ValueError("P08 worker fails at boot")


def on_event(ctx, kind, arg):
    pass
"""

# One long callback per WORK event: allocates and discards about 1 MiB in
# small blocks for `arg` milliseconds, then returns. Home pressed meanwhile
# takes effect when it returns, ahead of every queued event.
LONG_MAIN = """
import time

OUT = [0, None, None, 0]  # callbacks, latest start us, latest end us, garbage


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    OUT[0] += 1
    t0 = time.ticks_us()
    OUT[1] = t0
    OUT[2] = None
    junk = None
    while time.ticks_diff(time.ticks_us(), t0) < arg * 1000:
        junk = [bytearray(256) for _ in range(16)]
        OUT[3] += 4096
    OUT[2] = time.ticks_us()
"""

PACKAGES = {
    "clock": {"main.py": CLOCK_MAIN, "screen.py": SCREEN},
    "buttons": {"main.py": BUTTONS_MAIN, "screen.py": SCREEN},
    "worker": {"main.py": WORKER_MAIN},
    "raiser": {"main.py": RAISER_MAIN},
    "owner": {"main.py": OWNER_MAIN},
    "badboot": {"main.py": BADBOOT_MAIN},
    "long": {"main.py": LONG_MAIN},
}

class NetFacade:
    """What a worker sees of the network service: open() with a completion
    callback, and the URL and request ID system code chose for it. System
    code puts it into the worker's module cache as `zeniba_net` before the
    worker's first event. The worker never sees join(), leave() or another
    instance's transfers."""

    def __init__(self, svc, url, request, idle_ms, deadline_ms):
        self._svc = svc
        self.url = url
        self.request = request
        self._idle = idle_ms
        self._deadline = deadline_ms

    def open(self, url, callback):
        return self._svc.open(url, callback=callback, buffer=1024, idle_ms=self._idle,
                              deadline_ms=self._deadline)


# AppRef -> (package, entry).
REGISTRY = (
    (CLOCK, "clock"),
    (BUTTONS, "buttons"),
    (WORKER, "worker"),
    (RAISER, "raiser"),
    (OWNER, "owner"),
    (OWNED, "worker"),
    (BADBOOT, "badboot"),
    (LONG, "long"),
)
