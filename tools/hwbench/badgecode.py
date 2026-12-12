# SPDX-License-Identifier: Apache-2.0
"""MicroPython snippets the bench runs at the badge's raw REPL, with the
parsers for what they print.

Each snippet prints lines that start with its own tag (``IRQTEST``,
``CLOCKS``, ``IPCBENCH``, ``HELD``, ``HOMETIME``, ``DOWNTIME``), and the parser next to it
turns those lines into numbers. The parsers raise ValueError when the lines
do not show a complete run, so a cut-off run never passes.

Snippets that need the candidate's shell build their own ``Shell`` after a
raw-mode soft reset (``Badge.raw_soft_reset()``): the frozen ``main.py`` does
not run there, and the bench drives ``boot()`` and ``step()`` itself.

Python 3 standard library only.
"""

import ast
import re

# HF1: a tap that starts and ends while nobody polls the input service.
# The loop reads the pin level only (SIO input register), so the press can
# come back from board.poll() only if the GPIO interrupt latched it.
IRQTEST = """
import _zeniba_board as board, time, machine
while board.poll() is not None:
    pass
s0 = board.stats()
print()
print('IRQTEST start presses=%d resyncs=%d lost=%d' % (s0['presses'], s0['resyncs'], s0['lost_taps']))
board.fill(0, 0, board.WIDTH, board.HEIGHT, 0)
board.text(4, 30, 'TAP A ONCE', 2, 0xFFFF)
board.text(4, 70, 'SHORT TAP, ANY TIME', 1, 0xFFFF)
board.present()
while board.present():
    time.sleep_ms(5)
A = 1 << 7
down = up = None
t = time.ticks_us()
while time.ticks_diff(time.ticks_us(), t) < %(wait_us)d:
    v = machine.mem32[0xd0000004] & A
    now = time.ticks_diff(time.ticks_us(), t)
    if down is None and not v:
        down = now
    elif down is not None and up is None and v:
        up = now
    if up is not None and now - up > 500000:
        break
print('IRQTEST level tap_us=%%d' %% (-1 if up is None else up - down))
evs = []
t2 = time.ticks_ms()
while time.ticks_diff(time.ticks_ms(), t2) < 300:
    e = board.poll()
    if e is not None:
        evs.append(tuple(int(x) for x in e))
s1 = board.stats()
print('IRQTEST events=%%r' %% (evs,))
board.fill(0, 0, board.WIDTH, board.HEIGHT, 0)
board.text(4, 50, 'DONE', 2, 0xFFFF)
board.present()
print('IRQTEST end presses=%%d resyncs=%%d lost=%%d' %% (s1['presses'], s1['resyncs'], s1['lost_taps']))
"""

# The vendor bit of button A in the input service's masks.
BUTTON_A = 0x10


def irqtest_code(wait_s=120):
    """The HF1 tap test. It ends by itself 0.5 s after the tap."""
    head, rest = IRQTEST.split("A = 1 << 7", 1)
    return head + "A = 1 << 7" + rest % {"wait_us": int(wait_s * 1000000)}


def _fields(text):
    return {k: int(v) for k, v in re.findall(r"(\w+)=(-?\d+)\b", text)}


def _tagged(lines, tag):
    """The texts after `tag` of the lines that carry it. Raw REPL output
    may put "OK" in front of the first line."""
    out = []
    for line in lines:
        i = line.find(tag + " ")
        if i >= 0:
            out.append(line[i + len(tag) + 1:].strip())
    return out


