# SPDX-License-Identifier: Apache-2.0
#
# S01 IPC on the unix port: the badge's zeniba_ipc module, driven through
# _zitest the way the dispatchers drive it. Run by the runtime-host-loader
# check:
#
#   micropython tests/unix/test_ipc.py
#
# Slot 0 is the foreground, slot 1 the worker. _zitest.call(slot, f, ...)
# runs f inside a callback of the slot's instance; _zitest.run(slot)
# delivers what is ready for it.

import gc
import zeniba_ipc as ipc
import _zitest as t

FG, WK = 0, 1
failures = []


def check(cond, what):
    if not cond:
        failures.append(what)
        print("FAIL", what)


def raises(exc, f, *args):
    try:
        f(*args)
    except exc:
        return True
    except Exception as e:  # noqa: BLE001
        print("  raised", type(e).__name__, e)
        return False
    return False


def fresh(fg=1, wk=1):
    t.reset()
    t.launch(FG, fg)
    t.launch(WK, wk)


# ---- codec ----

OUT_OF_RANGE = (2**63, 2**64, 2**64 + 5, 2**100, -(2**63) - 1, -(2**64), -(2**64) - 5, -(2**100))
IN_RANGE = (2**63 - 1, -(2**63), 2**62, -(2**62) - 1, 2**32, -(2**32))

def test_codec():
    values = [
        None, True, False, 0, -1, 7, 2**31, -(2**31) - 1, 2**62, -(2**63), 2**63 - 1,
        1.5, -0.25, "", "latest", "héllo ☃", [], {}, [1, [2, [3]]],
        {"temperature_c": 22.4, "ok": True, "tags": ["a", "b"], "n": None},
        {"nested": {"deeper": {"list": [{}, [], ""]}}},
    ]
    for v in values:
        out = t.decode(t.encode(v))
        check(out == v and type(out) is type(v), "round trip %r -> %r" % (v, out))
    # By value: a received container is a new object, and shared references
    # arrive as separate copies.
    inner = [1, 2]
    sent = {"a": inner, "b": inner}
    got = t.decode(t.encode(sent))
    check(got == sent and got["a"] is not inner and got["a"] is not got["b"], "copies by value")
    got["a"].append(3)
    check(inner == [1, 2] and got["b"] == [1, 2], "mutating the copy leaves the original")
    # bool stays bool, int stays int.
    check(t.decode(t.encode([True, 1])) == [True, 1] and t.decode(t.encode(True)) is True, "bool is not int")

    # Unsupported types and keys.
    for bad in ((1, 2), b"bin", bytearray(2), {1, 2}, object(), {1: "x"}, {(1,): 2}, len):
        check(raises(TypeError, t.encode, bad), "refuses %r" % (bad,))

    class L(list):
        pass
    check(raises(TypeError, t.encode, L()), "refuses a list subclass")

    # Integers outside signed 64 bits, positive and negative, just past the
    # edge and far beyond it. -(2**64) once encoded as 0.
    for bad in OUT_OF_RANGE:
        check(raises(OverflowError, t.encode, bad), "refuses %d" % bad)
        check(raises(OverflowError, t.encode, [1, {"k": bad}]), "refuses nested %d" % bad)
    for good in IN_RANGE:
        out = t.decode(t.encode(good))
        check(out == good and type(out) is int, "round trip %d" % good)

    # Cycles, through lists and dicts.
    a = [1]
    a.append(a)
    check(raises(ValueError, t.encode, a), "refuses a list cycle")
    d = {}
    d["self"] = [d]
    check(raises(ValueError, t.encode, d), "refuses a dict cycle")

    # Nesting: NEST_MAX containers deep is fine, one more is refused.
    v = 0
    for _ in range(ipc.NEST_MAX):
        v = [v]
    check(t.decode(t.encode(v)) == v, "%d levels" % ipc.NEST_MAX)
    check(raises(ValueError, t.encode, [v]), "refuses %d levels" % (ipc.NEST_MAX + 1))

    # Size: exactly MSG_MAX bytes is fine, one more is refused. A str costs
    # 3 bytes of framing.
    check(len(t.encode("x" * (ipc.MSG_MAX - 3))) == ipc.MSG_MAX, "MSG_MAX bytes")
    check(raises(ValueError, t.encode, "x" * (ipc.MSG_MAX - 2)), "refuses MSG_MAX + 1 bytes")
    check(raises(ValueError, t.encode, list(range(100))), "refuses 100 ints")
    check(raises(ValueError, t.encode, "x" * 70000), "refuses a str longer than a length field")

    # A corrupt message raises instead of reading past its end.
    good = t.encode({"k": [1, 2]})
    for cut in range(1, len(good)):
        check(raises(RuntimeError, t.decode, good[:cut]), "truncated at %d" % cut)
    check(raises(RuntimeError, t.decode, good + b"\x00"), "trailing byte")
    check(raises(RuntimeError, t.decode, b"\x09"), "unknown tag")


