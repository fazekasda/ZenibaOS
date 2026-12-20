# SPDX-License-Identifier: Apache-2.0
# N76: the mDNS / DNS-SD discovery binding (firmware/runtime/znet_discovery.c)
# with the real N74 mdns_publish.c and N75 mdns_browse.c over the pinned lwIP
# core, IGMP, the real mDNS responder and search code, driven through the
# unix port harness _zdtest. Prints "case_<name>: ok" for each case and
# "discovery: ok" last.
import gc
import sys

import _zdtest as zt

import znet

if sys.implementation._build != "zeniba-netdiscovery":
    raise SystemExit("wrong port: " + sys.implementation._build)

# Host errno numbers (Linux).
EIO, EBADF, ENOMEM, ENODEV, EINVAL, EBUSY = 5, 9, 12, 19, 22, 16

# zt.stats() indices (znd_stats_t).
S_ADV, S_WITHDRAWN, S_RENAMES, S_FAILED, S_BROWSES = 0, 1, 2, 3, 4
S_CANCELLED, S_INVALIDATED, S_ENT_ADDED, S_ENT_CHANGED, S_ENT_REMOVED = 5, 6, 7, 8, 9
S_UNTRACKED, S_DATA_DROPPED, S_REQUEUED, S_LATE = 10, 11, 12, 13

DESIGN_PORT = 8080
DEFAULT_HOST = "zeniba-test"

CASE = ["start"]


class Fail(Exception):
    pass


def check(cond, what):
    if not cond:
        raise Fail("%s: %s" % (CASE[0], what))


def eq(a, b, what):
    if a != b:
        raise Fail("%s: %s: %r != %r" % (CASE[0], what, a, b))


def raises_errno(code, fn, *args):
    try:
        fn(*args)
    except OSError as e:
        if e.args[0] != code:
            raise Fail("%s: errno %r instead of %d" % (CASE[0], e.args[0], code))
        return
    except Exception as e:  # noqa: BLE001
        raise Fail("%s: %r instead of OSError(%d)" % (CASE[0], e, code))
    raise Fail("%s: no OSError(%d)" % (CASE[0], code))