def parse_irqtest(lines):
    """{"tap_ms", "events", "presses", "lost", "ok"} of one HF1 run."""
    got = _tagged(lines, "IRQTEST")
    start = [x for x in got if x.startswith("start ")]
    level = [x for x in got if x.startswith("level ")]
    events = [x for x in got if x.startswith("events=")]
    end = [x for x in got if x.startswith("end ")]
    if not (start and level and events and end):
        raise ValueError("the tap test did not finish: %r" % (got,))
    s, e = _fields(start[-1]), _fields(end[-1])
    tap_us = _fields(level[-1])["tap_us"]
    evs = ast.literal_eval(events[-1][len("events="):])
    presses = e["presses"] - s["presses"]
    lost = e["lost"] - s["lost"]
    seen = sum(1 for ev in evs if ev[0] & BUTTON_A)
    return {"tap_ms": round(tap_us / 1000, 1) if tap_us >= 0 else None, "events": [list(ev) for ev in evs],
            "presses": presses, "lost": lost, "ok": tap_us >= 0 and presses == 1 and seen == 1 and lost == 0}


# HF5 and HF6: the same after a soft reset, without a person. The bench pulls A's pin
# low from software, as the button does against the pull-up, ten times with no
# poll in between. Also reports which edges the interrupt controller has
# enabled for A (PROC0_INTE, 0xc is both) and whether the backlight's PWM
# slice runs (CH5_CSR bit 0).
PADTAP = """
import machine, time
import _zeniba_board as bd
bd.init()
m = machine.mem32
for _ in range(50):
    bd.poll()
    time.sleep_ms(2)
s0 = bd.stats()
seen = 0
for tap in range(10):
    m[0xd0000020] = 1 << 7
    m[0xd0000038] = 1 << 7
    time.sleep_us(40000)
    m[0xd0000040] = 1 << 7
    time.sleep_us(40000)
    for _ in range(20):
        e = bd.poll()
        if e is not None and e[0] & 0x10:
            seen += 1
        time.sleep_ms(1)
s1 = bd.stats()
print('PADTAP inits=%d inte=%d backlight=%d taps=10 seen=%d presses=%d lost=%d' % (
    s1['inits'], (m[0x40028248] >> 28) & 0xf, m[0x400a8064] & 1, seen, s1['presses'] - s0['presses'], s1['lost_taps'] - s0['lost_taps']))
"""


def parse_padtap(lines):
    got = _tagged(lines, "PADTAP")
    if not got:
        raise ValueError("no PADTAP line")
    r = _fields(got[-1])
    return dict(r, ok=r["inte"] == 0xc and r["backlight"] == 1 and r["seen"] == r["presses"] == r["taps"] and r["lost"] == 0)


# HF2: both clocks, and what board.init() did with the always-on timer.
CLOCKS = (
    "import _zeniba_board as bd, time\n"
    "a = tuple(time.localtime()[:6])\n"
    "st, t = bd.rtc()\n"
    "print('CLOCKS sync=%s status=%d' % (bd.clock_sync(), st))\n"
    "print('CLOCKS aon=%r' % (a,))\n"
    "print('CLOCKS rtc=%r' % (tuple(t[:6]),))\n"
)


def _epoch(t):
    import calendar

    return calendar.timegm(tuple(t) + (0, 0, 0))


def parse_clocks(lines, host_time):
    """{"sync", "status", "aon", "rtc", "aon_minus_rtc_s", "rtc_offset_s"}
    of one CLOCKS run; the offset is the PCF85063A minus `host_time`, the
    host's UTC epoch seconds when the lines arrived."""
    got = _tagged(lines, "CLOCKS")
    try:
        head = re.match(r"sync=(\S+) status=(\d+)", [x for x in got if x.startswith("sync=")][-1])
        aon = ast.literal_eval([x for x in got if x.startswith("aon=")][-1][4:])
        rtc = ast.literal_eval([x for x in got if x.startswith("rtc=")][-1][4:])
    except IndexError:
        raise ValueError("no complete CLOCKS output: %r" % (got,))
    return {"sync": head.group(1), "status": int(head.group(2)), "aon": "%04d-%02d-%02d %02d:%02d:%02d" % aon,
            "rtc": "%04d-%02d-%02d %02d:%02d:%02d" % rtc, "aon_minus_rtc_s": _epoch(aon) - _epoch(rtc),
            "rtc_offset_s": round(_epoch(rtc) - host_time, 1)}