def heap_for_worst_case():
    # The most objects a MSG_MAX message can create: empty lists, 3 bytes
    # each, inside one list.
    n = (ipc.MSG_MAX - 3) // 3
    msg = t.encode([[] for _ in range(n)])
    gc.collect()
    before = gc.mem_alloc()
    v = t.decode(msg)
    after = gc.mem_alloc()
    check(len(v) == n, "worst case decoded")
    # A dict of short keys and None values.
    keys = {}
    i = 0
    while True:
        keys["k%d" % i] = None
        try:
            t.encode(keys)
        except ValueError:
            del keys["k%d" % i]
            break
        i += 1
    msg2 = t.encode(keys)
    gc.collect()
    before2 = gc.mem_alloc()
    v2 = t.decode(msg2)
    after2 = gc.mem_alloc()
    check(len(v2) == len(keys), "dict worst case decoded")
    return n, after - before, len(keys), after2 - before2


# ---- guest API ----

class Server:
    def __init__(self, reply_now=True):
        self.got = []
        self.reply_now = reply_now
        self.latest = {"temperature_c": 22.4}

    def handler(self, ctx, rid, value):
        self.got.append((ctx, rid, value))
        if self.reply_now:
            if value == "latest":
                ipc.reply(rid, self.latest)
            else:
                ipc.reply(rid, {"echo": value})


class Client:
    def __init__(self):
        self.results = []

    def cb(self, ctx, rid, status, value):
        self.results.append((ctx, rid, status, value))


def test_round_trip():
    fresh()
    s = Server()
    check(t.call(WK, ipc.register, "weather", s.handler) == ipc.OK, "register")
    c = Client()
    token = t.call(FG, ipc.lookup, "weather")
    check(isinstance(token, int) and token > 0, "lookup gives a token")
    rid = t.call(FG, ipc.request, "weather", "latest", c.cb)
    check(isinstance(rid, int) and rid > 0, "request gives an id")
    rid2 = t.call(FG, ipc.request, token, [1, "two", {"three": 3.0}], c.cb, 500)
    check(t.held(FG) == (2, 2, 2), "two requests outstanding %r" % (t.held(FG),))
    t.poll()
    check(t.run(WK) == 2, "worker ran both requests")
    check([g[2] for g in s.got] == ["latest", [1, "two", {"three": 3.0}]], "requests in order")
    check(s.got[0][0] == (WK, 1), "server ctx")
    t.poll()
    check(t.run(FG) == 2, "client ran both replies")
    check(c.results[0] == ((FG, 1), rid, ipc.OK, {"temperature_c": 22.4}), "reply %r" % (c.results[0],))
    check(c.results[1][1:] == (rid2, ipc.OK, {"echo": [1, "two", {"three": 3.0}]}), "echo")
    # The reply is a copy: the worker's latest reading is unchanged.
    c.results[0][3]["temperature_c"] = 0
    check(s.latest == {"temperature_c": 22.4}, "worker state untouched")
    check(t.held(FG) == (0, 0, 0), "nothing left for the client %r" % (t.held(FG),))
    check(t.held(WK) == (1, 1, 0), "the worker keeps its registration only")
    # A second reply to the same request is refused.
    check(t.call(WK, ipc.reply, s.got[0][1], 1) is False, "second reply refused")


