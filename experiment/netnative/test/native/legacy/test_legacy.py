# SPDX-License-Identifier: Apache-2.0
# N41: the native legacy facade (firmware/runtime/zeniba_net_legacy.c) on the
# unix port. _zlgtest plays the runtime and core 0; the service behind the
# facade is the Rust bridge over the real transfer.rs (N40) with a scripted
# network. The V1 oracle is the V1 service and facade modules themselves,
# loaded on the same port. Prints "case_<name>: ok" for each case and
# "legacy: ok" last. A failing case prints "FAIL <name>: <reason>" and exits.
import sys

import _zlgtest as zl
import time
import zeniba_net as v1
import zeniba_netapi as v1api

if sys.implementation._build != "zeniba-netlegacy":
    raise SystemExit("wrong port: " + sys.implementation._build)

FG, WK = 0, 1
GEN = {FG: 1, WK: 2}
EV_READABLE, EV_END = 0x4E01, 0x4E02
LINK_UP, LINK_JOINING, LINK_LOST = 2, 1, 3
HEAD = "https://fixture.test/"
CASE = ["start"]


class Fail(Exception):
    pass


def check(cond, what):
    if not cond:
        raise Fail("%s: %s" % (CASE[0], what))


def eq(a, b, what):
    if a != b:
        raise Fail("%s: %s: %r != %r" % (CASE[0], what, a, b))


def raises(exc, fn, text=None):
    try:
        fn()
    except exc as e:
        if text is not None and str(e) != text:
            raise Fail("%s: %s raised %r, expected %r" % (CASE[0], exc.__name__, str(e), text))
        return e
    except Exception as e:  # noqa: BLE001
        raise Fail("%s: raised %s %r, expected %s" % (CASE[0], type(e).__name__, str(e), exc.__name__))
    raise Fail("%s: no %s" % (CASE[0], exc.__name__))


def body(seed, n):
    x = seed
    out = bytearray(n)
    for i in range(n):
        x = (x * 1103515245 + 12345) & 0xFFFFFFFF
        out[i] = (x >> 16) & 0xFF
    return bytes(out)


def fnv(data):
    h = 0xCBF29CE484222325
    for b in data:
        h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


def response(data, length=True):
    if length:
        return b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nX-Fixture: Yes\r\n\r\n" % len(data) + data
    out = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
    i = 0
    while i < len(data):
        c = data[i : i + 300]
        out += b"%x\r\n" % len(c) + c + b"\r\n"
        i += len(c)
    return out + b"0\r\n\r\n"


class Guest:
    """One instance: its ctx, the events it was told about, and what its
    handlers saw."""

    def __init__(self, slot):
        self.slot, self.gen = slot, GEN[slot]
        self.ctx = zl.launch(slot, self.gen)
        self.events = []
        self.got = {}
        self.ends = {}
        self.calls = []

    def call(self, fn):
        return zl.call(self.slot, self.gen, lambda ctx: fn(zl.facade()))

    def on_event(self, ctx, kind, arg):
        net = zl.facade()
        self.events.append((kind, arg))
        if kind == EV_READABLE:
            self.drain(net, arg)
        elif kind == EV_END:
            tid, code = net.end_id(arg), net.end_code(arg)
            t = net.transfer(tid)
            self.ends.setdefault(tid, []).append((code, t.result() if t else None))

    def drain(self, net, tid):
        t = net.transfer(tid)
        if t is None:
            return
        buf = bytearray(256)
        while True:
            n = t.readinto(buf)
            if n == 0:
                return
            self.got[tid] = self.got.get(tid, b"") + bytes(buf[:n])

    def on_op(self, ctx, handle):
        self.calls.append(handle)

    def flush(self):
        return zl.deliver(self.slot, self.on_event) + zl.dispatch(self.slot)


def clean():
    zl.reset()
    return Guest(FG), Guest(WK)


def run(guests, until, link=LINK_UP, steps=4000, now=1000):
    for i in range(steps):
        zl.poll(link, now)
        for g in guests:
            g.flush()
        if until():
            return now
        now += 10
    raise Fail("%s: did not finish" % CASE[0])