# The shell, driven by the bench instead of main.py.
SHELL = """
print()
import gc, time, zeniba_shell, _zeniba as z
sh = zeniba_shell.Shell()
sh.boot()
def run(ms, until=None):
    end = time.ticks_add(time.ticks_ms(), ms)
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        sh.step()
        if until is not None and until():
            return True
    return False
"""

# S01 and the queued-IPC item of U02, with packages ipcsrv and ipcfg saved
# as the defaults. The stop of the worker is system code; the Home press is
# the operator's.
IPCBENCH = SHELL + """
import zeniba_packages as zp
def out():
    m = z.modules(0)
    m = m.get('main') if m else None
    return m.S['out'] if m else -1
def st(tag):
    gc.collect()
    print('IPCBENCH %s out=%d queued=%d phase=%d ipc=%r free=%d alloc=%d' % (
        tag, out(), z.queued(0), z.phase(0), tuple(z.stats()['ipc']), gc.mem_free(), gc.mem_alloc()))
run(10000)
st('answering')
run(5000, lambda: out() == 4)
w = z.occupant(1)
print('IPCBENCH stopping gen=%d out=%d' % (w, out()))
ok = sh.stop_slot(1, w)
run(4000)
st('stopped')
ok = sh.launch(zp.find('ipcsrv'), 'worker')
print('IPCBENCH relaunched ok=%d gen=%d' % (ok, z.occupant(1)))
run(8000)
st('restarted')
print('IPCBENCH press HOME')
held = run(120000, lambda: z.phase(0) == 3)
st('held')
run(5000)
st('waited')
print('IPCBENCH resume ok=%d' % sh.resume())
run(6000)
st('resumed')
print('IPCBENCH done')
"""

# Positions in _zeniba.stats()["ipc"] (docs/ipc.md).
IPC_FIELDS = ("registrations", "unregistrations", "requests", "taken", "replies", "delivered", "timeouts",
              "peer_gone", "missing", "busy", "limit", "stale", "orphaned", "queue_max", "records_max", "message_max")
_PEER_GONE = -5
_MISSING = -1


def parse_ipcbench(lines):
    """The S01 run: the IPC counters at each stage, the endings the
    foreground printed between them, and the checks of docs/ipc.md."""
    stages = {}
    marks = []  # (index, name)
    endings = []  # (index, status)
    for i, line in enumerate(lines):
        m = re.search(r"IPCBENCH (\w+) out=(-?\d+) queued=(\d+) phase=(\d+) ipc=(\(.*?\)) free=(\d+) alloc=(\d+)", line)
        if m:
            vals = ast.literal_eval(m.group(5))
            stages[m.group(1)] = {"out": int(m.group(2)), "queued": int(m.group(3)), "phase": int(m.group(4)),
                                  "free": int(m.group(6)), "alloc": int(m.group(7)),
                                  "ipc": dict(zip(IPC_FIELDS, vals))}
            marks.append((i, m.group(1)))
            continue
        m = re.search(r"IPCBENCH (stopping|relaunched|press|resume)\b", line)
        if m:
            marks.append((i, "at-" + m.group(1)))
            continue
        m = re.search(r"IPCFG (?:end rid=-?\d+|refused) status=(-?\d+)", line)
        if m:
            endings.append((i, int(m.group(1))))
    want = ("answering", "stopped", "restarted", "held", "waited", "resumed")
    missing = [s for s in want if s not in stages]
    if missing or not any("IPCBENCH done" in x for x in lines):
        raise ValueError("the IPC run did not finish: no %s" % (", ".join(missing) or "done line"))
    at = dict((name, i) for i, name in marks)

    def between(a, b):
        return [s for i, s in endings if at[a] < i < at[b]]

    after_stop = between("at-stopping", "stopped")
    after_resume = between("at-resume", "resumed")
    last = stages["resumed"]["ipc"]
    # The counter is read and printed on core 0, as are the refusals.
    refused = between("answering", "restarted").count(_MISSING)
    counted = stages["restarted"]["ipc"]["missing"] - stages["answering"]["ipc"]["missing"]
    first_missing = after_stop.index(_MISSING) if _MISSING in after_stop else len(after_stop)
    checks = {
        "answered before the stop": bool(between_start(endings, at["answering"])),
        "PEER_GONE for each parked request": after_stop[:first_missing].count(_PEER_GONE) == first_missing > 0,
        "then MISSING": _MISSING in after_stop and _PEER_GONE not in after_stop[first_missing:],
        "each MISSING counted once (HF9)": counted == refused > 0,
        "answered after the restart": 0 in between("at-relaunched", "restarted"),
        "held by HOME": stages["held"]["phase"] == 3 and stages["waited"]["phase"] == 3,
        "no ending while held": not between("held", "waited"),
        "four endings after the resume": stages["waited"]["queued"] >= 4 and len(after_resume) >= 4,
        "records_max at most 8": last["records_max"] <= 8,
        "no timeout or stale reply": last["timeouts"] == 0 and last["stale"] == 0,
    }
    return {"stages": stages, "after_stop": after_stop, "after_resume": after_resume, "refused": refused,
            "checks": checks, "ok": all(checks.values())}