def test_deferred_reply():
    fresh()
    s = Server(reply_now=False)
    t.call(WK, ipc.register, "weather", s.handler)
    c = Client()
    rid = t.call(FG, ipc.request, "weather", "latest", c.cb)
    t.run(WK)
    check(t.run(FG) == 0, "nothing for the client yet")
    # The worker answers from a later callback.
    t.advance(100)
    t.poll()
    check(t.call(WK, ipc.reply, s.got[0][1], {"late": True}) is True, "late reply accepted")
    t.run(FG)
    check(c.results == [((FG, 1), rid, ipc.OK, {"late": True})], "deferred %r" % (c.results,))


def test_errors_reported():
    fresh()
    c = Client()
    # Missing service, by name and by stale token.
    check(t.call(FG, ipc.request, "weather", 1, c.cb) == ipc.MISSING, "missing")
    check(t.stats()["missing"] == 1, "a refusal by name is counted")
    check(t.call(FG, ipc.lookup, "weather") is None, "lookup missing")
    check(t.stats()["missing"] == 1, "a lookup is not a refusal")
    s = Server(reply_now=False)
    t.call(WK, ipc.register, "weather", s.handler)
    # Busy: the worker's queue holds QUEUE_DEPTH untaken requests.
    for i in range(ipc.QUEUE_DEPTH):
        check(t.call(FG, ipc.request, "weather", i, c.cb) > 0, "queued %d" % i)
    check(t.call(FG, ipc.request, "weather", 9, c.cb) in (ipc.BUSY, ipc.LIMIT), "busy or limit")
    fresh()
    s = Server(reply_now=False)
    t.call(WK, ipc.register, "weather", s.handler)
    for i in range(2):
        t.call(FG, ipc.request, "weather", i, c.cb)
        t.call(WK, ipc.request, "weather", i, c.cb)
    check(t.call(FG, ipc.request, "weather", 9, c.cb) == ipc.BUSY, "busy")
    # Limit: the foreground's requests were taken, so the queue has room,
    # but it already has OUTSTANDING requests.
    t.run(WK)
    t.run(WK)
    t.call(FG, ipc.request, "weather", 2, c.cb)
    t.call(FG, ipc.request, "weather", 3, c.cb)
    check(t.call(FG, ipc.request, "weather", 4, c.cb) == ipc.LIMIT, "limit")
    # Programming errors raise before anything is held.
    held = t.held(FG)
    check(raises(TypeError, t.call, FG, ipc.request, "weather", (1,), c.cb), "tuple refused")
    check(raises(ValueError, t.call, FG, ipc.request, "weather", "x" * 600, c.cb), "oversize refused")
    check(raises(TypeError, t.call, FG, ipc.request, "weather", 1, 5), "callback must be callable")
    check(raises(ValueError, t.call, FG, ipc.request, "weather", 1, c.cb, 0), "timeout 0")
    check(raises(ValueError, t.call, FG, ipc.request, "weather", 1, c.cb, ipc.TIMEOUT_MAX_MS + 1), "timeout max")
    check(raises(ValueError, t.call, FG, ipc.request, "Weather!", 1, c.cb), "bad name")
    check(t.held(FG) == held, "refused requests hold nothing")
    check(raises(TypeError, t.call, WK, ipc.reply, s.got[0][1], {1, 2}), "bad reply refused")
    check(t.call(WK, ipc.reply, s.got[0][1], "fine") is True, "request still answerable after a bad reply")
    # Outside any callback.
    check(raises(RuntimeError, ipc.request, "weather", 1, c.cb), "unbound request")
    check(raises(RuntimeError, ipc.register, "x", c.cb), "unbound register")