# ---- directed cases ---------------------------------------------------------


def case_shape_and_ticks():
    fg, _ = clean()
    net = zl.facade()
    eq((net.EV_NET, net.EV_READABLE, net.EV_END, net.OK), (0x4E10, 0x4E01, 0x4E02, 0), "constants")
    for name in ("open", "transfer", "end_id", "end_code", "ticks_ms", "ticks_diff"):
        check(hasattr(net, name), "no " + name)
    # The V1 facade has the same public names, but for what native adds.
    v1names = set(n for n in dir(v1api.Facade) if not n.startswith("_"))
    check(v1names <= set(dir(net)), "missing V1 names: %r" % (v1names - set(dir(net))))
    a = time.ticks_ms()
    d = net.ticks_diff(net.ticks_ms(), a)
    check(0 <= d < 1000, "ticks_diff of two reads")
    x = 12345
    for _ in range(300):
        x = (x * 1103515245 + 12345) & 0x3FFFFFFF
        y = (x * 69069 + 1) & 0x3FFFFFFF
        eq(net.ticks_diff(x, y), time.ticks_diff(x, y), "ticks_diff")
    for arg in (0, 1, 0xFFFF, 0x10000, 0x4E020005, 0xFFFFFF, 0x7FFFFFFF, -1, 2**40 + 5):
        eq(net.end_id(arg), v1.end_id(arg), "end_id %d" % arg)
        eq(net.end_code(arg), v1.end_code(arg), "end_code %d" % arg)
        eq(net.end_id(v1._end_arg(arg & 0xFFFF, 14)), arg & 0xFFFF, "round trip id")
        eq(net.end_code(v1._end_arg(arg & 0xFFFF, 14)), 14, "round trip code")


def case_download_events():
    fg, _ = clean()
    data = body(7, 3000)
    zl.script(response(data), 700)
    t = fg.call(lambda net: net.open(HEAD + "a/b?c=1"))
    eq((t.id, t.owner, t.op, t.host, t.port, t.path), (1, (FG, 1), None, "fixture.test", 443, "/a/b?c=1"), "props")
    eq((t.phase, t.code, t.status, t.length, t.closed, t.ended), (0, -1, 0, -1, False, False), "new state")
    eq(t.result(), None, "no result yet")
    run([fg], lambda: t.ended and fg.ends)
    eq(fg.ends, {1: [(0, (0, 3000))]}, "exactly one end, ok, detail = body length")
    eq(fnv(fg.got[1]), fnv(data), "body digest")
    eq((t.status, t.length, t.received, t.delivered, t.available()), (200, 3000, 3000, 3000, 0), "counts")
    eq((t.header("Content-Length"), t.header("x-FIXTURE"), t.header("missing")), ("3000", "Yes", None), "headers")
    conn = zl.conn(0)
    eq(conn[0], 1, "one wire request")
    check(conn[4].startswith(b"GET /a/b?c=1 HTTP/1.1\r\nHost: fixture.test\r\n"), "request line %r" % conn[4])
    check(not any(k == EV_END for k, _ in fg.events[:-1]), "END only last")
    eq(sum(1 for k, _ in fg.events if k == EV_END), 1, "one END event")
    eq(zl.stats()[6:8], (zl.stats()[6], 0), "direct posts only, no signals")
    t.close()
    zl.poll(LINK_UP, 99999)
    eq(zl.held(), 0, "record freed after close")


def case_chunked_and_drain():
    fg, _ = clean()
    data = body(9, 2500)
    zl.script(response(data, length=False), 400)
    t = fg.call(lambda net: net.open(HEAD))
    # Nobody reads. The ring (1,024 bytes) fills and the transfer waits for
    # its owner: it cannot end, and the peer is not read further.
    for i in range(300):
        zl.poll(LINK_UP, 1000 + 10 * i)
    eq((t.ended, t.phase, t.available(), t.length), (False, 6, 1024, -1), "ring full, chunked")
    eq(t.received < 2500, True, "the rest stays in the peer")
    run([fg], lambda: fg.ends)
    eq(fg.ends[1], [(0, (0, 2500))], "ok only after the owner read every byte")
    eq(fnv(fg.got[1]), fnv(data), "digest")
    eq(t.delivered, 2500, "delivered")
    eq(sum(1 for k, _ in fg.events if k == EV_END), 1, "one END")


