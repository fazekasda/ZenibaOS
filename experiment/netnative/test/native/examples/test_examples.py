# SPDX-License-Identifier: Apache-2.0
# N61: the TCP and UDP example apps (experiment/netnative/examples/tcp and
# udp) on the unix port (variant zeniba-netexamples). The loader is the staged
# copy with patches/n60-guest-resolver.patch, so `import socket, select` binds
# to the managed N57/N58 modules; `znet` is the real N14 modznet binding over
# the N14 runtime fixture; the service is the N57 model in zstest.c. Prints
# "case_<name>: ok" for each case and "examples: ok" last.
import sys
import time

import _zltest as zl
import _zngtest as zz
import _zntest as zt
import _zstest as zs

if sys.implementation._build != "zeniba-netexamples":
    raise SystemExit("wrong port: " + sys.implementation._build)

FG, GEN = 0, 1
BASE = sys.argv[1]
CASE = ["start"]

# Service error codes, znet_socket.h.
E_ADDRINUSE = 8
E_NOMEM = 9
E_CONNRESET = 10

PEER1 = b"\x0a\x00\x00\x11"
PEER2 = b"\x0a\x00\x00\x12"
PEER3 = b"\x0a\x00\x00\x13"
PEER1_NAME = "10.0.0.17"
PEER2_NAME = "10.0.0.18"
PEER3_NAME = "10.0.0.19"
GROUP = bytes((239, 0, 0, 1))
TCP_PORT = 7000
UDP_PORT = 7001


class Fail(Exception):
    pass


def check(cond, what):
    if not cond:
        raise Fail("%s: %s" % (CASE[0], what))


def eq(a, b, what):
    if a != b:
        raise Fail("%s: %s: %r != %r" % (CASE[0], what, a, b))


def clean():
    zl.reset()
    zt.reset()
    zs.reset()
    zz.reset()
    zs.service(True)
    zl.bind(FG)
    zt.launch(FG, GEN)


def launch(root, call_start=True):
    zl.bind(FG)
    zl.new(FG, BASE + "/" + root)
    m = zl.entry(FG, "main.py")
    if call_start:
        zt.call(FG, GEN, m.start)
    return m


def link_up(m):
    zt.publish(1, 2, 0, 1, 1, 0)  # STATION, PHASE_UP, epoch 1, sequence 1
    return zt.dispatch(FG)


def sockets_of(m):
    out = []
    if m.S.get("listener") is not None:
        out.append(m.S["listener"])
    for client in m.S.get("clients", []):
        out.append(client["sock"])
    if m.S.get("sock") is not None:
        out.append(m.S["sock"])
    return out


class Rig:
    """Tracks the app's socket resources and delivers a ready notification."""

    def __init__(self):
        self.tracked = {}

    def sync(self, m):
        active = {}
        for sock in sockets_of(m):
            resource = sock.resource
            if resource is not None:
                active[resource[0]] = resource[1]
        for idx, seq in list(self.tracked.items()):
            if active.get(idx) != seq:
                zt.untrack(FG, GEN, idx, seq)
                del self.tracked[idx]
        for idx, seq in active.items():
            if idx not in self.tracked and zt.track(FG, GEN, idx, seq) == 0:
                self.tracked[idx] = seq

    def turn(self, m):
        self.sync(m)
        for idx, seq in list(self.tracked.items()):
            zt.ready(FG, GEN, idx, seq, 1)
        return zt.dispatch(FG)


def tcp_up():
    clean()
    m = launch("tcp")
    rig = Rig()
    check(m.S["listener"] is None, "no listener before the link is up")
    eq(zt.dispatch(FG), 0, "no callback before a notification")
    eq(zs.calls("open") + zs.calls("bind") + zs.calls("listen"), 0, "no socket before link")
    eq(link_up(m), 1, "link-ready callback")
    check(m.S["listener"] is not None and m.S["poller"] is not None, "listener set up")
    eq(zs.live(), 1, "one live resource")
    rig.sync(m)
    return m, rig


def client_at(m, addr):
    for client in m.S["clients"]:
        if client["addr"] == addr:
            return client
    return None


def case_seam_imports():
    clean()
    m = launch("tcp", call_start=False)
    check(hasattr(m.socket, "socket") and hasattr(m.socket, "getaddrinfo"), "tcp socket module")
    check(hasattr(m.select, "poll") and hasattr(m.znet, "watch"), "tcp select and znet modules")
    clean()
    m = launch("udp", call_start=False)
    check(hasattr(m.socket, "IP_ADD_MEMBERSHIP"), "udp socket module")
    check(hasattr(m.select, "poll") and hasattr(m.znet, "events"), "udp select and znet modules")