def raises_value(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except ValueError:
        return
    except Exception as e:  # noqa: BLE001
        raise Fail("%s: %r instead of ValueError" % (CASE[0], e))
    raise Fail("%s: no ValueError" % CASE[0])


def raises_type(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except TypeError:
        return
    except Exception as e:  # noqa: BLE001
        raise Fail("%s: %r instead of TypeError" % (CASE[0], e))
    raise Fail("%s: no TypeError" % CASE[0])


def scrub():
    def deep(n):
        pad = [0] * 8
        if n:
            return deep(n - 1) + len(pad)
        return 0

    deep(40)


def fresh(bound=True):
    scrub()
    gc.collect()
    zt.reset(bound)


class Owner:
    def __init__(self, slot=0, gen=1):
        self.slot = slot
        self.gen = gen
        self.ctx = zt.launch(slot, gen)
        self.h = None
        self.seen = []

    def run(self, fn):
        return zt.call(self.slot, self.gen, lambda ctx: fn())

    def run_core(self, core, fn):
        return zt.call_core(self.slot, self.gen, core, lambda ctx: fn())

    def watch(self, handler=None):
        def cb(ctx, handle):
            for e in znet.events(handle):
                self.seen.append(e)
                if handler is not None:
                    handler(e)

        self.h = self.run(lambda: znet.watch(cb))
        return self.h

    def dispatch(self):
        return zt.dispatch(self.slot)

    def events(self, limit=8):
        return self.run(lambda: znet.events(self.h, limit))

    def drain(self, limit=8):
        out = []
        for _ in range(20):
            batch = self.events(limit)
            out.extend(batch)
            if len(batch) < limit:
                break
        return out

    def listen(self, port=DESIGN_PORT, clients=4):
        return self.run(lambda: znet.http_listen(port=port, clients=clients))


# ---- DNS / mDNS helpers -----------------------------------------------------


def u16(v):
    return bytes([(v >> 8) & 0xff, v & 0xff])


def u32(v):
    return bytes([(v >> 24) & 0xff, (v >> 16) & 0xff, (v >> 8) & 0xff, v & 0xff])


def be16(b, o):
    return (b[o] << 8) | b[o + 1]


def be32(b, o):
    return (b[o] << 24) | (b[o + 1] << 16) | (b[o + 2] << 8) | b[o + 3]


def enc_name(dotted):
    out = bytearray()
    for label in dotted.rstrip(".").split("."):
        b = label.encode()
        out.append(len(b))
        out += b
    out.append(0)
    return bytes(out)


def txt_wire(items):
    out = bytearray()
    for it in items:
        out.append(len(it))
        out += it
    return bytes(out)


def ptr_rdata(instance, service="_http"):
    return enc_name(instance + "." + service + "._tcp.local")


def srv_rdata(port, host="badge"):
    return u16(0) + u16(0) + u16(port) + enc_name(host + ".local")


def a_rdata(ip="10.0.0.1"):
    return bytes(int(x) for x in ip.split("."))


def build_response(records):
    # records: (name, rtype, ttl, rdata)
    out = bytearray()
    out += u16(0) + u16(0x8400) + u16(0) + u16(len(records)) + u16(0) + u16(0)
    for name, rtype, ttl, rdata in records:
        out += enc_name(name) + u16(rtype) + u16(0x8001) + u32(ttl) + u16(len(rdata)) + rdata
    return bytes(out)


def read_name(data, off):
    labels = []
    jumped = False
    end = off
    hops = 0
    while True:
        l = data[off]
        if l == 0:
            off += 1
            if not jumped:
                end = off
            break
        if (l & 0xC0) == 0xC0:
            ptr = ((l & 0x3F) << 8) | data[off + 1]
            if not jumped:
                end = off + 2
            jumped = True
            off = ptr
            hops += 1
            if hops > 32:
                raise Fail("%s: name pointer loop" % CASE[0])
            continue
        labels.append(bytes(data[off + 1 : off + 1 + l]).decode())
        off += 1 + l
    return ".".join(labels), end


def parse_mdns(pkt):
    if len(pkt) < 12:
        return [], []
    qd = be16(pkt, 4)
    an = be16(pkt, 6)
    ns = be16(pkt, 8)
    ar = be16(pkt, 10)
    off = 12
    questions = []
    records = []
    for _ in range(qd):
        name, off = read_name(pkt, off)
        qtype = be16(pkt, off)
        off += 4
        questions.append((name.lower(), qtype))
    for _ in range(an + ns + ar):
        name, off = read_name(pkt, off)
        rtype = be16(pkt, off)
        ttl = be32(pkt, off + 4)
        rdlen = be16(pkt, off + 8)
        rdstart = off + 10
        rdata = bytes(pkt[rdstart : rdstart + rdlen])
        off = rdstart + rdlen
        records.append((name.lower(), rtype, ttl & 0x7FFFFFFF, rdata, rdstart, pkt))
    return questions, records


def all_records(payloads):
    recs = []
    for p in payloads:
        _, r = parse_mdns(p)
        recs.extend(r)
    return recs


def rr_target(rec):
    name, rtype, ttl, rdata, rdstart, pkt = rec
    if rtype == 12:
        target, _ = read_name(pkt, rdstart)
        return target.lower()
    if rtype == 33:
        target, _ = read_name(pkt, rdstart + 6)
        return target.lower()
    return None


def find_ptrs(recs, service="_http._tcp.local"):
    return [rr_target(r) for r in recs if r[0] == service.lower() and r[1] == 12]


def find_srv(recs, fqdn):
    for r in recs:
        if r[0] == fqdn.lower() and r[1] == 33:
            return (be16(r[3], 4), rr_target(r))
    return None


def find_txt(recs, fqdn):
    for r in recs:
        if r[0] == fqdn.lower() and r[1] == 16:
            return r[3]
    return None


def find_a(recs, fqdn):
    for r in recs:
        if r[0] == fqdn.lower() and r[1] == 1 and len(r[3]) == 4:
            return ".".join(str(b) for b in r[3])
    return None


def ask_ptr(service="_http._tcp.local"):
    """Sends a PTR query from the peer and returns all records of the answers."""
    return all_records(zt.query(service, 12))


def ask_type(fqdn, qtype):
    return all_records(zt.query(fqdn, qtype))


def seed_records(instance="demo", port=8080, host="badge", addr="10.0.0.1",
                 txt=(b"path=/", b"v=1"), ttl=120, service="_http", extra=()):
    recs = [
        (service + "._tcp.local", 12, ttl, ptr_rdata(instance, service)),
        (instance + "." + service + "._tcp.local", 33, ttl, srv_rdata(port, host)),
        (instance + "." + service + "._tcp.local", 16, ttl, txt_wire(txt)),
        (host + ".local", 1, ttl, a_rdata(addr)),
    ]
    recs.extend(extra)
    return build_response(recs)


def goodbye_response(instance="demo", service="_http"):
    return build_response(
        [(service + "._tcp.local", 12, 0, ptr_rdata(instance, service))]
    )


def events_of(evs, kind):
    return [e for e in evs if e.kind == kind]


def stats():
    return zt.stats()


# ---- cases -----------------------------------------------------------------


def case_silent_until_asked():
    fresh()
    zt.advance(4000)
    recs = ask_ptr()
    eq(find_ptrs(recs), [], "nothing advertises _http")
    # Only the port's own host name is known to the responder.
    recs = ask_type(DEFAULT_HOST + ".local", 1)
    check(any(r[0] == DEFAULT_HOST + ".local" and r[1] == 1 for r in recs),
          "the responder answers its own host name")
    eq(stats()[S_ADV], 0, "no advertisement was published")
    eq(zt.timeouts() >= 0, True, "timeouts readable")


def case_advertise_example():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    server = owner.listen(DESIGN_PORT, 4)
    eq(owner.run(lambda: server.advertise("Tufty", "_http._tcp",
                                          txt={"path": "/", "v": "1"})), None, "advertise returns None")
    # Core 0 ran the publication inline; probing and announcing take 3 s.
    zt.advance(4000)
    recs = ask_ptr()
    eq(find_ptrs(recs), ["tufty._http._tcp.local"], "PTR announces Tufty")
    fqdn = "Tufty._http._tcp.local"
    srv = find_srv(recs, fqdn)
    check(srv is not None, "SRV record present: %r" % (recs,))
    eq(srv[0], DESIGN_PORT, "SRV port is the server port")
    eq(srv[1], DEFAULT_HOST + ".local", "SRV target is the host name")
    txt = find_txt(recs, fqdn)
    check(txt is not None, "TXT record present")
    check(b"\x06path=/" in txt and b"\x03v=1" in txt, "TXT items announced: %r" % (txt,))
    recs_a = ask_type(DEFAULT_HOST + ".local", 1)
    eq(find_a(recs_a, DEFAULT_HOST + ".local"), "10.0.0.1", "A record announced")
    evs = owner.drain()
    adv = events_of(evs, znet.ADVERTISED)
    check(len(adv) == 1, "one ADVERTISED event: %r" % (evs,))
    eq(adv[0].value, "Tufty", "ADVERTISED carries the name")
    eq(adv[0].error, 0, "ADVERTISED error 0")
    check(adv[0].source is server, "ADVERTISED source is the Server")
    eq(stats()[S_ADV], 1, "advertise counted")
    owner.run(lambda: server.withdraw())
    zt.advance(10)


def case_collision_rename_surfaced():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    server = owner.listen(DESIGN_PORT, 4)
    owner.run(lambda: server.advertise("Tufty", "_http._tcp"))
    zt.advance(300)
    # A peer answers the probing instance name: lwIP reports a conflict and
    # N74 renames the instance to Tufty-2.
    zt.conflict("Tufty._http._tcp.local")
    zt.step()
    evs = owner.drain()
    ren = events_of(evs, znet.RENAMED)
    check(len(ren) == 1, "a RENAMED event: %r" % (evs,))
    eq(ren[0].value, "Tufty-2", "RENAMED carries the new name")
    check(ren[0].source is server, "RENAMED source is the Server")
    eq(stats()[S_RENAMES], 1, "rename counted")
    zt.advance(4000)
    recs = ask_ptr()
    eq(find_ptrs(recs), ["tufty-2._http._tcp.local"], "PTR announces the renamed instance")
    check(find_srv(recs, "Tufty-2._http._tcp.local") is not None, "SRV under the new name")
    adv = events_of(owner.drain(), znet.ADVERTISED)
    check(len(adv) == 1 and adv[0].value == "Tufty-2", "ADVERTISED after the rename")
    owner.run(lambda: server.withdraw())
    zt.advance(10)


def case_collision_exhaust_and_reregister():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    server = owner.listen(DESIGN_PORT, 4)
    owner.run(lambda: server.advertise("Tufty", "_http._tcp"))
    name = "Tufty"
    for i in range(9):
        zt.advance(300)
        zt.conflict(name + "._http._tcp.local")
        zt.step()
        name = "Tufty-%d" % (i + 2)
    evs = owner.drain()
    failed = events_of(evs, znet.ADVERTISE_FAILED)
    check(len(failed) == 1, "one ADVERTISE_FAILED event: %r" % (evs,))
    eq(failed[0].value, "Tufty-9", "failure names the last name tried")
    eq(failed[0].error, 0, "collision exhaustion has error 0")
    eq(stats()[S_FAILED], 1, "failure counted")
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), [], "nothing announced after the failure")
    # Re-registration after the failure works.
    check(owner.run(lambda: server.advertise("Tufty", "_http._tcp")) is None, "re-advertise")
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "re-registered service announced")
    owner.run(lambda: server.withdraw())
    zt.advance(10)