def case_direct_events_with_eight_entries():
    fg, wk = clean()
    handles = zl.fill(FG, 1, 8)
    eq(len(handles), 8, "fill")
    eq(zl.state(FG)[0], 8, "eight occupied operation entries")
    d1, d2 = body(1, 1500), body(2, 1800)
    zl.script(response(d1))
    zl.script(response(d2, length=False))
    t1 = fg.call(lambda net: net.open(HEAD + "one"))
    t2 = fg.call(lambda net: net.open(HEAD + "two"))
    eq((t1.op, t2.op), (None, None), "no operation entry")
    eq(zl.state(FG)[0], 8, "the table is unchanged by two opens")
    run([fg], lambda: len(fg.ends) == 2)
    eq((fg.ends[1][0][0], fg.ends[2][0][0]), (0, 0), "both ok")
    eq((fnv(fg.got[1]), fnv(fg.got[2])), (fnv(d1), fnv(d2)), "digests")
    eq(zl.state(FG)[0], 8, "still eight")
    s = zl.stats()
    eq((s[7], s[6] > 0), (0, True), "no zo_signal, only direct posts")
    # The optional path is the one that needs an entry, and says so.
    e = raises(Exception, lambda: fg.call(lambda net: net.open(HEAD, callback=fg.on_op)))
    eq((type(e).__name__, str(e)), ("NetError", "no free operation handle: too many operations"), "full table")
    eq(zl.stats()[2], 1, "op_refused")
    eq(zl.held(), 2, "no transfer created by the refused open")
    eq(zl.state(FG)[0], 8, "nothing leaked")


def case_callback_path():
    fg, wk = clean()
    data = body(3, 2200)
    zl.script(response(data))
    t = fg.call(lambda net: net.open(HEAD + "cb", callback=fg.on_op))
    check(t.op is not None and t.op > 0, "op handle")
    eq(zl.state(FG)[:2], (1, 1), "one entry, rooted")
    eq(t.owner, (FG, 1), "owner")
    buf = bytearray(512)
    total = b""
    now = 1000
    for i in range(3000):
        zl.poll(LINK_UP, now)
        n = zl.dispatch(FG)
        if n:
            while True:
                k = fg.call(lambda net: t.readinto(buf))
                if k == 0:
                    break
                total += bytes(buf[:k])
        if t.ended:
            break
        now += 10
    check(len(fg.calls) > 0 and all(h == t.op for h in fg.calls), "callbacks carry the handle")
    eq(fg.events, [], "no direct events on the callback path")
    eq(t.result(), (0, 2200), "result")
    eq(fnv(total), fnv(data), "digest")
    check(zl.stats()[7] > 0 and zl.stats()[6] == 0, "signals, no direct posts")
    fg.call(lambda net: t.close())
    eq(zl.state(FG)[:2], (0, 0), "close cancels the entry and clears the root")
    fg.call(lambda net: t.close())
    zl.poll(LINK_UP, 15000)
    eq(zl.held(), 0, "released")
    # Cancelled by the owner while the transfer runs: it ends silently.
    zl.script(response(body(4, 3000)), 100, 100)
    u = fg.call(lambda net: net.open(HEAD, callback=fg.on_op))
    zl.poll(LINK_UP, 20000)
    eq(zl.cancel(FG, 1, u.op), True, "owner cancels its handle")
    for i in range(400):
        zl.poll(LINK_UP, 20010 + 10 * i)
    eq(zl.held(), 0, "the first completion found the handle stale: ended silently and forgotten")
    eq(fg.events, [], "still no event")
    eq(u.result(), (15, 0), "the object reads as V1 stopped transfer")
    eq(zl.stats()[8] > 0, True, "a stale notification was counted")