def case_tcp_echo_short_writes():
    m, rig = tcp_up()
    check(zs.peer_connect(TCP_PORT, PEER1, 4001), "peer queued")
    eq(rig.turn(m), 1, "accept callback")
    eq(len(m.S["clients"]), 1, "one client")
    client = m.S["clients"][0]
    eq(client["addr"], (PEER1_NAME, 4001), "accepted peer address")
    idx = client["sock"].resource[0]
    payload = bytes((i * 7 + 3) & 0xFF for i in range(300))
    zs.set_window(idx, 5)
    eq(zs.peer_send(idx, payload), len(payload), "peer queued the payload")
    eq(rig.turn(m), 1, "read callback")
    got = zs.peer_read(idx)
    check(0 < len(got) < len(payload), "the first send was short")
    turns = 0
    while len(got) < len(payload):
        turns += 1
        check(turns < 400, "echo finished")
        eq(rig.turn(m), 1, "writable callback")
        got += zs.peer_read(idx)
    eq(got, payload, "exact bytes echoed")
    eq(bytes(client["out"]), b"", "unsent tail drained")
    check(turns >= 1, "more than one writable turn")


def case_tcp_several_peers():
    m, rig = tcp_up()
    peers = ((PEER1, 4001), (PEER2, 4002), (PEER3, 4003))
    for ip, port in peers:
        check(zs.peer_connect(TCP_PORT, ip, port), "peer queued")
    eq(rig.turn(m), 1, "accept callback")
    eq(len(m.S["clients"]), 3, "three clients accepted")
    payloads = {}
    for ip, port in peers:
        name = "%d.%d.%d.%d" % (ip[0], ip[1], ip[2], ip[3])
        payloads[(name, port)] = bytes((port + i) & 0xFF for i in range(120 + port - 4000))
        client = client_at(m, (name, port))
        check(client is not None, "client for %s:%d" % (name, port))
        idx = client["sock"].resource[0]
        eq(zs.peer_send(idx, payloads[(name, port)]), len(payloads[(name, port)]), "peer payload")
    got = dict((addr, b"") for addr in payloads)
    for _ in range(100):
        if all(len(got[addr]) == len(payloads[addr]) for addr in payloads):
            break
        eq(rig.turn(m), 1, "echo turn")
        for client in list(m.S["clients"]):
            idx = client["sock"].resource[0]
            got[client["addr"]] += zs.peer_read(idx)
    for addr, payload in payloads.items():
        eq(got[addr], payload, "bytes for %s" % (addr,))


def case_tcp_eof_and_reset():
    m, rig = tcp_up()
    check(zs.peer_connect(TCP_PORT, PEER1, 4001), "first peer queued")
    check(zs.peer_connect(TCP_PORT, PEER2, 4002), "second peer queued")
    eq(rig.turn(m), 1, "accept callback")
    eq(len(m.S["clients"]), 2, "two clients")
    gone = client_at(m, (PEER1_NAME, 4001))
    kept = client_at(m, (PEER2_NAME, 4002))
    check(gone is not None and kept is not None, "both clients")
    # EOF with nothing to flush closes at once.
    gone_idx = gone["sock"].resource[0]
    zs.peer_fin(gone_idx)
    eq(rig.turn(m), 1, "EOF callback")
    check(client_at(m, (PEER1_NAME, 4001)) is None, "EOF client closed")
    eq(zs.live(), 2, "listener and the other client remain")
    rig.sync(m)
    # A reset while an unsent tail waits closes the client too.
    kept_idx = kept["sock"].resource[0]
    zs.set_window(kept_idx, 0)
    zs.peer_send(kept_idx, b"reset-data")
    eq(rig.turn(m), 1, "read callback")
    check(len(kept["out"]) == len(b"reset-data"), "tail waiting for writable")
    zs.peer_reset(kept_idx, E_CONNRESET)
    eq(rig.turn(m), 1, "reset callback")
    check(client_at(m, (PEER2_NAME, 4002)) is None, "reset client closed")
    eq(zs.live(), 1, "only the listener remains")
    rig.sync(m)
    eq(sorted(rig.tracked.keys()), [m.S["listener"].resource[0]], "only the listener tracked")