def test_register_rules():
    fresh()
    s = Server()
    check(raises(ValueError, t.call, WK, ipc.register, "", s.handler), "empty name")
    check(raises(ValueError, t.call, WK, ipc.register, "a" * 17, s.handler), "long name")
    check(raises(TypeError, t.call, WK, ipc.register, 5, s.handler), "int name")
    check(raises(TypeError, t.call, WK, ipc.register, "weather", None), "handler not callable")
    check(t.held(WK) == (0, 0, 0), "refused registrations hold nothing")
    check(t.call(WK, ipc.register, "weather", s.handler) == ipc.OK, "register")
    check(raises(RuntimeError, t.call, WK, ipc.register, "other", s.handler), "one name per instance")
    check(t.call(FG, ipc.register, "weather", s.handler) == ipc.BUSY, "name taken")
    check(t.held(FG) == (0, 0, 0), "busy registration holds nothing")
    check(t.call(WK, ipc.unregister) is True, "unregister")
    check(t.call(WK, ipc.unregister) is False, "unregister twice")
    check(t.held(WK) == (0, 0, 0), "unregister releases the handle")
    check(t.call(FG, ipc.register, "weather", s.handler) == ipc.OK, "name free again")


def test_timeout():
    fresh()
    s = Server(reply_now=False)
    t.call(WK, ipc.register, "weather", s.handler)
    c = Client()
    rid = t.call(FG, ipc.request, "weather", "latest", c.cb, 50)
    t.run(WK)
    t.advance(49)
    t.poll()
    check(t.run(FG) == 0, "not yet")
    t.advance(1)
    t.poll()
    check(t.run(FG) == 1 and c.results == [((FG, 1), rid, ipc.TIMEOUT, None)], "timeout %r" % (c.results,))
    check(t.call(WK, ipc.reply, s.got[0][1], 1) is False, "late reply dropped")
    t.poll()
    check(t.run(FG) == 0 and len(c.results) == 1, "ends once")
    check(t.held(FG) == (0, 0, 0), "nothing held after timeout")


def test_timeout_without_poll():
    # No poll at all: take and reply decide expiry from the same clock.
    fresh()
    s = Server(reply_now=False)
    t.call(WK, ipc.register, "weather", s.handler)
    c = Client()
    # Expires before the worker takes it.
    r1 = t.call(FG, ipc.request, "weather", "a", c.cb, 50)
    t.advance(50)
    check(t.run(WK) == 1 and s.got == [], "an expired request never reaches the handler")
    check(t.run(FG) == 1 and c.results == [((FG, 1), r1, ipc.TIMEOUT, None)], "timeout before take %r" % (c.results,))
    # Expires after the take, before the reply.
    r2 = t.call(FG, ipc.request, "weather", "b", c.cb, 50)
    t.run(WK)
    check(len(s.got) == 1, "taken in time")
    t.advance(49)
    t.advance(1)
    check(t.call(WK, ipc.reply, s.got[0][1], "late") is False, "reply at the deadline refused")
    check(t.run(FG) == 1 and c.results[-1] == ((FG, 1), r2, ipc.TIMEOUT, None), "timeout after take %r" % (c.results,))
    t.poll()
    check(t.run(FG) == 0 and len(c.results) == 2, "each ends once")
    check(t.held(FG) == (0, 0, 0), "nothing held")
    check(t.stats()["timeouts"] == 2, "two timeouts")