def case_callback_open_failures():
    fg, _ = clean()
    raises(TypeError, lambda: fg.call(lambda net: net.open(HEAD, callback=5)))
    eq(zl.state(FG)[:2], (0, 0), "no entry for a bad callback")
    raises(ValueError, lambda: fg.call(lambda net: net.open("http://x/", callback=fg.on_op)), "only https:// URLs")
    eq(zl.state(FG)[:2], (0, 0), "bad URL: no entry")
    zl.fail_open(1)
    raises(MemoryError, lambda: fg.call(lambda net: net.open(HEAD, callback=fg.on_op)))
    eq(zl.state(FG)[:2], (0, 0), "service memory failure gives the entry back")
    eq(zl.stats()[3], 1, "op_released")
    # Filling the transfers: the refusal gives the entry back too.
    a = fg.call(lambda net: net.open(HEAD, callback=fg.on_op))
    b = fg.call(lambda net: net.open(HEAD, callback=fg.on_op))
    eq(zl.state(FG)[:2], (2, 2), "two entries")
    raises(Exception, lambda: fg.call(lambda net: net.open(HEAD, callback=fg.on_op)), "no free transfer handle")
    eq(zl.state(FG)[:2], (2, 2), "refused open leaves the entries as they were")
    eq(zl.stats()[1], 1, "refused")


def case_stopped_owner_without_a_post():
    fg, wk = clean()
    # Slow lookups: nothing readable, so no post will ever happen.
    zl.script(response(body(5, 1000)), 700, 100000)
    zl.script(response(body(6, 1000)), 700, 100000)
    a = fg.call(lambda net: net.open(HEAD + "a"))
    b = wk.call(lambda net: net.open(HEAD + "b"))
    for i in range(20):
        zl.poll(LINK_UP, 1000 + 10 * i)
    eq(zl.held(), 2, "both running")
    eq(zl.state(FG)[2], 0, "nothing queued for the owner")
    zl.stop(FG)
    eq(zl.held(), 1, "the stopped owner's transfer is gone at once, with no poll and no post")
    eq(zl.conn(0)[2] + zl.conn(1)[2], 1, "its lookup was cancelled once")
    eq(zl.pending(FG), [], "silent")
    check(b.ended is False and b.phase == 2, "the other owner is untouched")
    eq((a.result(), a.ended, a.phase), ((15, 0), True, 8), "the object reads as V1's stopped transfer")
    eq(zl.call(None, 0, lambda ctx: a.readinto(bytearray(4))), 0, "a forgotten transfer has nothing to read")
    # Without the notice only a failed post would find out. That is the
    # control that shows why the notice exists.
    zl.reset()
    fg, wk = Guest(FG), Guest(WK)
    zl.script(response(body(5, 1000)), 700, 100000)
    c = fg.call(lambda net: net.open(HEAD + "c"))
    for i in range(5):
        zl.poll(LINK_UP, 1000 + 10 * i)
    zl.stop(FG, False)
    for i in range(50):
        zl.poll(LINK_UP, 2000 + 10 * i)
    eq(zl.held(), 1, "no notice: the transfer is still held")
    zl.shutdown()
    eq(zl.held(), 0, "shutdown ends everything")
    eq(c.result(), (16, 0), "code 16")


def case_stale_post_ends_silently():
    fg, _ = clean()
    zl.script(response(body(7, 4000)), 100)
    t = fg.call(lambda net: net.open(HEAD))
    # The owner stops with nobody telling the facade: only a post that finds
    # the owner stale can end the transfer. It does, silently.
    zl.stop(FG, False)
    eq(zl.held(), 1, "still held")
    for i in range(40):
        zl.poll(LINK_UP, 1000 + 10 * i)
    eq(zl.held(), 0, "the first post found the owner stale and ended the transfer")
    eq(t.result(), (15, 0), "stopped")
    eq(zl.pending(FG), [], "no event")


def case_full_queue_retries():
    fg, _ = clean()
    data = body(8, 900)
    zl.script(response(data), 900)
    t = fg.call(lambda net: net.open(HEAD))
    zl.limit(FG, 0)
    for i in range(50):
        zl.poll(LINK_UP, 1000 + 10 * i)
    eq(zl.state(FG)[3] > 0, True, "posts were refused as full")
    eq((t.ended, fg.events), (False, []), "nothing delivered, nothing lost")
    zl.limit(FG, 8)
    run([fg], lambda: fg.ends)
    eq(sum(1 for k, _ in fg.events if k == EV_END), 1, "END exactly once")
    eq(fnv(fg.got[1]), fnv(data), "digest")