def case_tcp_eagain_bound():
    m, rig = tcp_up()
    check(zs.peer_connect(TCP_PORT, PEER1, 4001), "peer queued")
    eq(rig.turn(m), 1, "accept callback")
    client = m.S["clients"][0]
    idx = client["sock"].resource[0]
    payload = b"abcdef"
    zs.set_window(idx, 0)
    eq(zs.peer_send(idx, payload), len(payload), "peer payload")
    before = zs.calls("send")
    eq(rig.turn(m), 1, "read callback")
    eq(zs.calls("send") - before, 1, "one send attempt on EAGAIN")
    eq(bytes(client["out"]), payload, "tail kept after EAGAIN")
    zs.set_window(idx, 100)
    eq(rig.turn(m), 1, "writable callback")
    eq(zs.peer_read(idx), payload, "tail echoed after writable")
    eq(bytes(client["out"]), b"", "tail drained")


def case_tcp_idle_deadline():
    m, rig = tcp_up()
    m.IDLE_MS = 50
    check(zs.peer_connect(TCP_PORT, PEER1, 4001), "stalled peer queued")
    check(zs.peer_connect(TCP_PORT, PEER2, 4002), "active peer queued")
    eq(rig.turn(m), 1, "accept callback")
    stalled = client_at(m, (PEER1_NAME, 4001))
    active = client_at(m, (PEER2_NAME, 4002))
    check(stalled is not None and active is not None, "both clients")
    stalled_idx = stalled["sock"].resource[0]
    active_idx = active["sock"].resource[0]
    # The stalled peer never reads: its window stays empty and the tail waits.
    zs.set_window(stalled_idx, 0)
    eq(zs.peer_send(stalled_idx, b"stalled"), len(b"stalled"), "stalled payload queued")
    eq(rig.turn(m), 1, "stalled read callback")
    eq(bytes(stalled["out"]), b"stalled", "stalled tail waiting")
    # The active peer echoes before the deadline.
    eq(zs.peer_send(active_idx, b"before"), len(b"before"), "active payload queued")
    eq(rig.turn(m), 1, "active callback")
    eq(zs.peer_read(active_idx), b"before", "active echoed before deadline")
    time.sleep_ms(100)
    # The active peer makes progress in the same callback that expires the stalled one.
    eq(zs.peer_send(active_idx, b"after"), len(b"after"), "second active payload queued")
    eq(rig.turn(m), 1, "deadline callback")
    check(client_at(m, (PEER1_NAME, 4001)) is None, "stalled peer closed after deadline")
    check(client_at(m, (PEER2_NAME, 4002)) is not None, "active peer kept")
    eq(zs.peer_read(active_idx), b"after", "active echoed after deadline")
    eq(bytes(active["out"]), b"", "active tail drained")
    eq(zs.live(), 2, "listener and active client remain")
    rig.sync(m)
    eq(sorted(rig.tracked.keys()), sorted([m.S["listener"].resource[0], active_idx]),
       "only the listener and active peer tracked")


def setup_fails(root, op, code, what):
    clean()
    m = launch(root)
    zs.force(op, -code)
    try:
        link_up(m)
    except OSError:
        pass
    else:
        raise Fail("%s: %s not reported" % (CASE[0], what))
    check(m.S.get("listener") is None and m.S.get("sock") is None, what + ": no socket kept")
    check(m.S.get("poller") is None and m.S.get("clients", []) == [], what + ": no poller kept")
    eq(zs.live(), 0, what + ": no leaked socket")
    eq(zs.mcast(), (0, 0, 0, 0), what + ": no membership left")


def case_setup_failure_cleanup():
    setup_fails("tcp", "bind", E_ADDRINUSE, "TCP bind failure")
    setup_fails("tcp", "listen", E_NOMEM, "TCP listen failure")
    setup_fails("udp", "bind", E_ADDRINUSE, "UDP bind failure")
    setup_fails("udp", "option", E_NOMEM, "UDP join failure")