def test_int_range_guest_path():
    fresh()
    s = Server()
    t.call(WK, ipc.register, "echo", s.handler)
    c = Client()
    for bad in OUT_OF_RANGE:
        held = t.held(FG)
        check(raises(OverflowError, t.call, FG, ipc.request, "echo", bad, c.cb), "request refuses %d" % bad)
        check(t.held(FG) == held, "refused request %d holds nothing" % bad)
    check(t.stats()["requests"] == 0, "no refused request was queued")
    # A reply that overflows leaves the request answerable.
    s2 = Server(reply_now=False)
    fresh()
    t.call(WK, ipc.register, "echo", s2.handler)
    rid = t.call(FG, ipc.request, "echo", 0, c.cb)
    t.run(WK)
    for bad in OUT_OF_RANGE:
        check(raises(OverflowError, t.call, WK, ipc.reply, s2.got[0][1], {"v": bad}), "reply refuses %d" % bad)
    check(t.held(FG) == (1, 1, 1), "request still outstanding")
    check(t.call(WK, ipc.reply, s2.got[0][1], list(IN_RANGE)) is True, "endpoints accepted")
    c.results.clear()
    t.run(FG)
    check(c.results == [((FG, 1), rid, ipc.OK, list(IN_RANGE))], "endpoints round trip %r" % (c.results,))
    # Endpoints as requests, through the handler and back.
    fresh()
    t.call(WK, ipc.register, "echo", Server().handler)
    c.results.clear()
    for good in IN_RANGE:
        t.call(FG, ipc.request, "echo", good, c.cb)
        t.run(WK)
        t.run(FG)
    check([r[3] for r in c.results] == [{"echo": g} for g in IN_RANGE], "request endpoints %r" % (c.results,))
    check(t.held(FG) == (0, 0, 0) and t.held(WK) == (1, 1, 0), "nothing leaked")


def test_peer_gone_and_name_reuse():
    fresh(wk=1)
    old = Server(reply_now=False)
    t.call(WK, ipc.register, "weather", old.handler)
    c = Client()
    token = t.call(FG, ipc.lookup, "weather")
    r1 = t.call(FG, ipc.request, token, "latest", c.cb)
    t.run(WK)
    r2 = t.call(FG, ipc.request, token, "latest", c.cb)
    old_rid = old.got[0][1]
    # The worker stops with one request taken and one queued.
    t.stop(WK)
    t.poll()
    t.run(FG)
    check(sorted((r[1], r[2]) for r in c.results) == sorted([(r1, ipc.PEER_GONE), (r2, ipc.PEER_GONE)]),
          "peer gone %r" % (c.results,))
    # Another worker registers the same name.
    t.launch(WK, 2)
    new = Server()
    check(t.call(WK, ipc.register, "weather", new.handler) == ipc.OK, "name reused")
    token2 = t.call(FG, ipc.lookup, "weather")
    check(token2 != token, "new token")
    check(t.call(FG, ipc.request, token, "latest", c.cb) == ipc.MISSING, "old token is missing")
    check(t.call(WK, ipc.reply, old_rid, "stale") is False, "old request ID is stale for the new worker")
    r3 = t.call(FG, ipc.request, "weather", "latest", c.cb)
    t.run(WK)
    check(len(new.got) == 1 and new.got[0][0] == (WK, 2), "new worker got only the new request")
    t.run(FG)
    check(c.results[-1][1:] == (r3, ipc.OK, {"temperature_c": 22.4}), "new session works")
    check(len(c.results) == 3, "every request ended once")


def test_client_gone():
    fresh()
    s = Server(reply_now=False)
    t.call(WK, ipc.register, "weather", s.handler)
    c = Client()
    t.call(FG, ipc.request, "weather", 1, c.cb)
    t.run(WK)
    t.call(FG, ipc.request, "weather", 2, c.cb)
    t.stop(FG)
    check(t.held(FG) == (0, 0, 0), "stopped client holds nothing")
    check(t.call(WK, ipc.reply, s.got[0][1], 1) is False, "reply to stopped client dropped")
    t.run(WK)
    check(len(s.got) == 1, "queued request of a stopped client never reaches the worker")
    t.launch(FG, 2)
    t.poll()
    check(t.run(FG) == 0 and c.results == [], "replacement hears nothing")