def between_start(endings, end):
    """OK endings before line index `end`."""
    return [s for i, s in endings if i < end and s == 0]


# S02: zeniba_s02.main() with the fixture. main() starts core 1's allocator
# first and saves as soon as it has opened the body request. On the badge the
# TLS handshake then took 11 s, because the allocator's collections stop both
# cores, and the correlator cannot bridge that with saves of 2 s. So here
# open() returns only once the first body bytes are on the badge, core 1
# starts then, and the long saves are longer than the handshake. The
# allocator runs through every save, as in main(). The request time is still
# taken before open(), as the correlator needs.
S02BENCH = """
print()
import _thread, time
import zeniba_s02 as s2
class Later:
    fn = None
    def start_new_thread(self, fn, args):
        self.fn = fn
later = Later()
alloc = s2.Alloc()
net, cfg = s2.load_net()
real = net.open
def open_body(path):
    t = real(path)
    if path.startswith('/paced/'):
        while not t.ended and not t.received:
            net.poll()
        _thread.start_new_thread(later.fn, ())
        while not alloc.loops and not alloc.done:
            time.sleep_ms(1)
    return t
net.open = open_body
cfg = dict(cfg or {})
cfg['size'] = %(size)d
cfg['interval_ms'] = %(interval_ms)d
s2.main(net=net, net_config=cfg, alloc=alloc, thread=later, core1_start_ms=0, long_bytes=%(long_bytes)d,
        pump_ms=60000)
"""


def s02_code(size=393216, interval_ms=100, long_bytes=163840):
    """The badge reads nothing during a save, so the server's send buffer
    fills, and from then on it starts no chunk the correlator could place
    inside the save. One chunk every 100 ms leaves more than a second of room.
    The whole transfer must also end within the service's 60 s deadline."""
    return S02BENCH % {"size": size, "interval_ms": interval_ms, "long_bytes": long_bytes}


# U02: a held foreground over minutes, with the saved worker running.
HELD = SHELL + """
import zeniba_procman
def st(i):
    gc.collect()
    print('HELD i=%%d ms=%%d phase=%%d queued=%%d free=%%d alloc=%%d' %% (
        i, time.ticks_diff(time.ticks_ms(), t0), z.phase(0), z.queued(0), gc.mem_free(), gc.mem_alloc()))
t0 = time.ticks_ms()
run(20000)
st(-1)
z.press_home()
run(1000, lambda: z.phase(0) == 3)
t0 = time.ticks_ms()
st(0)
for i in range(1, %(minutes)d + 1):
    run(60000)
    st(i)
print('HELD resume ok=%%d' %% sh.resume())
run(5000)
st(%(minutes)d + 1)
print('HELD done')
"""