def case_advertise_arguments():
    fresh()
    owner = Owner(0, 1)
    server = owner.listen(DESIGN_PORT, 4)
    raises_value(owner.run, lambda: server.advertise("", "_http._tcp"))
    raises_value(owner.run, lambda: server.advertise("a.b", "_http._tcp"))
    raises_value(owner.run, lambda: server.advertise(" Tufty", "_http._tcp"))
    raises_value(owner.run, lambda: server.advertise("x" * 61, "_http._tcp"))
    raises_type(owner.run, lambda: server.advertise(5, "_http._tcp"))
    raises_value(owner.run, lambda: server.advertise("Tufty", "http"))
    raises_value(owner.run, lambda: server.advertise("Tufty", "_http._udp"))
    raises_value(owner.run, lambda: server.advertise("Tufty", "_Http"))
    raises_value(owner.run, lambda: server.advertise("Tufty", "_a" * 9))
    raises_type(owner.run, lambda: server.advertise("Tufty", 5))
    raises_value(owner.run, lambda: server.advertise("Tufty", "_http._tcp", txt={"k": "v", "K": "x"}))
    raises_value(owner.run, lambda: server.advertise("Tufty", "_http._tcp", txt={"a=b": "c"}))
    raises_value(owner.run, lambda: server.advertise("Tufty", "_http._tcp", txt={"toolongkey": "v"}))
    raises_value(owner.run, lambda: server.advertise("Tufty", "_http._tcp", txt=("a=1", "b=2", "c=3", "d=4", "e=5")))
    raises_value(owner.run, lambda: server.advertise("Tufty", "_http._tcp", txt=("x" * 64,)))
    raises_value(owner.run, lambda: server.advertise("Tufty", "_http._tcp", txt=("a" * 10 + "=1",)))
    raises_value(owner.run, lambda: server.advertise("Tufty", "_http._tcp", txt=("v=\x01",)))
    raises_type(owner.run, lambda: server.advertise("Tufty", "_http._tcp", txt=123))
    eq(stats()[S_ADV], 0, "no invalid call advertised")
    # Raw wire-form TXT and a bare key item are accepted.
    check(owner.run(lambda: server.advertise("Tufty", "_http", txt=xt_payload())) is None, "raw wire TXT")
    zt.advance(4000)
    check(find_txt(ask_ptr(), "Tufty._http._tcp.local") is not None, "TXT of the raw call")
    owner.run(lambda: server.withdraw())
    zt.advance(10)


def xt_payload():
    return txt_wire((b"path=/t", b"flag"))


def case_no_live_listener():
    fresh()
    owner = Owner(0, 1)
    server = owner.listen(DESIGN_PORT, 4)
    eq(zt.listener_state(DESIGN_PORT), 1, "listener open")
    zt.listener_kill(DESIGN_PORT)
    raises_errno(EBADF, owner.run, lambda: server.advertise("Tufty", "_http._tcp"))
    eq(stats()[S_ADV], 0, "refused advertise did not publish")
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), [], "nothing announced")
    # No discovery port bound: ENODEV.
    fresh(bound=False)
    eq(stats()[S_ADV], 0, "stats reset")


def case_listener_lost_withdraws():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    server = owner.listen(DESIGN_PORT, 4)
    owner.run(lambda: server.advertise("Tufty", "_http._tcp"))
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "announced first")
    zt.listener_kill(DESIGN_PORT)
    zt.step()
    evs = owner.drain()
    wd = events_of(evs, znet.WITHDRAWN)
    check(len(wd) == 1, "listener loss withdraws: %r" % (evs,))
    eq(wd[0].value, "Tufty", "WITHDRAWN names the instance")
    eq(stats()[S_WITHDRAWN], 1, "withdrawn counted")
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), [], "gone from the responder")
    # A fresh server on another port can advertise again.
    server2 = owner.listen(8081, 4)
    check(owner.run(lambda: server2.advertise("Tufty", "_http._tcp")) is None, "advertise again")
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "re-registered after listener loss")
    owner.run(lambda: server2.withdraw())
    zt.advance(10)


def case_closed_server():
    fresh()
    owner = Owner(0, 1)
    server = owner.listen(DESIGN_PORT, 4)
    server.close()
    raises_errno(EBADF, owner.run, lambda: server.advertise("Tufty", "_http._tcp"))
    eq(stats()[S_ADV], 0, "closed server did not advertise")


def case_server_close_withdraws():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    server = owner.listen(DESIGN_PORT, 4)
    owner.run(lambda: server.advertise("Tufty", "_http._tcp"))
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "announced first")
    owner.drain()
    server.close()
    zt.step()
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), [], "closed server withdrew the service")
    # Advancing far beyond the announce timers leaves no dangling timer state.
    zt.advance(40000)
    eq(find_ptrs(ask_ptr()), [], "still withdrawn after advancing")
    evs = owner.drain()
    eq(events_of(evs, znet.WITHDRAWN), [], "server close emits no WITHDRAWN")
    # Re-registration after the stop works.
    server2 = owner.listen(8081, 4)
    check(owner.run(lambda: server2.advertise("Tufty", "_http._tcp")) is None, "re-advertise")
    zt.advance(4000)
    recs = ask_ptr()
    eq(find_ptrs(recs), ["tufty._http._tcp.local"], "announced again")
    eq(find_srv(recs, "Tufty._http._tcp.local")[0], 8081, "new port announced")
    owner.run(lambda: server2.withdraw())
    zt.advance(10)