def case_link_loss_and_errors():
    fg, _ = clean()
    zl.script(response(body(1, 3000)), 200)
    t = fg.call(lambda net: net.open(HEAD))
    for i in range(12):
        zl.poll(LINK_UP, 1000 + 10 * i)
    zl.poll(LINK_LOST, 1200)
    fg.flush()
    eq(fg.ends[1][0][0], 2, "link")
    eq(t.result(), (2, 3), "link detail is V1's number")
    fg.call(lambda net: t.close())
    zl.poll(LINK_UP, 1300)
    zl.script(b"HTTP/1.1 404 Nope\r\nContent-Length: 0\r\n\r\n")
    u = fg.call(lambda net: net.open(HEAD + "404"))
    run([fg], lambda: 2 in fg.ends)
    eq((u.result(), u.status), ((11, 404), 404), "http")
    fg.call(lambda net: u.close())
    zl.poll(LINK_UP, 6000)
    zl.year(2000)
    w = fg.call(lambda net: net.open(HEAD + "clock"))
    zl.poll(LINK_UP, 7000)
    fg.flush()
    eq(w.result(), (1, 2000), "clock")
    eq(zl.conn(zl.index_of(w.id))[0], 0, "nothing sent")


def case_close_semantics():
    fg, wk = clean()
    zl.script(response(body(2, 3000)), 200)
    t = fg.call(lambda net: net.open(HEAD))
    for i in range(10):
        zl.poll(LINK_UP, 1000 + 10 * i)
    fg.call(lambda net: t.close())
    eq(t.closed, True, "closed")
    eq(fg.call(lambda net: net.transfer(1)), None, "a closed transfer is not found")
    raises(Exception, lambda: fg.call(lambda net: t.readinto(bytearray(8))), "closed")
    fg.call(lambda net: t.close())
    zl.poll(LINK_UP, 2000)
    eq(zl.held(), 0, "released at the next poll")
    check(all(k != EV_END for k, _ in zl.pending(FG)), "no END for the owner's own close")
    eq(t.result(), (14, 0), "cancelled")
    eq(zl.conn(0)[1], 1, "stream closed once")


def case_owner_rules():
    fg, wk = clean()
    zl.script(response(body(3, 100)))
    t = fg.call(lambda net: net.open(HEAD))
    raises(Exception, lambda: wk.call(lambda net: t.readinto(bytearray(8))), "not the owner")
    raises(Exception, lambda: wk.call(lambda net: t.close()), "not the owner")
    eq(wk.call(lambda net: net.transfer(1)), None, "another owner cannot find it")
    eq(zl.call(None, 0, lambda ctx: t.readinto(bytearray(8))), 0, "system code may read")
    raises(ValueError, lambda: zl.call(None, 0, lambda ctx: zl.facade().open(HEAD)), "system code must name an owner")
    eq(zl.call(None, 0, lambda ctx: zl.facade().transfer(1)) is t, True, "system code finds any owner's transfer, as in V1")
    zl.unbind()
    raises(Exception, lambda: fg.call(lambda net: net.open(HEAD)), "no network service")


def case_limits_and_ids():
    fg, wk = clean()
    ts = [fg.call(lambda net: net.open(HEAD + str(i))) for i in range(2)]
    eq([t.id for t in ts], [1, 2], "ids")
    for who in (fg, wk):
        raises(Exception, lambda: who.call(lambda net: net.open(HEAD)), "no free transfer handle")
    eq(zl.stats()[1], 2, "refused counted")
    eq(fg.call(lambda net: net.transfer(2)) is ts[1], True, "transfer(id) is the object open returned")
    eq(fg.call(lambda net: net.transfer(3)), None, "unknown id")
    eq(fg.call(lambda net: net.transfer(70000)), None, "out of range id")
    eq(fg.call(lambda net: net.transfer("1")), None, "not an id")
    # A closed transfer still counts until the service released it.
    fg.call(lambda net: ts[0].close())
    raises(Exception, lambda: wk.call(lambda net: net.open(HEAD)), "no free transfer handle")
    zl.poll(LINK_JOINING, 2000)
    u = wk.call(lambda net: net.open(HEAD + "w"))
    eq(u.id, 3, "the next id")
    eq(u.owner, (WK, 2), "owner")