def held_code(minutes=10):
    return SHELL + HELD[len(SHELL):] % {"minutes": minutes}


# What the heap in use may grow by over the whole hold. Opening the launcher
# takes 3 to 4 KB of it once. A sample can fall into a fetch, so the medians of
# the first and the last three samples are compared. With six samples or
# more, the two medians share no sample.
HELD_GROWTH_MAX = 16 * 1024
HELD_MIN_SAMPLES = 6


def parse_held(lines):
    """Heap figures of the held foreground: the medians of the first and
    the last three samples while held, the growth between them (in total
    and per minute) and whether it stayed within HELD_GROWTH_MAX. The raw
    first and last samples are kept beside them."""
    got = _tagged(lines, "HELD")
    if "done" not in got:
        raise ValueError("the held run did not finish")
    rows = [_fields(x) for x in got if x.startswith("i=")]
    held = [r for r in rows if r["phase"] == 3]
    if len(held) < HELD_MIN_SAMPLES:
        raise ValueError("%d held samples, %d needed: %r" % (len(held), HELD_MIN_SAMPLES, rows))
    minutes = (held[-1]["ms"] - held[0]["ms"]) / 60000
    first, last = (sorted(r["alloc"] for r in part)[1] for part in (held[:3], held[-3:]))
    growth = last - first
    return {"minutes": round(minutes, 1), "samples": len(held), "alloc_first_median": first,
            "alloc_last_median": last, "alloc_growth": growth, "alloc_first": held[0]["alloc"],
            "alloc_last": held[-1]["alloc"], "alloc_max": max(r["alloc"] for r in held), "free_last": held[-1]["free"],
            "queued_max": max(r["queued"] for r in held), "growth_per_min": round(growth / minutes) if minutes else None,
            "bounded": growth <= HELD_GROWTH_MAX, "resumed": rows[-1]["phase"] == 2}


# U02: from a Home press (system code) to the launcher's frame on its way,
# on the badge's own clock. The camera figure adds the input service's
# debounce and the panel.
HOMETIME = SHELL + """
run(10000)
for i in range(%(count)d):
    run(1500)
    t = time.ticks_us()
    z.press_home()
    while sh.mode == 'app' or sh.dirty:
        sh.step()
    a = time.ticks_diff(time.ticks_us(), t)
    while sh.board.present():
        pass
    b = time.ticks_diff(time.ticks_us(), t)
    print('HOMETIME i=%%d mode=%%s drawn_us=%%d sent_us=%%d' %% (i, sh.mode, a, b))
    run(500)
    sh.resume()
print('HOMETIME done')
"""


def hometime_code(count=10):
    return SHELL + HOMETIME[len(SHELL):] % {"count": count}