def case_owner_stop_withdraws():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    server = owner.listen(DESIGN_PORT, 4)
    owner.run(lambda: server.advertise("Tufty", "_http._tcp"))
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "announced first")
    b = owner.run(lambda: znet.browse("_http"))
    zt.inject(seed_records())
    zt.advance(10)
    owner.drain()
    eq(stats()[S_ENT_ADDED], 1, "browse entry added before the stop")
    zt.owner_stopped(0, 1)
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), [], "owner stop withdrew the service")
    # The owner's browse ended too: its searches and timer stopped.
    eq(b.closed, True, "owner stop closed the browse")
    zt.wire_clear()
    zt.advance(4000)
    eq(zt.mdns_payloads(), [], "owner stop stopped the browse searches")
    # A new generation re-registers.
    owner2 = Owner(0, 2)
    server2 = owner2.listen(DESIGN_PORT, 4)
    check(owner2.run(lambda: server2.advertise("Tufty", "_http._tcp")) is None, "new generation advertise")
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "new generation announced")
    owner2.run(lambda: server2.withdraw())
    zt.advance(10)


def case_reset_withdraws():
    fresh()
    owner = Owner(0, 1)
    server = owner.listen(DESIGN_PORT, 4)
    owner.run(lambda: server.advertise("Tufty", "_http._tcp"))
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "announced first")
    zt.reset()
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), [], "VM reset withdrew the service")
    eq(stats()[S_ADV], 0, "reset cleared the counters")


def case_epoch_change_withdraws():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    server = owner.listen(DESIGN_PORT, 4)
    owner.run(lambda: server.advertise("Tufty", "_http._tcp"))
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "announced first")
    owner.drain()
    zt.epoch(8)
    zt.step()
    evs = owner.drain()
    wd = events_of(evs, znet.WITHDRAWN)
    check(len(wd) == 1, "epoch change withdraws: %r" % (evs,))
    eq(wd[0].value, "Tufty", "WITHDRAWN names the instance")
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), [], "gone after the epoch change")
    # Re-registration in the new epoch works.
    check(owner.run(lambda: server.advertise("Tufty", "_http._tcp")) is None, "advertise in the new epoch")
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "announced in the new epoch")
    owner.run(lambda: server.withdraw())
    zt.advance(10)


def case_address_change_withdraws():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    server = owner.listen(DESIGN_PORT, 4)
    owner.run(lambda: server.advertise("Tufty", "_http._tcp"))
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "announced first")
    owner.drain()
    zt.addr(10, 0, 0, 5)
    zt.step()
    evs = owner.drain()
    wd = events_of(evs, znet.WITHDRAWN)
    check(len(wd) == 1, "address change withdraws: %r" % (evs,))
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), [], "gone after the address change")


def case_capacity_refusals():
    fresh()
    o0 = Owner(0, 1)
    s0 = o0.listen(DESIGN_PORT, 4)
    s1 = o0.listen(8081, 4)
    check(o0.run(lambda: s0.advertise("Tufty", "_http._tcp")) is None, "first advertisement")
    # Same owner, second server: EBUSY and the first stays advertised.
    raises_errno(EBUSY, o0.run, lambda: s1.advertise("Other", "_http._tcp"))
    # Another owner: capacity refusal ENOMEM, the first stays intact.
    o1 = Owner(1, 1)
    s2 = o1.listen(8082, 4)
    raises_errno(ENOMEM, o1.run, lambda: s2.advertise("Other", "_http._tcp"))
    zt.advance(4000)
    recs = ask_ptr()
    eq(find_ptrs(recs), ["tufty._http._tcp.local"], "first advertisement intact")
    eq(find_srv(recs, "Other._http._tcp.local"), None, "refused one absent")
    eq(stats()[S_ADV], 1, "only one advertisement counted")
    # Withdraw frees the slot for another owner.
    o0.run(lambda: s0.withdraw())
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), [], "withdrawn")
    check(o1.run(lambda: s2.advertise("Other", "_http._tcp")) is None, "second owner advertises")
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["other._http._tcp.local"], "second owner announced")
    o1.run(lambda: s2.withdraw())
    zt.advance(10)


def case_withdraw_explicit():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    server = owner.listen(DESIGN_PORT, 4)
    owner.run(lambda: server.advertise("Tufty", "_http._tcp"))
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "announced first")
    owner.drain()
    eq(owner.run(lambda: server.withdraw()), None, "withdraw returns None")
    eq(owner.run(lambda: server.withdraw()), None, "second withdraw is a no-op")
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), [], "withdrawn")
    evs = owner.drain()
    eq(events_of(evs, znet.WITHDRAWN), [], "explicit withdraw emits no WITHDRAWN")
    check(owner.run(lambda: server.advertise("Tufty", "_http._tcp")) is None, "re-register after withdraw")
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "announced again")
    owner.run(lambda: server.withdraw())
    zt.advance(10)


def case_foreign_owner():
    fresh()
    o0 = Owner(0, 1)
    o1 = Owner(1, 1)
    s0 = o0.listen(DESIGN_PORT, 4)
    o0.watch()
    o0.run(lambda: s0.advertise("Tufty", "_http._tcp"))
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "owner 0 advertised")
    raises_errno(EBADF, o1.run, lambda: s0.advertise("Other", "_http._tcp"))
    raises_errno(EBADF, o1.run, lambda: s0.withdraw())
    raises_errno(EBADF, o1.run, lambda: s0.close())
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "owner 0 advertisement intact")
    # The same for a browse object owned by another instance.
    b = o0.run(lambda: znet.browse("_http._tcp"))
    raises_errno(EBADF, o1.run, lambda: b.close())
    raises_errno(EBADF, o1.run, lambda: b.results())
    raises_errno(EBADF, o1.run, lambda: b.service_type)
    raises_errno(EBADF, o1.run, lambda: b.sequence)
    raises_errno(EBADF, o1.run, lambda: b.overflow)
    raises_errno(EBADF, o1.run, lambda: b.count)
    raises_errno(EBADF, o1.run, lambda: b.closed)
    o0.run(lambda: b.close())
    o0.run(lambda: s0.withdraw())
    zt.advance(10)


