# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS U04 reference worker "minutely": at most one HTTPS GET per
# monotonic minute through the zeniba_net facade, missed minutes coalesced
# into one request, and the latest result served over zeniba_ipc as
# service "minutely". A parked "next" is answered when the next fetch ends
# or after NEXT_POLLS polls, whichever comes first (docs/reference-apps.md).
import _zeniba as z
import zeniba_ipc as ipc

EV_NET = 0x4E10  # zeniba_netapi: the facade is in this instance's cache
EV_READABLE = 0x4E01
EV_END = 0x4E02
URL = "https://example.com/"
PERIOD_MS = 60000
POLL_MS = 5000
WAITING_MAX = 4
NEXT_POLLS = 11  # answer a parked "next" after 11 polls (55 s), before the 60 s IPC timeout cap

# "waiting" holds (rid, parked_ticks) pairs: the request id and the poll
# count when the "next" parked.
S = {"net": None, "t": None, "last": None, "digest": 0, "size": 0, "waiting": [], "ticks": 0}
LATEST = {"seq": 0, "status": -1, "t_mono": 0, "body_digest": ""}
STARTS = []  # t_mono of every request start, for the fixtures


def due(net):
    if S["last"] is None:
        return True
    return net.ticks_diff(net.ticks_ms(), S["last"]) >= PERIOD_MS


def fetch():
    # Starts one request if the facade is here, none is in flight and a
    # minute has passed since the last start. Missed minutes add nothing.
    net = S["net"]
    if net is None or S["t"] is not None or not due(net):
        return
    now = net.ticks_ms()
    S["last"] = now
    S["digest"] = 0
    S["size"] = 0
    STARTS.append(now)
    try:
        S["t"] = net.open(URL)
    except Exception:  # noqa: BLE001 - no handle: try again next minute
        S["t"] = None
        finish(-1, now)


def read():
    t = S["t"]
    if t is None:
        return
    buf = bytearray(256)
    while True:
        n = t.readinto(buf)
        if n == 0:
            return
        d = S["digest"]
        for i in range(n):
            d = (d * 31 + buf[i]) & 0xFFFFFFFF
        S["digest"] = d
        S["size"] += n


def finish(status, now):
    LATEST["seq"] += 1
    LATEST["status"] = status
    LATEST["t_mono"] = now
    LATEST["body_digest"] = "%08x" % S["digest"]
    waiting, S["waiting"] = S["waiting"], []
    for rid, _ in waiting:
        ipc.reply(rid, dict(LATEST))


def on_request(ctx, rid, value):
    if value == "next" and len(S["waiting"]) < WAITING_MAX:
        S["waiting"].append((rid, S["ticks"]))
    else:
        ipc.reply(rid, dict(LATEST))


def tick(ctx, h):
    # Answer waiters parked long enough to hit the IPC timeout before the
    # next fetch even starts. The count is polls, virtual in the fixture
    # and real on the badge, so the early reply is testable.
    S["ticks"] += 1
    parked, S["waiting"] = S["waiting"], []
    for rid, parked_at in parked:
        if S["ticks"] - parked_at >= NEXT_POLLS:
            ipc.reply(rid, dict(LATEST))
        else:
            S["waiting"].append((rid, parked_at))
    fetch()


def start(ctx):
    ipc.register("minutely", on_request)
    z.after(POLL_MS, tick, POLL_MS)


def on_event(ctx, kind, arg):
    if kind == EV_NET:
        import zeniba_net

        S["net"] = zeniba_net
        fetch()
    elif kind == EV_READABLE:
        read()
    elif kind == EV_END:
        t = S["t"]
        if t is None:
            return
        read()
        code = t.result()
        t.close()
        S["t"] = None
        finish(code[0] if code is not None else -1, S["net"].ticks_ms())