def case_udp_unicast_and_multicast():
    clean()
    m = launch("udp")
    eq(zt.dispatch(FG), 0, "no callback before a notification")
    eq(link_up(m), 1, "link-ready callback")
    sock = m.S["sock"]
    check(sock is not None and m.S["poller"] is not None, "UDP socket set up")
    eq(zs.mcast(), (1, 1, 1, 0), "one membership, one join")
    eq(zs.mcast_uses(GROUP), 1, "group joined")
    eq(zs.live(), 1, "one live resource")
    rig = Rig()
    rig.sync(m)
    idx = sock.resource[0]
    check(zs.inject(UDP_PORT, PEER1, 5001, b"hello"), "unicast queued")
    eq(rig.turn(m), 1, "unicast callback")
    eq(zs.sent(idx), [(PEER1, 5001, b"hello")], "unicast echoed")
    check(zs.inject(UDP_PORT, PEER2, 5002, b"multi", GROUP), "multicast queued")
    check(zs.inject(UDP_PORT, PEER3, 5003, b""), "empty unicast queued")
    eq(rig.turn(m), 1, "multicast callback")
    eq(zs.sent(idx), [
        (PEER1, 5001, b"hello"),
        (PEER2, 5002, b"multi"),
        (PEER3, 5003, b""),
    ], "multicast and zero-length datagrams echoed")
    before = zs.calls("option")
    zt.call(FG, GEN, lambda ctx: m.stop())
    eq(zs.calls("option") - before, 1, "stop leaves the group explicitly")
    eq(zs.mcast(), (0, 0, 1, 1), "membership released and leave counted")
    eq(zs.live(), 0, "socket closed")
    eq(zt.state(FG, GEN)[2], None, "watch unwound")
    zt.publish(1, 2, 0, 2, 2, 0)
    eq(zt.dispatch(FG), 0, "no callback after stop")


def case_no_busy_loop():
    N = 50
    # TCP: idle notifications poll once and do no I/O.
    m, rig = tcp_up()
    listener = m.S["listener"]
    lres = listener.resource
    eq(zt.dispatch(FG), 0, "no TCP callback without a notification")
    p0 = zs.calls("poll")
    io0 = zs.calls("accept") + zs.calls("recv") + zs.calls("send")
    for i in range(N):
        before = zs.calls("poll")
        zt.ready(FG, GEN, lres[0], lres[1], 1)
        eq(zt.dispatch(FG), 1, "idle TCP callback")
        eq(zs.calls("poll") - before, 1, "one poll pass per idle callback")
        eq(zt.dispatch(FG), 0, "no callback between notifications")
    eq(zs.calls("poll") - p0, N, "bounded poll calls over idle callbacks")
    eq(zs.calls("accept") + zs.calls("recv") + zs.calls("send") - io0, 0, "no TCP I/O while idle")
    # UDP: the same, and no datagram service call while idle.
    clean()
    m = launch("udp")
    eq(link_up(m), 1, "udp link-ready")
    sock = m.S["sock"]
    sres = sock.resource
    rig = Rig()
    rig.sync(m)
    eq(zt.dispatch(FG), 0, "no UDP callback without a notification")
    p0 = zs.calls("poll")
    io0 = zs.calls("recvfrom") + zs.calls("sendto")
    for i in range(N):
        before = zs.calls("poll")
        zt.ready(FG, GEN, sres[0], sres[1], 1)
        eq(zt.dispatch(FG), 1, "idle UDP callback")
        eq(zs.calls("poll") - before, 1, "one UDP poll pass per idle callback")
        eq(zt.dispatch(FG), 0, "no UDP callback between notifications")
    eq(zs.calls("poll") - p0, N, "bounded UDP poll calls over idle callbacks")
    eq(zs.calls("recvfrom") + zs.calls("sendto") - io0, 0, "no UDP I/O while idle")


CASES = (
    ("seam_imports", case_seam_imports),
    ("tcp_echo_short_writes", case_tcp_echo_short_writes),
    ("tcp_several_peers", case_tcp_several_peers),
    ("tcp_eof_and_reset", case_tcp_eof_and_reset),
    ("tcp_eagain_bound", case_tcp_eagain_bound),
    ("tcp_idle_deadline", case_tcp_idle_deadline),
    ("setup_failure_cleanup", case_setup_failure_cleanup),
    ("udp_unicast_and_multicast", case_udp_unicast_and_multicast),
    ("no_busy_loop", case_no_busy_loop),
)

for name, fn in CASES:
    CASE[0] = name
    try:
        fn()
    except Fail as e:
        print("FAIL", str(e))
        sys.exit(1)
    except Exception as e:  # noqa: BLE001
        print("FAIL %s: unexpected %r" % (name, e))
        sys.exit(1)
    print("case_%s: ok" % name)

zl.reset()
print("examples: ok")