def case_readinto_shapes():
    fg, _ = clean()
    data = body(11, 600)
    zl.script(response(data), 600)
    t = fg.call(lambda net: net.open(HEAD))
    for i in range(30):
        zl.poll(LINK_UP, 1000 + 10 * i)
    fg.events[:] = []
    eq(fg.call(lambda net: t.readinto(bytearray(0))), 0, "empty buffer")
    big = bytearray(1024)
    n = fg.call(lambda net: t.readinto(memoryview(big)[10:70]))
    eq((n, bytes(big[10:70]) == data[:60], big[:10] == bytes(10)), (60, True, True), "memoryview slice")
    raises(TypeError, lambda: fg.call(lambda net: t.readinto(b"xxxx")))
    raises(TypeError, lambda: fg.call(lambda net: t.readinto("xxxx")))
    rest = fg.call(lambda net: t.readinto(big))
    eq(rest, len(data) - 60, "the rest")
    eq(fg.call(lambda net: t.readinto(big)), 0, "empty reads give zero")
    eq(t.delivered, 600, "delivered")


def case_object_failure_rolls_back():
    fg, _ = clean()
    zl.fail_str(1)
    raises(MemoryError, lambda: fg.call(lambda net: net.open(HEAD)))
    eq(zl.stats()[4], 1, "rolled back")
    zl.poll(LINK_JOINING, 1000)
    eq(zl.held(), 0, "the half made transfer ended silently")
    zl.fail_str(2)
    raises(MemoryError, lambda: fg.call(lambda net: net.open(HEAD, callback=fg.on_op)))
    eq(zl.state(FG)[:2], (0, 0), "the entry went back")
    zl.poll(LINK_JOINING, 1010)
    eq(zl.held(), 0, "and the transfer")
    t = fg.call(lambda net: net.open(HEAD))
    eq(t.id > 0, True, "works after")


def case_properties_are_read_only():
    fg, _ = clean()
    t = fg.call(lambda net: net.open(HEAD))
    for name in ("id", "phase", "closed", "host"):
        raises(AttributeError, lambda: setattr(t, name, 1))
    raises(AttributeError, lambda: t.nonesuch)


def case_shutdown_codes():
    fg, wk = clean()
    zl.script(response(body(1, 500)), 50)
    a = fg.call(lambda net: net.open(HEAD))
    for i in range(5):
        zl.poll(LINK_UP, 1000 + 10 * i)
    zl.shutdown()
    eq(zl.held(), 0, "ended at once")
    check(all(k != EV_END for k, _ in zl.pending(FG)), "no END")
    eq(a.result(), (16, 0), "shutdown code")


# ---- the differential against V1 ------------------------------------------


class Lock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class V1Port:
    def __init__(self):
        self.t = 1000

    def ticks_ms(self):
        return self.t

    def ticks_us(self):
        return self.t * 1000

    @staticmethod
    def ticks_diff(a, b):
        return time.ticks_diff(a, b)

    def allocate_lock(self):
        return Lock()


class V1Sv:
    def __init__(self):
        self.cur = None

    def current(self):
        return self.cur

    def listen(self, cb):
        raise RuntimeError("too many operations")

    def cancel(self, h):
        return False

    def occupant(self, slot):
        return None