def case_browse_basics():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    b = owner.run(lambda: znet.browse("_http._tcp"))
    eq(b.service_type, "_http", "normalised service type")
    eq(b.closed, False, "browse open")
    eq(b.count, 0, "empty at start")
    eq(b.sequence, 0, "sequence 0 at start")
    eq(stats()[S_BROWSES], 1, "core 0 inline start happened")
    eq(zt.offcore(), 0, "core 0 inline start made no off-core call")
    zt.inject(seed_records())
    zt.step()
    evs = owner.drain()
    added = events_of(evs, znet.BROWSE_ADDED)
    check(len(added) == 1, "one BROWSE_ADDED event: %r" % (evs,))
    eq(added[0].source is b, True, "BROWSE_ADDED source is the Browse object")
    eq(added[0].value, ("demo", "badge", 8080, "10.0.0.1", txt_wire((b"path=/", b"v=1"))),
       "added tuple")
    eq(b.results(), [added[0].value], "results mirror")
    eq(b.count, 1, "count 1")
    seq = b.sequence
    check(seq >= 1, "sequence advanced")
    # A duplicate answer changes nothing and emits no event.
    zt.inject(seed_records())
    zt.step()
    eq(owner.drain(), [], "duplicate answer emits nothing")
    eq(b.sequence, seq, "duplicate leaves the sequence")
    eq(stats()[S_ENT_ADDED], 1, "one entry added counted")


def case_browse_updates_and_expiry():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    b = owner.run(lambda: znet.browse("_http"))
    zt.inject(seed_records(ttl=120))
    zt.step()
    owner.drain()
    seq = b.sequence
    # Changed port and TXT: CHANGED event with the new tuple.
    zt.inject(seed_records(port=9090, txt=(b"path=/new",), ttl=120))
    zt.step()
    evs = owner.drain()
    changed = events_of(evs, znet.BROWSE_CHANGED)
    check(len(changed) == 1, "one BROWSE_CHANGED event: %r" % (evs,))
    eq(changed[0].value[2], 9090, "changed port reported")
    eq(changed[0].value[4], txt_wire((b"path=/new",)), "changed TXT reported")
    check(b.sequence != seq, "sequence advanced")
    eq(b.results()[0][2], 9090, "mirror updated")
    # SRV/TXT/A expiry keeps the PTR entry but clears the resolved fields.
    zt.inject(build_response([
        ("_http._tcp.local", 12, 120, ptr_rdata("demo", "_http")),
        ("demo._http._tcp.local", 33, 1, srv_rdata(8080, "badge")),
        ("demo._http._tcp.local", 16, 1, txt_wire((b"v=1",))),
        ("badge.local", 1, 1, a_rdata("10.0.0.1")),
    ]))
    zt.step()
    owner.drain()
    zt.advance(2500)
    evs = owner.drain()
    changed = events_of(evs, znet.BROWSE_CHANGED)
    check(len(changed) == 1, "expiry of SRV/TXT/A reported as CHANGED: %r" % (evs,))
    tuple_now = changed[0].value
    eq(tuple_now[1], "", "host cleared")
    eq(tuple_now[2], 0, "port cleared")
    eq(tuple_now[3], None, "address cleared")
    eq(tuple_now[4], b"", "TXT cleared")
    eq(b.count, 1, "PTR entry still present")
    # A PTR goodbye removes the entry.
    zt.inject(goodbye_response())
    zt.step()
    evs = owner.drain()
    removed = events_of(evs, znet.BROWSE_REMOVED)
    check(len(removed) == 1, "one BROWSE_REMOVED event: %r" % (evs,))
    eq(removed[0].value, "demo", "removed names the instance")
    eq(removed[0].source is b, True, "BROWSE_REMOVED source is the Browse")
    eq(b.results(), [], "mirror cleared")
    eq(b.count, 0, "count 0")


def case_browse_close_cancels():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    b = owner.run(lambda: znet.browse("_http"))
    zt.inject(seed_records())
    zt.step()
    owner.drain()
    owner.run(lambda: b.close())
    eq(b.closed, True, "closed after close")
    eq(b.results(), [], "results cleared")
    evs = owner.drain()
    closed = events_of(evs, znet.CLOSED)
    check(len(closed) == 1, "one CLOSED event: %r" % (evs,))
    eq(closed[0].source is b, True, "CLOSED source is the Browse")
    eq(closed[0].value, None, "CLOSED value None")
    eq(stats()[S_CANCELLED], 1, "cancel counted")
    # The lwIP searches and the N75 timer are stopped: nothing goes out.
    zt.wire_clear()
    zt.advance(5000)
    eq(zt.mdns_payloads(), [], "no mDNS traffic after close")
    eq(owner.run(lambda: b.close()), None, "second close is a no-op")
    eq(stats()[S_CANCELLED], 1, "second close not counted")
    # A dropped Browse object runs its finaliser and cancels silently.
    b2 = owner.run(lambda: znet.browse("_http"))
    zt.step()
    del b2
    gc.collect()
    gc.collect()
    zt.step()
    eq(owner.run(lambda: zt.pending()), False, "finaliser work drained")
    eq(stats()[S_CANCELLED], 2, "finaliser cancelled")
    eq(events_of(owner.drain(), znet.CLOSED), [], "finaliser is silent")
    # A new browse can use the slot again.
    b3 = owner.run(lambda: znet.browse("_http"))
    zt.inject(seed_records())
    zt.step()
    check(len(events_of(owner.drain(), znet.BROWSE_ADDED)) == 1, "new browse works")
    b3.close()


def case_browse_close_worker_gc():
    fresh()
    ow = Owner(1, 1)
    ow.watch()
    b = ow.run(lambda: znet.browse("_http"))
    zt.step()
    eq(stats()[S_BROWSES], 1, "browse started on core 0")
    ow.run(lambda: b.close())
    eq(stats()[S_CANCELLED], 0, "worker close deferred")
    del b
    gc.collect()
    gc.collect()
    # The close was already requested, so the object stays rooted until the
    # core 0 step emits CLOSED; dropping and collecting it cannot silence it.
    zt.step()
    eq(stats()[S_CANCELLED], 1, "worker close cancelled on core 0")
    evs = ow.drain()
    closed = events_of(evs, znet.CLOSED)
    eq(len(closed), 1, "one CLOSED after worker close and gc: %r" % (evs,))
    eq(closed[0].value, None, "CLOSED value None")
    eq(closed[0].source.closed, True, "CLOSED source is the closed Browse")
    eq(closed[0].source.service_type, "_http", "CLOSED source type")
    gc.collect()
    zt.step()
    eq(events_of(ow.drain(), znet.CLOSED), [], "no second CLOSED")


