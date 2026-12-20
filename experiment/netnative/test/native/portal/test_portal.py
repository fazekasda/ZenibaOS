# SPDX-License-Identifier: Apache-2.0
# N78: the portal binding (firmware/runtime/znet_portal.c) and its HTTP probe
# interception through znet_http_server.c, over the real N65 to N68 HTTP rules,
# portal.rs and ffi/portal.rs, with a scripted service/transport model (_zptest).
# Prints "case_<name>: ok" for each case and "portal: ok" last.
import gc
import sys

import _zptest as zt

import znet

if sys.implementation._build != "zeniba-netportal":
    raise SystemExit("wrong port: " + sys.implementation._build)

# Host errno numbers (Linux).
EIO, EBADF, EAGAIN, ENOMEM, ENODEV, EINVAL, EADDRINUSE, EBUSY, EPERM = 5, 9, 11, 12, 19, 22, 98, 16, 1

# zt.pstats() (znp_stats_t) indices.
P_ENABLES, P_ROLLBACKS, P_TEARDOWNS, P_REDIRECTS = 0, 1, 2, 3
P_SERVER_CLOSE, P_OWNER_STOP, P_LINK_TEAR, P_RESETS, P_ERRORS = 4, 5, 6, 7, 8

# zt.svc() indices.
S_PORT_HELD, S_HELD_PORT, S_DNS_EN, S_DHCP_DNS, S_DHCP_ADDR = 0, 1, 2, 3, 4
S_PORT_ACQ, S_PORT_REL, S_DNS_OPEN, S_DNS_CLOSE, S_DHCP_CALLS = 5, 6, 7, 8, 9
S_LAST_SEQ, S_AP_QUERIES = 10, 11

AP_ADDRESS = 0x0104a8c0
DNS_BYTES = b"\xc0\xa8\x04\x01"

# ZN_STATUS_* values returned by the portal DNS service.
ZN_WOULD_BLOCK, ZN_INVALID, ZN_STALE, ZN_BUSY, ZN_IO = -1, -2, -3, -4, -7