def test_cancel():
    fresh()
    s = Server(reply_now=False)
    t.call(WK, ipc.register, "weather", s.handler)
    c = Client()
    rid = t.call(FG, ipc.request, "weather", 1, c.cb)
    t.run(WK)
    check(t.call(FG, ipc.cancel, rid) is True, "cancel")
    check(t.call(FG, ipc.cancel, rid) is False, "cancel twice")
    check(t.held(FG) == (0, 0, 0), "cancel releases everything")
    check(t.call(WK, ipc.reply, s.got[0][1], 1) is False, "reply after cancel dropped")
    t.poll()
    check(t.run(FG) == 0 and c.results == [], "no callback after cancel")
    # Another instance cannot cancel it.
    rid = t.call(FG, ipc.request, "weather", 2, c.cb)
    check(t.call(WK, ipc.cancel, rid) is False, "worker cannot cancel the foreground's request")


def test_handler_exceptions():
    fresh()

    def bad(ctx, rid, value):
        raise ValueError("boom")
    t.call(WK, ipc.register, "weather", bad)
    c = Client()
    t.call(FG, ipc.request, "weather", 1, c.cb, 100)
    check(raises(ValueError, t.run, WK), "handler exception reaches the dispatcher")
    # The runtime would stop the worker for that. Its client hears PEER_GONE.
    t.stop(WK)
    t.run(FG)
    check([r[2] for r in c.results] == [ipc.PEER_GONE], "peer gone after a raising server")


def test_paused_client():
    fresh()
    s = Server(reply_now=False)
    t.call(WK, ipc.register, "weather", s.handler)
    c = Client()
    for i in range(ipc.OUTSTANDING):
        t.call(FG, ipc.request, "weather", i, c.cb, 100)
    t.run(WK)
    t.run(WK)
    t.run(WK)
    t.run(WK)
    for g in s.got[:3]:
        t.call(WK, ipc.reply, g[1], g[2] * 10)
    # The foreground does not run for a long time: endings wait in its
    # records and nothing else accumulates.
    for _ in range(20):
        t.advance(50)
        t.poll()
    check(t.held(FG) == (ipc.OUTSTANDING, ipc.OUTSTANDING, ipc.OUTSTANDING), "bounded while paused")
    check(t.call(FG, ipc.request, "weather", 9, c.cb) == ipc.LIMIT, "no more while full")
    check(t.run(FG) == ipc.OUTSTANDING, "all endings delivered on resume")
    statuses = sorted(r[2] for r in c.results)
    check(statuses == sorted([ipc.OK] * 3 + [ipc.TIMEOUT]), "statuses %r" % (statuses,))
    check(sorted(r[3] for r in c.results if r[2] == ipc.OK) == [0, 10, 20], "values")
    check(t.held(FG) == (0, 0, 0), "nothing held after resume")


def main():
    test_codec()
    test_round_trip()
    test_deferred_reply()
    test_errors_reported()
    test_register_rules()
    test_timeout()
    test_timeout_without_poll()
    test_int_range_guest_path()
    test_peer_gone_and_name_reuse()
    test_client_gone()
    test_cancel()
    test_handler_exceptions()
    test_paused_client()
    n, heap, keys, heap2 = heap_for_worst_case()
    st = t.stats()
    print("host_ipc_py: table %d bytes, limits msg %d nest %d outstanding %d queue %d" % (
        st["table_bytes"], ipc.MSG_MAX, ipc.NEST_MAX, ipc.OUTSTANDING, ipc.QUEUE_DEPTH))
    print("host_ipc_py: worst-case decode %d lists %d heap bytes, %d keys %d heap bytes (64-bit unix objects)" % (
        n, heap, keys, heap2))
    # Unix objects are twice the badge's size, so this bounds the badge too.
    check(heap <= 16 * 1024 and heap2 <= 16 * 1024, "worst-case decode within 16 KiB")
    if failures:
        print("host_ipc_py: %d failures" % len(failures))
        raise SystemExit(1)
    print("host_ipc_py: ok")


main()