def case_browse_capacity():
    fresh()
    o0 = Owner(0, 1)
    o1 = Owner(1, 1)
    b0 = o0.run(lambda: znet.browse("_http"))
    raises_errno(EBUSY, o0.run, lambda: znet.browse("_http"))
    b1 = o1.run(lambda: znet.browse("_http"))
    # The two-entry table is full for a third owner.
    o2 = Owner(0, 2)
    raises_errno(ENOMEM, o2.run, lambda: znet.browse("_http"))
    check(b0.closed is False and b1.closed is False, "both live")
    # Closing one frees the slot.
    o0.run(lambda: b0.close())
    b2 = o0.run(lambda: znet.browse("_http"))
    eq(b2.closed, False, "third browse accepted after close")
    b1.close()
    b2.close()
    eq(stats()[S_BROWSES] >= 2, True, "browses counted")


def case_browse_invalidation():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    b = owner.run(lambda: znet.browse("_http"))
    zt.inject(seed_records())
    zt.step()
    owner.drain()
    eq(b.count, 1, "one entry")
    zt.epoch(8)
    zt.step()
    evs = owner.drain()
    inv = events_of(evs, znet.BROWSE_INVALIDATED)
    check(len(inv) == 1, "one BROWSE_INVALIDATED event: %r" % (evs,))
    eq(inv[0].source is b, True, "INVALIDATED source is the Browse")
    eq(b.closed, True, "browse closed after invalidation")
    eq(b.results(), [], "results cleared")
    eq(stats()[S_INVALIDATED], 1, "invalidation counted")
    zt.wire_clear()
    zt.advance(5000)
    eq(zt.mdns_payloads(), [], "searches stopped after invalidation")
    # Address change invalidates too.
    b2 = owner.run(lambda: znet.browse("_http"))
    zt.inject(seed_records())
    zt.step()
    owner.drain()
    eq(b2.count, 1, "entry before the address change")
    zt.addr(10, 0, 0, 7)
    zt.advance(100)
    evs = owner.drain()
    inv = events_of(evs, znet.BROWSE_INVALIDATED)
    check(len(inv) == 1, "address change invalidates: %r" % (evs,))
    eq(stats()[S_INVALIDATED], 2, "second invalidation counted")
    # A new browse in the new state works.
    b3 = owner.run(lambda: znet.browse("_http"))
    zt.inject(seed_records())
    zt.step()
    check(len(events_of(owner.drain(), znet.BROWSE_ADDED)) == 1, "browse after invalidation")
    b3.close()


def case_worker_and_core0():
    fresh()
    owner1 = Owner(1, 1)
    owner1.watch()
    srv = owner1.listen(8081, 4)
    eq(zt.offcore(), 0, "no service calls off core 0 yet")
    # A slot-1/core-1 app queues the advertisement; core 0's step publishes.
    eq(owner1.run(lambda: srv.advertise("Tufty", "_http._tcp")), None, "worker advertise queued")
    eq(zt.offcore(), 0, "advertise made no lwIP call on core 1")
    eq(stats()[S_ADV], 0, "not published until the core 0 step")
    check(zt.pending(), "advertise marked a step pending")
    # A step claimed off core 0 does nothing and enters no lwIP call.
    zt.step_from(1)
    eq(stats()[S_ADV], 0, "off-core step did not publish")
    eq(zt.offcore(), 0, "off-core step entered no lwIP call")
    zt.step()
    eq(stats()[S_ADV], 1, "published on the core 0 step")
    eq(zt.offcore(), 0, "core 0 step made the lwIP calls")
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "worker advertisement announced")
    evs = owner1.drain()
    check(len(events_of(evs, znet.ADVERTISED)) == 1, "worker receives ADVERTISED")
    # Worker browse: queued, started on core 0, results delivered.
    b = owner1.run(lambda: znet.browse("_http._tcp"))
    eq(b.count, 0, "worker browse pending")
    eq(zt.offcore(), 0, "browse made no lwIP call on core 1")
    zt.step()
    eq(stats()[S_BROWSES], 1, "browse started on core 0")
    zt.inject(seed_records())
    zt.advance(10)
    eq(zt.offcore(), 0, "browse work ran on core 0")
    evs = owner1.drain()
    check(len(events_of(evs, znet.BROWSE_ADDED)) == 1, "worker receives BROWSE_ADDED")
    # Worker close is deferred to core 0.
    owner1.run(lambda: b.close())
    eq(stats()[S_CANCELLED], 0, "worker close deferred")
    check(zt.pending(), "worker close marks a step pending")
    eq(zt.offcore(), 0, "worker close made no lwIP call")
    zt.step()
    eq(stats()[S_CANCELLED], 1, "worker close cancelled on core 0")
    eq(zt.offcore(), 0, "cancel ran on core 0")


def case_queue_full_ending():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    server = owner.listen(8090, 4)
    owner.run(lambda: server.advertise("Tufty", "_http._tcp"))
    zt.advance(4000)
    b = owner.run(lambda: znet.browse("_http"))
    zt.inject(seed_records(port=8000))
    zt.advance(10)
    owner.drain()
    # Change the visible port many times without draining: the data events
    # fill the queue while one slot stays reserved for each live source's
    # ending (the browse end, the entry's REMOVED and the advertisement).
    for p in range(8100, 8180):
        zt.inject(seed_records(port=p))
        zt.step()
    check(stats()[S_DATA_DROPPED] > 0, "data events were dropped at the full queue")
    eq(b.results()[0][2], 8179, "mirror still follows the last change")
    # A removal is an ending event: it must be delivered even with a full queue.
    zt.inject(goodbye_response())
    zt.step()
    evs = owner.drain(8)
    removed = events_of(evs, znet.BROWSE_REMOVED)
    check(len(removed) == 1, "REMOVED survived the full queue: %d events" % len(evs))
    eq(removed[0].value, "demo", "removed instance")
    eq(b.results(), [], "mirror empty after the removal")
    # Fill it again, then end the browse and the advertisement by an epoch
    # change: WITHDRAWN and BROWSE_INVALIDATED must still be delivered.
    zt.inject(seed_records(port=8200))
    zt.advance(10)
    for p in range(8300, 8360):
        zt.inject(seed_records(port=p))
        zt.step()
    check(stats()[S_DATA_DROPPED] > 0, "data events dropped again")
    zt.epoch(8)
    zt.step()
    evs = owner.drain(8)
    wd = events_of(evs, znet.WITHDRAWN)
    inv = events_of(evs, znet.BROWSE_INVALIDATED)
    check(len(wd) == 1, "WITHDRAWN survived the full queue: %d events" % len(evs))
    check(len(inv) == 1, "INVALIDATED survived the full queue: %d events" % len(evs))
    eq(b.results(), [], "mirror empty after the invalidation")