URLS = [
    "https://a.example/x",
    "https://A.Example:8443/p?q=1#f",
    "https://h",
    "https://h:1/",
    "https://h:65535/",
    "https://h:0/",
    "https://h:65536/",
    "https://h:x/",
    "https://h:+5/",
    "https://h: 5/",
    "https://h:005/",
    "https://h:/",
    "http://h/",
    "HTTPS://h/",
    "https://[::1]/",
    "https://h/ a",
    "https://h/\x7f",
    "https://h/\xe9",
    "https://h_x/",
    "https://-/",
    "https://../",
    "https:///",
    "https://",
    "",
    "https://" + "a" * 247 + "/",
    "https://h/" + "p" * 246,
    "https://h/" + "p" * 247,
    "https://h/" + "p" * 300,
    None,
    b"https://h/",
    5,
]
NUMS = [60000, 15000, 1, 0, -1, 2, 600000, 600001, 2**31 - 1, 2**31, -(2**31), -(2**31) - 1, 2**40, -(2**40), 2**64, -(2**70), True, 15001]


def outcome(fn):
    try:
        return ("ok", norm(fn()))
    except TypeError:
        return ("TypeError",)
    except Exception as e:  # noqa: BLE001
        return (type(e).__name__, str(e))


def norm(v):
    if hasattr(v, "id") and hasattr(v, "readinto"):
        return ("T", v.id)
    return v


def props(t):
    return (
        t.id, t.owner, t.op, t.host, t.port, t.path, t.check_clock, t.deadline_ms, t.idle_ms,
        t.phase, t.code, t.detail, t.status, t.length, t.received, t.delivered, t.closed, t.ended,
        t.available(), t.result(), t.header("content-length"),
    )


class V1Side:
    name = "v1"

    def __init__(self):
        self.port = V1Port()
        self.sv = V1Sv()
        self.svc = v1.Service(self.port, self.sv)
        self.net = v1api.Facade(self.svc)
        self.ts = []
        self.dead = set()

    def as_owner(self, who, fn):
        self.sv.cur = None if who is None else (who, GEN[who])
        try:
            return fn(self.net)
        finally:
            self.sv.cur = None

    def stop(self, who):
        self.svc.instance_stopped(who, GEN[who])
        self.dead.add(who)


class NativeSide:
    name = "native"

    def __init__(self):
        zl.reset()
        self.guests = {FG: Guest(FG), WK: Guest(WK)}
        self.ts = []
        self.dead = set()

    def as_owner(self, who, fn):
        if who is None:
            return zl.call(None, 0, lambda ctx: fn(zl.facade()))
        return zl.call(who, GEN[who], lambda ctx: fn(zl.facade()))

    def stop(self, who):
        zl.stop(who)
        self.dead.add(who)


def rnd(seed):
    x = [seed]

    def r(n):
        x[0] = (x[0] * 1103515245 + 12345) & 0x7FFFFFFF
        return (x[0] >> 8) % n

    return r


def diff_arguments():
    """open() accepts and refuses the same URLs and numbers, with the same
    text, in the same order."""
    count = 0
    mism = 0
    for url in URLS:
        for dl in (60000, 1, 0, 600000, 600001, 2**31, -(2**40), 2**64, -(2**70), True):
            for idle in (15000, 1, 0, 60000, 60001, 2**40, 2**64, -1):
                a, b = V1Side(), NativeSide()
                ra = outcome(lambda: a.as_owner(FG, lambda n: n.open(url, dl, idle)))
                rb = outcome(lambda: b.as_owner(FG, lambda n: n.open(url, dl, idle)))
                count += 1
                if ra != rb:
                    mism += 1
                    print("DIFF open", repr(url)[:40], dl, idle, ra, rb)
    return count, mism


def act(s, label, caller):
    kind = label[0]
    if kind == "readinto":
        _, who, i, size = label
        t = held(s, i)
        if t is None:
            return ("none",)
        buf = bytearray(size)
        return outcome(lambda: s.as_owner(caller, lambda n: t.readinto(buf)))
    if kind == "close":
        t = held(s, label[2])
        return ("none",) if t is None else outcome(lambda: s.as_owner(caller, lambda n: t.close()))
    if kind == "props":
        t = held(s, label[2])
        return ("none",) if t is None else outcome(lambda: props(t))
    if kind == "header":
        t = held(s, label[2])
        return ("none",) if t is None else outcome(lambda: t.header(label[3]))
    raise Fail("label " + kind)