def parse_hometime(lines):
    got = _tagged(lines, "HOMETIME")
    if "done" not in got:
        raise ValueError("the Home timing run did not finish")
    rows = [_fields(x) for x in got if x.startswith("i=")]
    if not rows or any("mode=launcher" not in x for x in got if x.startswith("i=")):
        raise ValueError("Home did not open the launcher: %r" % (got,))

    def spread(key):
        v = sorted(r[key] for r in rows)
        return {"min_ms": round(v[0] / 1000, 1), "median_ms": round(v[len(v) // 2] / 1000, 1),
                "max_ms": round(v[-1] / 1000, 1)}

    return {"presses": len(rows), "drawn": spread("drawn_us"), "sent": spread("sent_us")}


# DOWN in the launcher, pressed by pulling its pin (GPIO6) low through the
# SIO registers, so the edge takes the button's whole path. Gaps and hold
# times vary, and the worker keeps fetching. A press that moves nothing
# within 400 ms counts as lost.
DOWNTIME = SHELL + """
import machine
m = machine.mem32
PIN = 1 << 6
run(8000)
z.press_home()
run(1500)
s0 = sh.board.stats()
for i in range(%(count)d):
    run(60 + i * 37 %% 240)
    hold = 25000 + i * 13 %% 90 * 1000
    was, down, drawn, sent = sh.sel, True, -1, -1
    m[0xd0000020] = PIN
    m[0xd0000038] = PIN
    t = time.ticks_us()
    while True:
        sh.step()
        us = time.ticks_diff(time.ticks_us(), t)
        if down and us >= hold:
            m[0xd0000040] = PIN
            down = False
        if drawn < 0 and sh.sel != was and not sh.dirty:
            drawn = us
            while sh.board.present():
                pass
            sent = time.ticks_diff(time.ticks_us(), t)
        if not down and (drawn >= 0 or us > 400000):
            break
    print('DOWNTIME i=%%d moved=%%d drawn_us=%%d sent_us=%%d' %% (i, (sh.sel - was) %% len(sh.items), drawn, sent))
s1 = sh.board.stats()
print('DOWNTIME end presses=%%d lost_taps=%%d resyncs=%%d' %% tuple(
    s1[k] - s0[k] for k in ('presses', 'lost_taps', 'resyncs')))
print('DOWNTIME done')
"""


def downtime_code(count=200):
    return SHELL + DOWNTIME[len(SHELL):] % {"count": count}


def parse_downtime(lines):
    got = _tagged(lines, "DOWNTIME")
    ends = [_fields(x[4:]) for x in got if x.startswith("end ")]
    rows = [_fields(x) for x in got if x.startswith("i=")]
    if "done" not in got or not ends or not rows:
        raise ValueError("the DOWN timing run did not finish")
    seen = [r for r in rows if r["moved"] == 1 and 0 <= r["drawn_us"] <= r["sent_us"]]

    def spread(key):
        v = sorted(r[key] for r in seen)
        return {"min_ms": round(v[0] / 1000, 1), "median_ms": round(v[len(v) // 2] / 1000, 1),
                "p95_ms": round(v[len(v) * 95 // 100] / 1000, 1), "max_ms": round(v[-1] / 1000, 1)}

    return {"made": len(rows), "moved_one": len(seen), "counted": ends[-1]["presses"],
            "lost_taps": ends[-1]["lost_taps"], "drawn": spread("drawn_us") if seen else {},
            "sent": spread("sent_us") if seen else {},
            "ok": len(seen) == len(rows) == ends[-1]["presses"] and ends[-1]["lost_taps"] == 0}


# U04 rejoin (H7.06): the shell with its saved defaults, watched while the
# host switches the hotspot off and on. A line whenever the radio's status,
# the worker's record or the shell's link note changes, and one every 10 s
# besides. The worker never has two requests in flight, so a change of
# LATEST after a new entry in STARTS is the end of that new request. The
# service's joins and retries (HF11; None without it) are part of the row:
# each changes at most once a join, about one a minute while the link is down.
REJOIN = SHELL + """
try:
    import network
    wl = network.WLAN(network.STA_IF)
except Exception:
    wl = None
def snap():
    m = z.modules(1)
    m = m.get('worker') if m else None
    w = (m.LATEST or {}) if m else {}
    v = sh.svc.stats if sh.svc is not None else {}
    return (wl.status() if wl else -99, len(m.STARTS) if m else -1, w.get('seq'), w.get('status'),
            v.get('joins'), v.get('retries'), sh.net_note)
t0 = time.ticks_ms()
print('REJOIN start')
last = None
beat = el = 0
while el < %(total_ms)d:
    run(50)
    el = time.ticks_diff(time.ticks_ms(), t0)
    s = snap()
    if s != last or el >= beat:
        print('REJOIN ms=%%d wlan=%%d starts=%%d seq=%%r status=%%r joins=%%r retries=%%r note=%%r' %% ((el,) + s))
        last = s
        beat = el + 10000
print('REJOIN done')
"""


def rejoin_code(total_s):
    """The watch, ending by itself `total_s` seconds after its start line."""
    return SHELL + REJOIN[len(SHELL):] % {"total_ms": int(total_s * 1000)}


# The worst case after the hotspot is back: a 60 s pause between retries plus
# a join with its 30 s deadline, then one minutely request.
REJOIN_UP_S = 100
REJOIN_FETCH_S = 150

_REJOIN_ROW = re.compile(r"REJOIN ms=(\d+) wlan=(-?\d+) starts=(-?\d+) seq=(\S+) status=(\S+)"
                         r" joins=(\S+) retries=(\S+) note=(.*)$")


def _literal(text):
    try:
        return ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return text


def _changes(values):
    out = []
    for v in values:
        if not out or out[-1] != v:
            out.append(v)
    return out


def judge_rejoin(lines, off_t, on_t):
    """Judges one rejoin run. `lines` are (host time, text) pairs of the
    console since the watch started; `off_t` and `on_t` are the host times
    at which the hotspot went off and came back.

    Passes when the link left `up` while the hotspot was off, was `up`
    again within REJOIN_UP_S of the hotspot's return, and a worker request
    that started after that ended with status 0 within REJOIN_FETCH_S of
    the hotspot's return. A traceback fails the run; a run without its
    done line is a ValueError. The service's last joins and retries
    counts are reported and do not change the verdict."""
    rows = []
    traceback = done = False
    for t, text in lines:
        traceback = traceback or "Traceback" in text
        done = done or "REJOIN done" in text
        m = _REJOIN_ROW.search(text)
        if m:
            rows.append({"t": t, "ms": int(m.group(1)), "wlan": int(m.group(2)), "starts": int(m.group(3)),
                         "seq": _literal(m.group(4)), "status": _literal(m.group(5)),
                         "joins": _literal(m.group(6)), "retries": _literal(m.group(7)),
                         "note": _literal(m.group(8).strip())})
    if not traceback and not (done and rows):
        raise ValueError("the rejoin run did not finish: %d lines, done line %s" % (len(rows), done))
    # The badge's own clock, placed on the host's: a line reaches the host
    # some time after it was printed, never before.
    if rows:
        base = min(r["t"] - r["ms"] / 1000 for r in rows)
        for r in rows:
            r["at"] = base + r["ms"] / 1000
    after = [r for r in rows if r["at"] >= off_t]
    drop = next((i for i, r in enumerate(after) if r["note"] != "up"), None)
    up = None if drop is None else next((i for i in range(drop, len(after)) if after[i]["note"] == "up"), None)
    good = start = None
    if up is not None:
        # A request that started in the same 50 ms step as the link came up
        # already shows in this row, so it counts as before: this fails safe.
        base_starts = after[up]["starts"]
        start = next((i for i in range(up + 1, len(after)) if after[i]["starts"] > base_starts), None)
    if start is not None:
        seq = after[start]["seq"]
        good = next((i for i in range(start + 1, len(after))
                     if after[i]["seq"] != seq and after[i]["status"] == 0), None)
    up_s = None if up is None else round(after[up]["at"] - on_t, 1)
    fetch_s = None if good is None else round(after[good]["at"] - on_t, 1)
    checks = {
        "no traceback": not traceback,
        "the link left up while the hotspot was off": drop is not None and after[drop]["at"] < on_t,
        "the link stayed down until the hotspot was back": up_s is not None and up_s >= -1,
        "link up within %d s" % REJOIN_UP_S: up_s is not None and up_s <= REJOIN_UP_S,
        "a request started after that ended OK within %d s" % REJOIN_FETCH_S:
            fetch_s is not None and fetch_s <= REJOIN_FETCH_S,
    }
    last = rows[-1] if rows else {}
    return {"off_s": round(on_t - off_t, 1), "up_after_on_s": up_s, "fetch_after_on_s": fetch_s,
            "notes": _changes(r["note"] for r in after), "wlan": _changes(r["wlan"] for r in after),
            "starts": last.get("starts"), "last_status": last.get("status"), "joins": last.get("joins"),
            "retries": last.get("retries"),
            "failed": [k for k, ok in checks.items() if not ok], "ok": all(checks.values())}