def case_http_and_discovery_requeue_on_raise():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    srv_a = owner.listen(8080, 4)
    peer = zt.http_connect(8080)
    check(peer != 0, "HTTP peer connected")
    zt.http_send(peer, b"GET /x HTTP/1.1\r\nHost: badge\r\n\r\n")
    zt.step()
    srv_b = owner.listen(8081, 4)
    srv_b.close()
    b = owner.run(lambda: znet.browse("_http"))
    zt.inject(seed_records(port=8080))
    zt.advance(10)
    zt.inject(seed_records(port=9090))
    zt.advance(10)
    # Fail while building the second discovery record, after the HTTP REQUEST
    # and server CLOSED were staged (the CLOSED still holds its server entry).
    zt.fail_append_after(1)
    try:
        owner.events(8)
        raise Fail("%s: no MemoryError from the injected failure" % CASE[0])
    except MemoryError:
        pass
    check(stats()[S_REQUEUED] >= 2, "discovery events requeued after the raise")
    evs = owner.drain(8)
    kinds = [e.kind for e in evs]
    eq(kinds, [znet.REQUEST, znet.CLOSED, znet.BROWSE_ADDED, znet.BROWSE_CHANGED],
       "HTTP and discovery events redelivered in order")
    eq(evs[0].value.path, "/x", "HTTP REQUEST rebuilt after rollback")
    eq(evs[0].source is srv_a, True, "REQUEST source server A")
    eq(evs[1].source is srv_b, True, "CLOSED source server B")
    eq(evs[2].value[2], 8080, "BROWSE_ADDED first")
    eq(evs[3].value[2], 9090, "BROWSE_CHANGED second")
    b.close()


def case_events_requeue_on_raise():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    b = owner.run(lambda: znet.browse("_http"))
    zt.inject(seed_records())
    zt.step()
    zt.inject(seed_records(port=9090))
    zt.step()
    # Make the next batch raise while building its second event.
    zt.fail_append_after(1)
    try:
        owner.events(8)
        raise Fail("%s: no MemoryError from the injected failure" % CASE[0])
    except MemoryError:
        pass
    check(stats()[S_REQUEUED] >= 2, "events requeued after the raise")
    evs = owner.drain(8)
    kinds = [(e.kind, e.value[2] if e.kind in (znet.BROWSE_ADDED, znet.BROWSE_CHANGED) else e.value)
             for e in evs]
    eq(kinds, [(znet.BROWSE_ADDED, 8080), (znet.BROWSE_CHANGED, 9090)],
       "both events delivered in order after the requeue")
    # A limited batch re-signals when events remain.
    zt.inject(seed_records(port=9091))
    zt.step()
    zt.inject(goodbye_response())
    zt.step()
    one = owner.events(1)
    eq(len(one), 1, "limited batch size")
    two = owner.drain(8)
    check(len(two) >= 1, "remaining events delivered")
    b.close()


def case_advertisement_getter():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    server = owner.listen(DESIGN_PORT, 4)
    eq(server.advertisement, None, "no advertisement before advertise()")
    owner.run(lambda: server.advertise("Tufty", "_http._tcp"))
    eq(server.advertisement, ("Tufty", "probing"), "probing after advertise")
    # Fill the discovery queue with browse data events while the advertisement
    # is probing, so the following RENAMED and ADVERTISED data events drop.
    b = owner.run(lambda: znet.browse("_http"))
    zt.inject(seed_records(port=8000))
    zt.advance(10)
    for p in range(8010, 8090):
        zt.inject(seed_records(port=p))
        zt.step()
    check(stats()[S_DATA_DROPPED] > 0, "queue full of browse data events")
    zt.advance(300)
    zt.conflict("Tufty._http._tcp.local")
    zt.step()
    ad = server.advertisement
    check(ad is not None and ad[0] == "Tufty-2", "rename readable: %r" % (ad,))
    eq(ad[1], "probing", "probing after conflict rename")
    zt.advance(4000)
    eq(server.advertisement, ("Tufty-2", "announced"), "getter recovers dropped rename")
    evs = owner.drain(8)
    check(not any(e.kind in (znet.RENAMED, znet.ADVERTISED) and e.value == "Tufty-2"
                  for e in evs), "RENAMED and ADVERTISED for Tufty-2 were dropped")
    owner.run(lambda: b.close())
    owner.drain()
    owner.run(lambda: server.withdraw())
    eq(server.advertisement, None, "withdraw clears the getter")


def case_sync_failures_and_revalidation():
    fresh()
    owner = Owner(0, 1)
    server = owner.listen(DESIGN_PORT, 4)
    # browse from core 0 with no interface: ENODEV.
    zt.vm_epoch(0)
    raises_errno(ENODEV, owner.run, lambda: znet.browse("_http"))
    eq(stats()[S_BROWSES], 0, "failed start not counted")
    raises_errno(ENODEV, owner.run, lambda: server.advertise("Tufty", "_http._tcp"))
    eq(stats()[S_ADV], 0, "failed advertise not counted")
    zt.vm_epoch(1)
    # No discovery port bound: ENODEV.
    fresh(bound=False)
    owner = Owner(0, 1)
    raises_errno(ENODEV, owner.run, lambda: znet.browse("_http"))
    # Stale publication: a worker queues an advertisement, the owner stops
    # before the core 0 step, so nothing is published.
    fresh()
    o1 = Owner(1, 1)
    srv = o1.listen(8081, 4)
    o1.run(lambda: srv.advertise("Tufty", "_http._tcp"))
    zt.owner_stopped(1, 1)
    zt.step()
    eq(stats()[S_ADV], 0, "stopped owner publication made no service call")
    eq(find_ptrs(ask_ptr()), [], "stopped owner nothing announced")
    # A worker browse closed before its start step never starts.
    ow = Owner(1, 2)
    b = ow.run(lambda: znet.browse("_http"))
    ow.run(lambda: b.close())
    zt.step()
    eq(stats()[S_BROWSES], 0, "closed-before-start browse never started")
    eq(stats()[S_CANCELLED], 1, "closed-before-start counted as cancelled")


