# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS hwbench foreground app "probe": shows on the screen and on the
# USB console what the reference worker "minutely" reports over zeniba_ipc,
# so a person at the bench can see that the worker's HTTPS fetches succeed.
import _zeniba as z
import _zeniba_board as b
import zeniba_ipc as ipc

EV_RESUMED = 0x4202
# S["rid"]: the outstanding request id, or None. S["last"]: the last reply
# value dict, or None. S["ipc"]: the last negative ipc.request() status, or
# None. S["n"]: how many replies arrived.
S = {"rid": None, "last": None, "ipc": None, "n": 0}


def draw():
    v = S["last"]
    seq = v["seq"] if isinstance(v, dict) else None
    st = v["status"] if isinstance(v, dict) else None
    dig = v["body_digest"] if isinstance(v, dict) else None
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    b.text(2, 2, "PROBE minutely", 1, 0xFFFF)
    b.text(2, 20, "seq %s" % seq, 1, 0xFFFF)
    color = 0x07E0 if st == 0 else 0xFFE0
    b.text(2, 34, "fetch status %s" % st, 1, color)
    if isinstance(dig, str):
        dig = dig[:16]  # keep the line within 26 characters
    b.text(2, 48, "digest %s" % dig, 1, 0xFFFF)
    b.text(2, 62, "ipc %s" % S["ipc"], 1, 0xFFFF)
    b.text(2, 76, "replies %d" % S["n"], 1, 0xFFFF)
    b.present()


def tick(ctx, h):
    try:
        if S["rid"] is not None:
            return
        rid = ipc.request("minutely", "latest", on_reply, 2000)
        if rid < 0:
            S["ipc"] = rid
            print("PROBE ipc status=%d" % rid)
            draw()
        else:
            S["rid"] = rid
    except Exception as e:
        print("PROBE error %r" % (e,))


def on_reply(ctx, rid, status, value):
    try:
        S["rid"] = None
        if status == ipc.OK and isinstance(value, dict):
            S["last"] = value
        S["n"] += 1
        seq = value.get("seq") if isinstance(value, dict) else None
        st = value.get("status") if isinstance(value, dict) else None
        t_mono = value.get("t_mono") if isinstance(value, dict) else None
        dig = value.get("body_digest") if isinstance(value, dict) else None
        print("PROBE latest ipc=%s seq=%s status=%s t_mono=%s digest=%s n=%d"
              % (status, seq, st, t_mono, dig, S["n"]))
        draw()
    except Exception as e:
        print("PROBE error %r" % (e,))


def on_event(ctx, kind, arg):
    if kind == EV_RESUMED:
        draw()


def start(ctx):
    draw()
    z.after(200, tick, 5000)