CASE = ["start"]
LOCATION = b"http://192.168.4.1/portal"
REDIRECT = (b"HTTP/1.1 302 Found\r\nLocation: " + LOCATION +
            b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")


class Fail(Exception):
    pass


def check(cond, what):
    if not cond:
        raise Fail("%s: %s" % (CASE[0], what))


def eq(a, b, what):
    if a != b:
        raise Fail("%s: %s: %r != %r" % (CASE[0], what, a, b))


def raises(exc, fn, *args):
    try:
        fn(*args)
    except exc:
        return
    except Exception as e:  # noqa: BLE001
        raise Fail("%s: %r instead of %s" % (CASE[0], e, exc.__name__))
    raise Fail("%s: no %s" % (CASE[0], exc.__name__))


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
    zt.ap(False, 0, 1)
    zt.epoch(7)


class Owner:
    def __init__(self, slot=0, gen=1):
        self.slot = slot
        self.gen = gen
        self.ctx = zt.launch(slot, gen)
        self.handle = None

    def start(self, handler):
        self.handler = handler

        def cb(ctx, handle):
            for event in znet.events(handle):
                self.handler(event)

        def starter(ctx):
            self.handle = znet.watch(cb)

        zt.call(self.slot, self.gen, starter)
        return self

    def run(self, fn):
        return zt.call(self.slot, self.gen, lambda ctx: fn())

    def dispatch(self):
        return zt.dispatch(self.slot)


def advance(owner, steps=1, ms=0):
    for _ in range(steps):
        zt.step(ms)
        for _ in range(4):
            if not owner.dispatch():
                break


def raw_request(method, path, host="192.168.4.1", extra="", body=b""):
    return ("%s %s HTTP/1.1\r\nHost: %s\r\n%s\r\n" %
            (method, path, host, extra)).encode() + body


def exchange(owner, method, path, host="192.168.4.1", extra="", body=b"", port=80):
    p = zt.connect(port)
    if p == 0:
        return b""
    zt.send(p, raw_request(method, path, host, extra, body))
    out = b""
    for _ in range(20):
        advance(owner, 1)
        out += zt.output(p)
        if zt.state(p) == 3:
            break
    return out


def svc():
    return zt.svc()


def pstats():
    return zt.pstats()


def assert_released(what):
    t = svc()
    eq(t[S_PORT_HELD], False, what + ": port released")
    eq(t[S_DNS_EN], False, what + ": DNS closed")
    eq(t[S_DHCP_DNS], False, what + ": DHCP DNS off")
    eq(zt.dns_query(1), b"", what + ": no DNS answer")
    eq(zt.dns_query(2), b"", what + ": no DNS on station")


def make_portal(path="/portal"):
    fresh()
    seen = []

    def on(e):
        if e.kind == znet.REQUEST:
            req = e.value
            seen.append((req.method, req.path))
            req.reply(200, b"APP:" + req.path.encode(), content_type="text/plain")

    owner = Owner().start(on)
    zt.ap(True, 0, 1)
    srv = owner.run(lambda: znet.http_listen(port=80, clients=4))
    owner.run(lambda: srv.portal(path))
    return owner, srv, seen


def make_server():
    fresh()
    seen = []

    def on(e):
        if e.kind == znet.REQUEST:
            req = e.value
            seen.append((req.method, req.path))
            req.reply(200, b"APP:" + req.path.encode(), content_type="text/plain")

    owner = Owner().start(on)
    zt.ap(True, 0, 1)
    srv = owner.run(lambda: znet.http_listen(port=80, clients=4))
    return owner, srv, seen


def assert_probes_disarmed(owner, seen, what):
    before = pstats()[P_REDIRECTS]
    out = exchange(owner, "GET", "/generate_204", "connectivitycheck.gstatic.com")
    check(out.startswith(b"HTTP/1.1 200 OK\r\n") and out.endswith(b"APP:/generate_204"),
          what + ": probe reaches the app, not a redirect")
    eq(pstats()[P_REDIRECTS], before, what + ": no probe redirect")
    eq(seen[-1], ("GET", "/generate_204"), what + ": app saw the probe")


# ---- cases ---------------------------------------------------------------


def case_enable_and_rollback():
    fresh()
    owner = Owner().start(lambda e: None)
    srv = owner.run(lambda: znet.http_listen(port=80, clients=2))

    # An active AP claim is required; nothing was reserved or opened.
    raises_errno(EPERM, owner.run, lambda: srv.portal("/portal"))
    t = svc()
    check(t[S_PORT_ACQ] == 0 and t[S_DNS_OPEN] == 0 and t[S_DHCP_CALLS] == 0,
          "no service call without an AP claim")
    eq(pstats()[P_ENABLES], 0, "no enable")
    assert_released("no AP claim")

    zt.ap(True, 0, 1)
    for bad in ["", "portal", "/a b", "/x?y", "/x#y", "/\n"]:
        raises(ValueError, owner.run, lambda b=bad: srv.portal(b))
    check(svc()[S_PORT_ACQ] == 0, "bad path refused before service")

    # Only plain HTTP port 80 can be a portal.
    srv81 = owner.run(lambda: znet.http_listen(port=81, clients=1))
    raises_errno(EINVAL, owner.run, lambda: srv81.portal("/portal"))
    srv81.close()
    owner.dispatch()
    zt.step()
    check(svc()[S_PORT_ACQ] == 0, "port 81 refused before service")

    # Another listener on port 80 is refused by http_listen itself.
    raises_errno(EADDRINUSE, owner.run, lambda: znet.http_listen(port=80))

    # A conflicting system endpoint on port 80 fails before DNS/DHCP.
    zt.fault(1, True)
    raises_errno(EADDRINUSE, owner.run, lambda: srv.portal("/portal"))
    zt.fault(1, False)
    t = svc()
    eq((t[S_PORT_ACQ], t[S_DNS_OPEN], t[S_DHCP_CALLS]), (1, 0, 0),
       "port conflict leaves no DNS or DHCP call")
    check(pstats()[P_ROLLBACKS] == 1, "port conflict counted as rollback")
    assert_released("port conflict")

    # DNS open failure releases port 80.
    zt.fault(2, True)
    raises_errno(EIO, owner.run, lambda: srv.portal("/portal"))
    zt.fault(2, False)
    t = svc()
    check(t[S_PORT_ACQ] == 2 and t[S_PORT_REL] == 1, "port released after DNS failure")
    check(t[S_DNS_OPEN] == 1 and t[S_DHCP_CALLS] == 0, "DNS called and DHCP not")
    assert_released("DNS failure")

    # DHCP failure releases DNS and port 80.
    zt.fault(3, True)
    raises_errno(EIO, owner.run, lambda: srv.portal("/portal"))
    zt.fault(3, False)
    t = svc()
    check(t[S_PORT_ACQ] == 3 and t[S_PORT_REL] == 2, "port released after DHCP failure")
    check(t[S_DNS_OPEN] == 2 and t[S_DNS_CLOSE] == 1, "DNS closed after DHCP failure")
    check(t[S_DHCP_CALLS] == 1, "DHCP called once")
    assert_released("DHCP failure")

    # Success reserves port 80 and UDP 53 only; TLS 443 is never touched.
    rel_before = len(zt.ports()[1])
    owner.run(lambda: srv.portal("/portal"))
    t = svc()
    check(t[S_PORT_HELD] and t[S_HELD_PORT] == 80, "port 80 reserved")
    check(t[S_DNS_EN] and t[S_DHCP_DNS], "DNS open and DHCP on")
    eq(t[S_DHCP_ADDR], AP_ADDRESS, "DHCP advertises the AP address")
    acq, rel = zt.ports()
    eq(set(acq), {80}, "only port 80 acquired")
    eq(len(rel), rel_before, "nothing released on success")
    check(443 not in acq, "TLS 443 never acquired")
    eq(zt.connect(443), 0, "nothing listens on 443")
    eq(pstats()[P_ENABLES], 1, "one enable")
    eq(pstats()[P_ERRORS], 0, "no service errors")

    # A second enable while active is refused without disturbing state.
    raises_errno(EBUSY, owner.run, lambda: srv.portal("/portal"))
    t = svc()
    check(t[S_PORT_HELD] and t[S_DNS_EN], "active portal unchanged")

    owner.run(lambda: srv.portal(None))
    assert_released("explicit disable")
    check(not srv.closed, "server stays open after leaving portal mode")
    srv.close()
    zt.step()


def case_probes_fixed_local_url():
    owner, srv, seen = make_portal("/portal")

    # Common probes and arbitrary Host headers get the fixed local Location.
    probes = [
        ("GET", "/generate_204", "connectivitycheck.gstatic.com"),
        ("GET", "/gen_204", "connectivitycheck.gstatic.com"),
        ("GET", "/hotspot-detect.html", "captive.apple.com"),
        ("GET", "/library/test/success.html", "captive.apple.com"),
        ("GET", "/connecttest.txt", "www.msftconnecttest.com"),
        ("GET", "/ncsi.txt", "www.msftconnecttest.com"),
        ("GET", "/", "192.168.4.1"),
        ("GET", "/", "192.168.4.1:80"),
        ("GET", "/portal", "evil.example"),
        ("GET", "/data", "evil.example"),
        ("GET", "/generate_204", "192.168.4.1"),
        ("HEAD", "/hotspot-detect.html", "192.168.4.1"),
    ]
    for method, path, host in probes:
        out = exchange(owner, method, path, host)
        eq(out, REDIRECT, "fixed redirect for %s %s Host %s" % (method, path, host))
        check(LOCATION in out and host.encode() != LOCATION, "Location is fixed")
        check(b"evil.example" not in out, "Host never reflected")
    eq(len(seen), 0, "probes never reach the app")
    eq(pstats()[P_REDIRECTS], len(probes), "redirects counted")

    # Body-bearing foreign Host requests arrive as Head first; they must
    # redirect before the app sees a REQUEST, for both body framings.
    body_probes = [
        ("Content-Length: 3\r\n", b"xyz", "Content-Length"),
        ("Transfer-Encoding: chunked\r\n", b"3\r\nxyz\r\n0\r\n\r\n", "chunked"),
    ]
    for extra, body, label in body_probes:
        out = exchange(owner, "POST", "/data", "evil.example", extra, body)
        eq(out, REDIRECT, "foreign-Host POST body (%s) redirects" % label)
    eq(seen, [], "body-bearing foreign requests never reach the app")
    eq(pstats()[P_REDIRECTS], len(probes) + len(body_probes), "body redirects counted")

    # The portal page and other local routes reach the app, including bodies.
    out = exchange(owner, "GET", "/portal", "192.168.4.1")
    check(out.startswith(b"HTTP/1.1 200 OK\r\n") and out.endswith(b"APP:/portal"),
          "portal route reaches app")
    out = exchange(owner, "GET", "/data", "192.168.4.1:80")
    check(out.startswith(b"HTTP/1.1 200 OK\r\n") and out.endswith(b"APP:/data"),
          "other local app route reaches app")
    out = exchange(owner, "POST", "/data", "192.168.4.1", "Content-Length: 3\r\n", b"xyz")
    check(out.startswith(b"HTTP/1.1 200 OK\r\n") and out.endswith(b"APP:/data"),
          "POST app route reaches app")
    out = exchange(owner, "POST", "/data", "192.168.4.1",
                   "Transfer-Encoding: chunked\r\n", b"3\r\nxyz\r\n0\r\n\r\n")
    check(out.startswith(b"HTTP/1.1 200 OK\r\n") and out.endswith(b"APP:/data"),
          "chunked POST app route reaches app")
    eq(seen, [("GET", "/portal"), ("GET", "/data"), ("POST", "/data"),
              ("POST", "/data")], "app requests delivered")

    # Leaving portal mode stops probe interception; the app sees the request.
    owner.run(lambda: srv.portal(None))
    out = exchange(owner, "GET", "/generate_204", "connectivitycheck.gstatic.com")
    check(out.startswith(b"HTTP/1.1 200 OK\r\n") and out.endswith(b"APP:/generate_204"),
          "probe passes to app after disable")
    eq(seen[-1], ("GET", "/generate_204"), "app got probe after disable")

    # With path "/", the direct local landing is the app page.
    owner.run(lambda: srv.portal("/"))
    out = exchange(owner, "GET", "/", "192.168.4.1")
    check(out.startswith(b"HTTP/1.1 200 OK\r\n") and out.endswith(b"APP:/"),
          "root portal path serves app at direct address")
    out = exchange(owner, "GET", "/generate_204", "connectivitycheck.gstatic.com")
    eq(out, b"HTTP/1.1 302 Found\r\nLocation: http://192.168.4.1/\r\n"
            b"Content-Length: 0\r\nConnection: close\r\n\r\n",
       "root portal redirect")
    owner.run(lambda: srv.portal(None))
    srv.close()
    zt.step()


def case_dhcp_dns_lifecycle():
    fresh()
    owner = Owner().start(lambda e: None)
    zt.ap(True, 0, 1)
    srv = owner.run(lambda: znet.http_listen(port=80, clients=2))

    def has_dns(msg):
        return b"\x06\x04" + DNS_BYTES in msg

    # Ordinary mode: no DHCP DNS option, no DNS listener, no answer.
    check(not has_dns(zt.dhcp_offer()), "offer omits DNS before enable")
    check(not has_dns(zt.dhcp_request()), "ACK omits DNS before enable")
    check(not has_dns(zt.dhcp_renew()), "renewal omits DNS before enable")
    eq(zt.dns_query(1), b"", "no AP DNS answer before enable")
    eq(zt.dns_query(2), b"", "no station DNS answer before enable")

    owner.run(lambda: srv.portal("/portal"))
    first_seq = svc()[S_LAST_SEQ]
    check(first_seq != 0, "fresh identity sequence")
    check(has_dns(zt.dhcp_offer()), "offer includes DNS after enable")
    check(b"\x72" not in zt.dhcp_offer(), "no DHCP option 114")
    check(has_dns(zt.dhcp_request()), "ACK includes DNS after enable")
    check(has_dns(zt.dhcp_renew()), "renewal picks up DNS after enable")
    eq(zt.dns_query(1), DNS_BYTES, "AP netif gets local DNS answer")
    eq(zt.dns_query(2), b"", "station netif gets no DNS answer")

    # Disable: renewal and new offers omit the option and DNS stops.
    owner.run(lambda: srv.portal(None))
    check(not has_dns(zt.dhcp_renew()), "renewal omits DNS after disable")
    check(not has_dns(zt.dhcp_request()), "ACK omits DNS after disable")
    check(not has_dns(zt.dhcp_offer()), "offer omits DNS after disable")
    eq(zt.dns_query(1), b"", "no AP DNS answer after disable")
    eq(zt.dns_query(2), b"", "no station DNS answer after disable")
    assert_released("disable lifecycle")

    # Re-enable uses a newer identity sequence and works again.
    zt.dhcp_release()
    owner.run(lambda: srv.portal("/portal"))
    check(svc()[S_LAST_SEQ] != first_seq and svc()[S_LAST_SEQ] != 0,
          "identity sequence fresh on re-enable")
    check(has_dns(zt.dhcp_offer()), "offer includes DNS after re-enable")
    eq(zt.dns_query(1), DNS_BYTES, "AP DNS answer after re-enable")
    owner.run(lambda: srv.portal(None))
    srv.close()
    zt.step()


def case_teardown_on_each_trigger():
    # Explicit Server.portal(None).
    owner, srv, _ = make_portal("/portal")
    owner.run(lambda: srv.portal(None))
    assert_released("portal(None)")
    check(pstats()[P_TEARDOWNS] >= 1, "teardown counted")
    eq(pstats()[P_SERVER_CLOSE], 0, "explicit disable is not a server close")
    srv.close()
    zt.step()

    # Server close.
    owner, srv, _ = make_portal("/portal")
    srv.close()
    assert_released("server close")
    eq(pstats()[P_SERVER_CLOSE], 1, "server close trigger counted")
    zt.step()

    # Owner stop.
    owner, srv, _ = make_portal("/portal")
    zt.owner_stopped(0, 1)
    assert_released("owner stop")
    eq(pstats()[P_OWNER_STOP], 1, "owner stop trigger counted")
    srv.close()
    zt.step()

    # Mode switch to station, and AP off/stopping.
    owner, srv, _ = make_portal("/portal")
    zt.publish(1, 2, 0, 7, 2, 0)  # station, up, same epoch
    assert_released("station mode switch")
    eq(pstats()[P_LINK_TEAR], 1, "link teardown counted")

    owner.run(lambda: srv.portal("/portal"))
    zt.publish(2, 5, 2, 7, 3, 0)  # hotspot stopping
    assert_released("hotspot stopping")
    srv.close()
    zt.step()

    # Interface epoch change.
    owner, srv, _ = make_portal("/portal")
    zt.publish(2, 2, 0, 7, 2, 0)
    check(svc()[S_DNS_EN], "same-epoch hotspot keeps portal")
    zt.publish(2, 2, 0, 8, 3, 0)  # new interface epoch
    assert_released("interface epoch change")
    srv.close()
    zt.step()

    # Shutdown and reset.
    owner, srv, _ = make_portal("/portal")
    zt.shutdown()
    assert_released("shutdown")
    zt.reset()
    fresh()
    owner, srv, _ = make_portal("/portal")
    zt.portal_reset()
    assert_released("reset")
    eq(svc()[S_PORT_REL] >= 1, True, "reset released port 80")


def case_arguments_and_ownership():
    fresh()
    owner = Owner().start(lambda e: None)
    other = Owner(1, 1).start(lambda e: None)
    zt.ap(True, 0, 1)
    srv = owner.run(lambda: znet.http_listen(port=80, clients=1))

    # A foreign instance cannot portal the server.
    def foreign_enable():
        return srv.portal("/portal")

    raises_errno(EBADF, other.run, foreign_enable)
    raises_errno(EBADF, other.run, lambda: srv.portal(None))
    check(svc()[S_PORT_ACQ] == 0, "foreign call touched no service")

    # Argument types and defaults.
    raises(TypeError, owner.run, lambda: srv.portal(42))
    raises(TypeError, owner.run, lambda: srv.portal(["x"]))
    owner.run(lambda: srv.portal(path="/portal"))
    check(svc()[S_DNS_EN], "keyword path accepted and enabled")
    owner.run(lambda: srv.portal(None))
    assert_released("keyword disable")
    owner.run(lambda: srv.portal())
    check(svc()[S_DNS_EN], "default path is /")
    owner.run(lambda: srv.portal(path=None))
    assert_released("keyword disable None")
    owner.run(lambda: srv.portal(None))  # idempotent
    assert_released("idempotent disable")

    # Closed server is refused.
    srv.close()
    zt.step()
    raises_errno(EBADF, owner.run, lambda: srv.portal("/portal"))


def case_rollback_every_step():
    # Port 80 conflict: no earlier step to release.
    owner, srv, seen = make_server()
    zt.fault(1, True)
    raises_errno(EADDRINUSE, owner.run, lambda: srv.portal("/portal"))
    zt.fault(1, False)
    assert_released("port conflict")
    assert_probes_disarmed(owner, seen, "port conflict")
    t = svc()
    eq((t[S_PORT_ACQ], t[S_DNS_OPEN], t[S_DHCP_CALLS]), (1, 0, 0), "port conflict made no later call")
    eq(pstats()[P_ROLLBACKS], 1, "port conflict rollback counted")
    eq(pstats()[P_ENABLES], 0, "port conflict did not enable")
    srv.close()
    zt.step()

    # Every DNS open failure class releases port 80 before DHCP is touched.
    dns_failures = [
        (ZN_BUSY, EADDRINUSE, "DNS BUSY"),
        (ZN_WOULD_BLOCK, EADDRINUSE, "DNS WOULD_BLOCK"),
        (ZN_INVALID, EINVAL, "DNS INVALID"),
        (ZN_STALE, EIO, "DNS STALE"),
        (ZN_IO, EIO, "DNS IO"),
    ]
    for status, errno_code, label in dns_failures:
        owner, srv, seen = make_server()
        zt.dns_fault(status)
        raises_errno(errno_code, owner.run, lambda: srv.portal("/portal"))
        zt.dns_fault(0)
        t = svc()
        check(t[S_PORT_ACQ] == 1 and t[S_PORT_REL] == 1, label + ": port acquired then released")
        check(t[S_DNS_OPEN] == 1, label + ": DNS open attempted")
        eq(t[S_DHCP_CALLS], 0, label + ": DHCP not reached")
        assert_released(label)
        assert_probes_disarmed(owner, seen, label)
        eq(pstats()[P_ROLLBACKS], 1, label + ": rollback counted")
        eq(pstats()[P_ENABLES], 0, label + ": did not enable")
        srv.close()
        zt.step()

    # DHCP failure releases DNS and port 80.
    owner, srv, seen = make_server()
    zt.fault(3, True)
    raises_errno(EIO, owner.run, lambda: srv.portal("/portal"))
    zt.fault(3, False)
    t = svc()
    check(t[S_PORT_ACQ] == 1 and t[S_PORT_REL] == 1, "DHCP failure released port")
    check(t[S_DNS_OPEN] == 1 and t[S_DNS_CLOSE] == 1, "DHCP failure closed DNS")
    eq(t[S_DHCP_CALLS], 1, "DHCP on attempted once")
    assert_released("DHCP failure")
    assert_probes_disarmed(owner, seen, "DHCP failure")
    eq(pstats()[P_ROLLBACKS], 1, "DHCP failure rollback counted")
    srv.close()
    zt.step()

    # Probe configure failure releases DHCP DNS, DNS and port 80.
    owner, srv, seen = make_server()
    zt.fail_configure(-1)
    raises_errno(EINVAL, owner.run, lambda: srv.portal("/portal"))
    t = svc()
    check(t[S_PORT_ACQ] == 1 and t[S_PORT_REL] == 1, "configure failure released port")
    check(t[S_DNS_OPEN] == 1 and t[S_DNS_CLOSE] == 1, "configure failure closed DNS")
    eq(t[S_DHCP_CALLS], 2, "configure failure turned DHCP DNS on then off")
    assert_released("probe configure failure")
    assert_probes_disarmed(owner, seen, "probe configure failure")
    eq(pstats()[P_ROLLBACKS], 1, "configure failure rollback counted")
    eq(pstats()[P_ENABLES], 0, "configure failure did not enable")
    srv.close()
    zt.step()


def case_epoch_change_before_dns_open():
    owner, srv, seen = make_server()
    zt.epoch_on_port(8)
    raises_errno(EIO, owner.run, lambda: srv.portal("/portal"))
    assert_released("epoch change before DNS open")
    assert_probes_disarmed(owner, seen, "epoch change before DNS open")
    t = svc()
    check(t[S_PORT_ACQ] == 1 and t[S_PORT_REL] == 1, "epoch change released port")
    eq(t[S_DNS_EN], False, "stale DNS identity was refused")
    eq(t[S_DHCP_CALLS], 0, "epoch change never reached DHCP")
    eq(pstats()[P_ROLLBACKS], 1, "epoch change rollback counted")
    eq(pstats()[P_ENABLES], 0, "epoch change did not enable")

    # The rolled-back port is free and enable succeeds in the current epoch.
    owner.run(lambda: srv.portal("/portal"))
    check(svc()[S_PORT_HELD] and svc()[S_DNS_EN], "enable succeeds in the current epoch")
    owner.run(lambda: srv.portal(None))
    assert_released("disable after epoch re-enable")
    srv.close()
    zt.step()


def case_finaliser_teardown():
    owner, srv, seen = make_server()
    owner.run(lambda: srv.portal("/portal"))
    t = svc()
    check(t[S_PORT_HELD] and t[S_DNS_EN] and t[S_DHCP_DNS], "portal active before drop")

    # Drop the wrapper only: Server.__del__ must run the finaliser teardown
    # (including its own znpt_step) without a close() or a later core step.
    srv = None
    gc.collect()
    gc.collect()
    assert_released("server finaliser")
    eq(pstats()[P_SERVER_CLOSE], 1, "server finaliser trigger counted")
    eq(pstats()[P_TEARDOWNS], 1, "server finaliser teardown counted")


def case_service_runs_on_core0():
    fresh()
    owner = Owner().start(lambda e: None)
    zt.ap(True, 0, 1)
    srv = owner.run(lambda: znet.http_listen(port=80, clients=2))
    eq(zt.offcore(), 0, "no service callbacks before enable")

    # Enable and disable from the core 0 foreground dispatcher.
    owner.run(lambda: srv.portal("/portal"))
    check(svc()[S_PORT_HELD] and svc()[S_DNS_EN], "enable on core 0")
    eq(zt.offcore(), 0, "enable service calls ran on core 0")
    owner.run(lambda: srv.portal(None))
    assert_released("core 0 disable")
    eq(zt.offcore(), 0, "disable service calls ran on core 0")

    # An off-core portal call is refused before touching the service.
    raises(RuntimeError, zt.call_core, 0, 1, 1, lambda ctx: srv.portal("/portal"))
    eq(pstats()[P_ENABLES], 1, "off-core enable did not run")
    eq(zt.offcore(), 0, "off-core enable made no service call")
    assert_released("off-core enable refusal")

    # Close from core 1 defers its teardown to the next core 0 step.
    owner.run(lambda: srv.portal("/portal"))
    eq(zt.offcore(), 0, "re-enable service calls ran on core 0")
    zt.call_core(0, 1, 1, lambda ctx: srv.close())
    eq(zt.offcore(), 0, "off-core close ran no service callback")
    check(svc()[S_PORT_HELD] and svc()[S_DNS_EN], "off-core close deferred teardown")
    check(zt.pending(), "off-core close marks a step pending")
    zt.step()
    assert_released("close deferred to core 0 step")
    eq(zt.offcore(), 0, "close teardown ran on core 0")

    # A finaliser that runs on core 1 likewise defers to the next core 0 step.
    srv = owner.run(lambda: znet.http_listen(port=80, clients=2))
    owner.run(lambda: srv.portal("/portal"))
    check(svc()[S_PORT_HELD] and svc()[S_DNS_EN], "second server portal active")
    zt.core(1)
    srv = None
    gc.collect()
    gc.collect()
    zt.core(0)
    eq(zt.offcore(), 0, "off-core finaliser ran no service callback")
    check(svc()[S_PORT_HELD] and svc()[S_DNS_EN], "off-core finaliser deferred teardown")
    check(zt.pending(), "off-core finaliser marks a step pending")
    zt.step()
    assert_released("finaliser deferred to core 0 step")
    eq(zt.offcore(), 0, "finaliser teardown ran on core 0")


CASES = [
    case_enable_and_rollback,
    case_rollback_every_step,
    case_epoch_change_before_dns_open,
    case_probes_fixed_local_url,
    case_dhcp_dns_lifecycle,
    case_teardown_on_each_trigger,
    case_finaliser_teardown,
    case_service_runs_on_core0,
    case_arguments_and_ownership,
]

for case in CASES:
    CASE[0] = case.__name__
    try:
        case()
    except Exception as e:  # noqa: BLE001
        print("FAIL %s" % CASE[0][5:])
        print("  %r" % (e,))
        if hasattr(sys, "print_exception"):
            sys.print_exception(e)
        sys.exit(1)
    print("case_%s: ok" % CASE[0][5:])
print("portal: ok")