def case_design_example_watch():
    fresh()
    owner = Owner(0, 1)
    state = {"server": None, "advertised": False}

    def on_event(e):
        if e.kind == znet.LINK_UP and state["server"] is None:
            srv = znet.http_listen(port=DESIGN_PORT, clients=4)
            srv.advertise("Tufty", "_http._tcp")
            state["server"] = srv
        elif e.kind == znet.ADVERTISED and e.source is state["server"]:
            state["advertised"] = True

    owner.watch(on_event)
    # The link comes up: the ready callback creates the server and advertises.
    zt.publish(1, 2, 0, 7, 1, 0)
    zt.step()
    for _ in range(4):
        if not owner.dispatch():
            break
    check(state["server"] is not None, "ready callback created the server")
    check(owner.seen and owner.seen[0].kind == znet.LINK_UP, "LINK_UP delivered first")
    eq(owner.seen[0].source, znet.SOURCE_LINK, "LINK_UP source")
    zt.advance(4000)
    for _ in range(4):
        if not owner.dispatch():
            break
    check(state["advertised"], "ADVERTISED delivered to the watch callback")
    eq(find_ptrs(ask_ptr()), ["tufty._http._tcp.local"], "design example advertises")
    # A limited batch leaves events queued and the watch is signalled again.
    owner.seen = []
    b = owner.run(lambda: znet.browse("_http"))
    zt.inject(seed_records(port=8000))
    zt.step()
    for _ in range(4):
        if not owner.dispatch():
            break
    zt.inject(seed_records(port=8001))
    zt.step()
    zt.inject(seed_records(port=8002))
    zt.step()
    owner.seen = []
    first = owner.run(lambda: znet.events(owner.h, 1))
    eq(len(first), 1, "one record taken")
    check(first[0].value[2] == 8001, "first record taken")
    ran = owner.dispatch()
    check(ran >= 1, "watch re-signalled while events remain")
    check(any(e.kind == znet.BROWSE_CHANGED and e.value[2] == 8002 for e in owner.seen),
          "remaining event delivered by the callback")
    b.close()
    # A full batch that leaves discovery events queued re-signals the watch
    # through the zero-room append path: a link record takes the one slot of
    # the batch and the browse change must arrive in a second callback.
    owner2 = Owner(0, 2)
    seen2 = []

    def cb1(ctx, handle):
        seen2.extend(znet.events(handle, 1))

    owner2.h = owner2.run(lambda: znet.watch(cb1))
    b2 = owner2.run(lambda: znet.browse("_http"))
    zt.inject(seed_records())
    zt.step()
    for _ in range(4):
        if not owner2.dispatch():
            break
    check(len(seen2) == 2, "the watch delivered the initial link and ADDED records")
    check(len(events_of(seen2, znet.BROWSE_ADDED)) == 1, "ADDED record delivered")
    seen2 = []
    zt.publish(1, 2, 0, 7, 2, 0)
    zt.inject(seed_records(port=8003))
    zt.step()
    for _ in range(4):
        if not owner2.dispatch():
            break
    check(len(seen2) >= 2, "zero-room append re-signalled the watch: %d" % len(seen2))
    check(any(e.kind == znet.BROWSE_CHANGED and e.value[2] == 8003 for e in seen2),
          "browse change arrived after the link record")
    b2.close()
    # Lock coverage: every HTTP server mutation point ran with the port lock.
    seen_mut, bad_mut = zt.mutations()
    check(seen_mut > 0 and bad_mut == 0, "no server mutation ran unlocked")
    state["server"].close()
    # System code with no bound instance cannot browse or advertise.
    raises_value(lambda: znet.browse("_http"))


def case_no_automatic_publication():
    fresh()
    owner = Owner(0, 1)
    owner.watch()
    # A live HTTP server alone publishes nothing.
    server = owner.listen(DESIGN_PORT, 4)
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), [], "listen alone advertises nothing")
    eq(stats()[S_ADV], 0, "no advertisement published")
    server.close()
    # A browse never publishes a service either.
    b = owner.run(lambda: znet.browse("_http"))
    zt.advance(4000)
    eq(find_ptrs(ask_ptr()), [], "browse publishes nothing")
    b.close()


CASES = [
    ("silent_until_asked", case_silent_until_asked),
    ("advertise_example", case_advertise_example),
    ("collision_rename_surfaced", case_collision_rename_surfaced),
    ("collision_exhaust_and_reregister", case_collision_exhaust_and_reregister),
    ("advertise_arguments", case_advertise_arguments),
    ("closed_server", case_closed_server),
    ("no_live_listener", case_no_live_listener),
    ("listener_lost_withdraws", case_listener_lost_withdraws),
    ("server_close_withdraws", case_server_close_withdraws),
    ("owner_stop_withdraws", case_owner_stop_withdraws),
    ("reset_withdraws", case_reset_withdraws),
    ("epoch_change_withdraws", case_epoch_change_withdraws),
    ("address_change_withdraws", case_address_change_withdraws),
    ("capacity_refusals", case_capacity_refusals),
    ("withdraw_explicit", case_withdraw_explicit),
    ("foreign_owner", case_foreign_owner),
    ("browse_basics", case_browse_basics),
    ("browse_updates_and_expiry", case_browse_updates_and_expiry),
    ("browse_close_cancels", case_browse_close_cancels),
    ("browse_close_worker_gc", case_browse_close_worker_gc),
    ("browse_capacity", case_browse_capacity),
    ("browse_invalidation", case_browse_invalidation),
    ("worker_and_core0", case_worker_and_core0),
    ("queue_full_ending", case_queue_full_ending),
    ("events_requeue_on_raise", case_events_requeue_on_raise),
    ("http_and_discovery_requeue_on_raise", case_http_and_discovery_requeue_on_raise),
    ("advertisement_getter", case_advertisement_getter),
    ("sync_failures_and_revalidation", case_sync_failures_and_revalidation),
    ("design_example_watch", case_design_example_watch),
    ("no_automatic_publication", case_no_automatic_publication),
]


def main():
    failures = 0
    for name, fn in CASES:
        CASE[0] = name
        try:
            fn()
        except Fail as e:
            print("FAIL case_%s: %s" % (name, e))
            failures += 1
            if failures >= 1:
                break
        except Exception as e:  # noqa: BLE001
            print("FAIL case_%s: %r" % (name, e))
            failures += 1
            if failures >= 1:
                break
        else:
            print("case_%s: ok" % name)
    if failures:
        raise SystemExit(1)
    print("discovery: ok")


main()
