# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS hwbench worker app "ipcsrv": serves the "weather" service over
# zeniba_ipc and answers every parked request every 2 s, so a person at the
# bench can watch the S01 scenario: requests park, the flush answers them,
# and stopping this worker ends every request with PEER_GONE. Every event is
# printed on the USB console as one line starting with "IPCSRV ".
import _zeniba as z
import zeniba_ipc as ipc
import time

# S["parked"]: list of request ids waiting for the next flush. S["answered"]:
# total replies stored. S["n"]: flush counter, also the value in replies.
S = {"parked": [], "answered": 0, "n": 0}


def on_request(ctx, rid, value):
    try:
        S["parked"].append(rid)
        print("IPCSRV request rid=%d value=%r parked=%d"
              % (rid, value, len(S["parked"])))
    except Exception as e:
        print("IPCSRV error %r" % (e,))


def flush(ctx, h):
    try:
        S["n"] += 1
        parked = S["parked"]
        count = 0
        for rid in parked:
            if ipc.reply(rid, {"n": S["n"], "t": time.ticks_ms()}):
                count += 1
                S["answered"] += 1
        print("IPCSRV flush n=%d replied=%d of=%d answered=%d"
              % (S["n"], count, len(parked), S["answered"]))
        del parked[:]
    except Exception as e:
        print("IPCSRV error %r" % (e,))


def start(ctx):
    try:
        st = ipc.register("weather", on_request)
        print("IPCSRV start register=%d" % st)
        z.after(2000, flush, 2000)
    except Exception as e:
        print("IPCSRV error %r" % (e,))


def on_event(ctx, kind, arg):
    # The shell posts EV_NET once Wi-Fi is up. An instance without on_event is
    # stopped by its first event (AttributeError).
    pass