def held(s, i):
    return s.ts[i] if i < len(s.ts) else None


def case_differential_arguments():
    n, m = diff_arguments()
    eq(m, 0, "argument differences")
    print("note differential arguments: %d open calls compared with V1, %d differences" % (n, m))


def diff_sequences(seeds):
    """Random call sequences, the same on V1 and native: every result, value
    or exception, must be equal."""
    ops = mism = 0
    for seed in range(seeds):
        r = rnd(seed + 1)
        sides = [V1Side(), NativeSide()]
        for step in range(28):
            kind = r(12)
            who = (FG, WK, None)[r(3)]
            labels = []
            if kind <= 3:
                url = URLS[r(8)] if r(4) else URLS[r(len(URLS))]
                dl, idle = NUMS[r(4)], NUMS[r(3) + 1]
                label = ("open", who, url, dl, idle)
            elif kind == 4:
                label = ("transfer", who, r(6))
            elif kind <= 6:
                label = ("readinto", who, r(4), (0, 1, 7, 64)[r(4)])
            elif kind == 7:
                label = ("close", who, r(4))
            elif kind == 8:
                label = ("props", who, r(4))
            elif kind == 9:
                label = ("header", who, r(4), ("Content-Length", "x", 5, None)[r(4)])
            elif kind == 10:
                label = ("stop", who)
            else:
                label = ("end", who, r(1 << 30) * (r(3) + 1))
            results = []
            for s in sides:
                caller = None if who in s.dead else who
                k = label[0]
                if k == "stop":
                    if who is not None and who not in s.dead:
                        s.stop(who)
                    results.append(("stopped",))
                elif k == "open":
                    res = outcome(lambda: s.as_owner(caller, lambda n: n.open(label[2], label[3], label[4])))
                    if res[0] == "ok":
                        # Keep the object itself: outcome() reduced it.
                        s.ts.append(s.as_owner(caller, lambda n: n.transfer(res[1][1])) if caller is not None else None)
                        if s.ts[-1] is None:
                            s.ts.pop()
                            s.ts.append(find_any(s, res[1][1]))
                    results.append(res)
                elif k == "transfer":
                    results.append(outcome(lambda: s.as_owner(caller, lambda n: n.transfer(label[2]))))
                elif k == "end":
                    results.append(outcome(lambda: s.as_owner(caller, lambda n: (n.end_id(label[2]), n.end_code(label[2])))))
                else:
                    results.append(act(s, label, caller))
            ops += 1
            if results[0] != results[1]:
                mism += 1
                print("DIFF", seed, step, label, results)
                break
    return ops, mism


def find_any(s, tid):
    if s.name == "v1":
        for t in s.svc._transfers:
            if t.id == tid:
                return t
        return None
    for g in (FG, WK):
        t = s.as_owner(g, lambda n: n.transfer(tid))
        if t is not None:
            return t
    return None


def case_differential_sequences():
    ops, m = diff_sequences(400)
    eq(m, 0, "sequence differences")
    print("note differential sequences: 400 sequences, %d calls compared with V1, %d differences" % (ops, m))


CASES = [
    "shape_and_ticks",
    "download_events",
    "chunked_and_drain",
    "direct_events_with_eight_entries",
    "callback_path",
    "callback_open_failures",
    "stopped_owner_without_a_post",
    "stale_post_ends_silently",
    "full_queue_retries",
    "link_loss_and_errors",
    "close_semantics",
    "owner_rules",
    "limits_and_ids",
    "readinto_shapes",
    "object_failure_rolls_back",
    "properties_are_read_only",
    "shutdown_codes",
    "differential_arguments",
    "differential_sequences",
]

only = sys.argv[1:] if len(sys.argv) > 1 else []
for name in CASES:
    if only and name not in only:
        continue
    CASE[0] = name
    try:
        globals()["case_" + name]()
    except Exception as e:  # noqa: BLE001 - a case that raises has failed
        print("FAIL %s" % name)
        print(e if isinstance(e, Fail) else "%s: %r" % (type(e).__name__, e))
        raise SystemExit(1)
    print("case_%s: ok" % name)
print("legacy: ok")
