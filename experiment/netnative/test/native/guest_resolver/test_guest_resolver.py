# SPDX-License-Identifier: Apache-2.0
# N60: the guest resolver seam on the unix port (variant zeniba-netguest).
# The loader is the staged copy with patches/n60-guest-resolver.patch, the
# N23 resolver is the real firmware/net/resolver.c over a scripted DNS client
# in zngtest.c, and the managed modules are the real N59/N57/N58 module globals.
# Prints "case_<name>: ok" for each case and "guest resolver: ok" last.
import os
import sys

import _zltest as zl
import _zngtest as zz

if sys.implementation._build != "zeniba-netguest":
    raise SystemExit("wrong port: " + sys.implementation._build)

FG, WORKER = 0, 1
EIO, EAGAIN, ENODEV, EINVAL = 5, 11, 19, 22
EOPNOTSUPP, EAFNOSUPPORT = 95, 97

BASE = sys.argv[1]
CASE = ["start"]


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


def mkdirs(path):
    part = ""
    for c in path.split("/")[1:]:
        part += "/" + c
        try:
            os.mkdir(part)
        except OSError:
            pass


def write(rel, text):
    path = BASE + "/" + rel
    mkdirs(path.rsplit("/", 1)[0])
    with open(path, "w") as f:
        f.write(text)


def call(slot, fn, *args):
    zl.bind(slot)
    try:
        return fn(*args)
    finally:
        zl.bind(None)


def clean():
    zl.reset()
    zz.reset()


def context(slot, root):
    zl.new(slot, BASE + "/" + root)


def entry(slot, name="main.py"):
    return zl.entry(slot, name)


STANDARD = """
import network
import socket
import select
import usocket
import uselect
import _znet_poll as native_poll
import _znet_socket as native_socket
NATIVE = (socket.socket is native_socket.socket, select.poll is native_poll.poll)
NEEDED = tuple(hasattr(socket.socket, n) for n in
               ("bind", "listen", "accept", "connect", "send", "recv", "sendto",
                "recvfrom", "setblocking", "setsockopt", "getsockname", "close"))
WLAN_NEEDED = tuple(hasattr(network.WLAN, n) for n in
                    ("active", "isconnected", "status", "config", "ifconfig",
                     "ipconfig", "connect", "disconnect", "scan_start", "scan"))
CONSTANTS = (network.STA_IF, network.AP_IF, network.WLAN.IF_STA, network.WLAN.IF_AP,
             network.STAT_IDLE, network.STAT_CONNECTING, network.STAT_CONNECT_NO_IP,
             network.STAT_GOT_IP, network.STAT_CONNECT_FAIL, network.STAT_NO_AP_FOUND,
             network.STAT_WRONG_PASSWORD, network.SEC_OPEN, network.SEC_WPA_WPA2,
             network.SEC_WPA3, network.SEC_WPA2_WPA3, network.SEC_UNKNOWN,
             network.PM_NONE, network.PM_PERFORMANCE, network.PM_POWERSAVE)
ALIASES = (usocket is socket, uselect is select)
NAMES = (network.__name__, socket.__name__, select.__name__, usocket.__name__, uselect.__name__)
SOCKET_CONSTANTS = (socket.AF_INET, socket.AF_INET6, socket.SOCK_STREAM, socket.SOCK_DGRAM,
                    socket.IPPROTO_TCP, socket.IPPROTO_UDP)
SELECT_CONSTANTS = (select.POLLIN, select.POLLOUT, select.POLLERR, select.POLLHUP,
                    select.POLLNVAL)
def gai(host, port, *args):
    return socket.getaddrinfo(host, port, *args)
"""

SHADOW = """
import network
import socket
import select
import usocket
import uselect
SHADOWED = (getattr(network, "SHADOWED", False),
            getattr(socket, "SHADOWED", False),
            getattr(select, "SHADOWED", False),
            getattr(usocket, "SHADOWED", False),
            getattr(uselect, "SHADOWED", False))
NAMES = (network.__name__, socket.__name__, select.__name__, usocket.__name__, uselect.__name__)
USOCKET_HAS_SOCKET = hasattr(usocket, "socket") and hasattr(usocket, "getaddrinfo")
USELLECT_HAS_POLL = hasattr(uselect, "poll")
"""

ISOLATED = """
import helper
import network
import socket
import select
import socket as socket2
NET, SOCK, SEL = network, socket, select
SAME_SOCKET = socket is socket2
def helper_values():
    return helper.VALUES
"""

NAMES = """
import socket
def gai(host, port, *args):
    return socket.getaddrinfo(host, port, *args)
"""

write("std/main.py", STANDARD)
write("shadow/network.py", "SHADOWED = True\n")
write("shadow/socket.py", "SHADOWED = True\n")
write("shadow/select.py", "SHADOWED = True\n")
write("shadow/usocket.py", "SHADOWED = True\n")
write("shadow/uselect.py", "SHADOWED = True\n")
write("shadow/main.py", SHADOW)
write("iso/helper.py", "VALUES = []\n")
write("iso/main.py", ISOLATED)
write("names/main.py", NAMES)


def case_standard_imports():
    clean()
    context(FG, "std")
    context(WORKER, "std")
    fg = entry(FG)
    wk = entry(WORKER)
    for name, m in (("fg", fg), ("worker", wk)):
        eq(m.NAMES, ("network", "socket", "select", "socket", "select"), name + " names")
        eq(m.ALIASES, (True, True), name + " aliases")
        check(all(m.NEEDED), name + " socket methods")
        check(all(m.WLAN_NEEDED), name + " WLAN methods")
        eq(m.CONSTANTS, (0, 1, 0, 1, 0, 1, 2, 3, -1, -2, -3, 0, 0x00400006,
                         0x01000004, 0x01400004, -1, 0x11140, 0xa11140, 0xa11142), name + " WLAN constants")
        eq(m.SOCKET_CONSTANTS, (2, 10, 1,2, 6, 17), name + " socket constants")
        eq(m.SELECT_CONSTANTS, (1, 4, 8, 16, 32), name + " select constants")
    check(fg.NATIVE == (True, True) and wk.NATIVE == (True, True),
          "managed modules wrap the native socket and poll bindings")
    check(hasattr(fg, "gai") and hasattr(wk, "gai"), "getaddrinfo present in both slots")


def case_package_shadowing():
    clean()
    context(FG, "shadow")
    m = entry(FG)
    eq(m.SHADOWED, (False, True, True, False, False), "shadowing follows the pin")
    eq(m.NAMES, ("network", "socket", "select", "socket", "select"), "shadow names")
    check(m.USOCKET_HAS_SOCKET, "usocket maps to the managed socket")
    check(m.USELLECT_HAS_POLL, "uselect maps to the managed select")
    mods = zl.modules(FG)
    check(mods["socket"].SHADOWED is True and mods["select"].SHADOWED is True,
          "package modules in the cache")
    check("network" not in mods and "usocket" not in mods and "uselect" not in mods,
          "managed builtins are not package cache entries")


def case_unbound_system_imports():
    clean()
    zl.bind(None)
    import network as stock_network
    import socket as stock_socket
    import select as stock_select
    eq((stock_network.STOCK, stock_socket.STOCK, stock_select.STOCK), (1, 1, 1),
       "unbound imports return the stock modules")
    check(not hasattr(stock_socket, "getaddrinfo"), "stock socket is untouched")
    context(FG, "std")
    entry(FG)
    lk = sys.modules.get("network")
    sk = sys.modules.get("socket")
    se = sys.modules.get("select")
    check((lk is None or lk is stock_network) and (sk is None or sk is stock_socket)
          and (se is None or se is stock_select),
          "bound imports do not swap process-global modules")
    again_network, again_socket, again_select = __import__("network"), __import__("socket"), __import__("select")
    check(again_network is stock_network and again_socket is stock_socket
          and again_select is stock_select,
          "stock modules still answer unbound imports")
    check(not hasattr(again_network, "STAT_GOT_IP") and not hasattr(again_socket, "getaddrinfo"),
          "the stock modules were not replaced")
    zl.bind(None)


def case_cache_isolation():
    clean()
    context(FG, "iso")
    context(WORKER, "iso")
    fg = entry(FG)
    wk = entry(WORKER)
    check(fg.helper is not wk.helper, "package caches are per instance")
    check(fg.NET is not wk.NET and fg.SOCK is not wk.SOCK and fg.SEL is not wk.SEL,
          "managed modules are per instance")
    check(fg.SAME_SOCKET and wk.SAME_SOCKET, "a slot reuses its own managed module")
    eq(sorted(zl.modules(FG).keys()), ["helper", "main"], "only package modules in the cache")
    eq(sorted(zl.modules(WORKER).keys()), ["helper", "main"], "worker cache is separate")
    call(FG, fg.helper_values().append, "fg")
    call(WORKER, wk.helper_values().append, "wk")
    eq(fg.helper_values(), ["fg"], "foreground helper state")
    eq(wk.helper_values(), ["wk"], "worker helper state")
    old_net = fg.NET
    zl.teardown(FG)
    context(FG, "iso")
    again = entry(FG)
    check(again.NET is not old_net and again.SOCK is not fg.SOCK and again.SEL is not fg.SEL,
          "a new instance gets fresh managed modules")
    check(again.helper_values() == [], "a new instance gets a fresh package cache")
    eq(wk.helper_values(), ["wk"], "the worker cache is unchanged")


def case_numeric_lookup():
    clean()
    context(FG, "names")
    m = entry(FG)
    q0 = zz.queries()
    r0 = zz.resolver_stats()
    got = call(FG, m.gai, "10.0.0.7", 8080, 0, 1)
    eq(got, [(2, 1, 0, "", ("10.0.0.7", 8080))], "numeric IPv4 result")
    eq(zz.queries(), q0, "numeric lookup asks no DNS query")
    eq(zz.pending(), 0, "numeric lookup keeps no pending query")
    rs = zz.resolver_stats()
    check(rs["numeric"] == r0["numeric"] + 1, "N23 numeric fast path counted")
    eq(zz.stats()["started"], 0, "numeric lookup starts no pending operation")
    got = call(FG, m.gai, "10.0.0.8", 53, 2, 2)
    eq(got, [(2, 2, 0, "", ("10.0.0.8", 53))], "numeric UDP result")
    eq(zz.queries(), q0, "still no DNS query")


def case_named_lookup():
    clean()
    context(FG, "names")
    m = entry(FG)
    q0 = zz.queries()
    s0 = zz.stats()
    r0 = zz.resolver_stats()
    raises_errno(EAGAIN, call, FG, m.gai, "slow.test", 8080)
    eq(zz.queries(), q0 + 1, "the first call sends one DNS query")
    eq(zz.pending(), 1, "one DNS query waits")
    s1 = zz.stats()
    eq(s1["started"], s0["started"] + 1, "one pending operation started")
    eq(zz.resolver_stats()["started"], r0["started"] + 1, "one resolver start")
    raises_errno(EAGAIN, call, FG, m.gai, "slow.test", 8080)
    eq(zz.queries(), q0 + 1, "the retry reuses the pending query")
    eq(zz.resolver_stats()["started"], r0["started"] + 1, "the retry starts no resolver operation")
    eq(zz.stats()["retried"], s0["retried"] + 1, "the retry takes the pending operation")
    zz.complete(10, 0, 0, 42)
    eq(zz.pending(), 0, "the answer left the DNS client")
    rs = zz.resolver_stats()
    check(rs["resolved"] == r0["resolved"] + 1, "the resolver recorded one answer")
    got = call(FG, m.gai, "slow.test", 8080)
    eq(got, [(2, 1, 0, "", ("10.0.0.42", 8080))], "the pending query returns the answer")
    eq(zz.queries(), q0 + 1, "taking the answer sent no new query")
    s2 = zz.stats()
    eq(s2["resolved"], s0["resolved"] + 1, "one result built")
    got = call(FG, m.gai, "slow.test", 8080)
    eq(got, [(2, 1, 0, "", ("10.0.0.42", 8080))], "the cached answer is immediate")
    eq(zz.queries(), q0 + 1, "the cached answer sends no query")
    check(zz.stats()["immediate"] >= 1, "the cached answer completed at start")


def case_teardown_cancels():
    clean()
    context(FG, "names")
    m = entry(FG)
    raises_errno(EAGAIN, call, FG, m.gai, "cancel.test", 80)
    eq(zz.resolver_stats()["started"], 1, "one lookup pending before teardown")
    s0 = zz.stats()
    zl.teardown(FG)
    check(zz.stats()["cancelled"] == s0["cancelled"] + 1, "teardown cancels the pending lookup")
    check(zz.resolver_stats()["cancelled"] == 1, "the N23 resolver entry was cancelled")
    zl.bind(FG)
    try:
        context(FG, "names")
        m2 = entry(FG)
    finally:
        zl.bind(None)
    raises_errno(EAGAIN, call, FG, m2.gai, "cancel.test", 80)
    eq(zz.queries(), 2, "a new instance starts a fresh lookup")
    zz.complete(10, 0, 0, 9)
    got = call(FG, m2.gai, "cancel.test", 80)
    eq(got, [(2, 1, 0, "", ("10.0.0.9", 80))], "the new instance takes its own answer")
    eq(zz.resolver_stats()["late"], 1, "the cancelled answer is late")


def case_reset_cancels():
    clean()
    context(FG, "names")
    m = entry(FG)
    raises_errno(EAGAIN, call, FG, m.gai, "reset.test", 80)
    r0 = zz.resolver_stats()
    eq(r0["started"], 1, "one lookup pending before reset")
    zl.reset()
    check(zz.resolver_stats()["cancelled"] == r0["cancelled"] + 1,
          "VM reset cancels the pending lookup")
    context(FG, "names")
    m2 = entry(FG)
    raises_errno(EAGAIN, call, FG, m2.gai, "reset.test", 80)
    eq(zz.queries(), 2, "a new VM starts a fresh lookup")


def case_worker_lookup():
    clean()
    context(WORKER, "names")
    m = entry(WORKER)
    q0 = zz.queries()
    r0 = zz.resolver_stats()
    s0 = zz.stats()
    raises_errno(EAGAIN, call, WORKER, m.gai, "worker.test", 80)
    eq(zz.queries(), q0 + 1, "the worker sends one DNS query")
    eq(zz.resolver_stats()["started"], r0["started"] + 1, "one worker resolver start")
    raises_errno(EAGAIN, call, WORKER, m.gai, "worker.test", 80)
    eq(zz.queries(), q0 + 1, "the worker retry reuses the pending query")
    eq(zz.resolver_stats()["started"], r0["started"] + 1, "the worker retry starts no resolver operation")
    eq(zz.stats()["retried"], s0["retried"] + 1, "the worker retry takes the pending operation")
    zz.complete(10, 0, 0, 77)
    got = call(WORKER, m.gai, "worker.test", 80)
    eq(got, [(2, 1, 0, "", ("10.0.0.77", 80))], "the worker takes its answer")


def case_rebind_cancels():
    clean()
    context(FG, "names")
    m = entry(FG)
    raises_errno(EAGAIN, call, FG, m.gai, "rebind.test", 80)
    r0 = zz.resolver_stats()
    s0 = zz.stats()
    zz.bind(False)
    check(zz.resolver_stats()["cancelled"] == r0["cancelled"] + 1,
          "unbind cancels the pending lookup against the old resolver")
    check(zz.stats()["cancelled"] == s0["cancelled"] + 1, "seam counted the unbind cancel")
    raises_errno(ENODEV, call, FG, m.gai, "rebind.test", 80)
    zz.bind(True)
    q1 = zz.queries()
    raises_errno(EAGAIN, call, FG, m.gai, "rebind.test", 80)
    eq(zz.queries(), q1 + 1, "a new binding starts a fresh query")
    r1 = zz.resolver_stats()
    zz.bind(True)
    check(zz.resolver_stats()["cancelled"] == r1["cancelled"] + 1,
          "rebind cancels the pending lookup against the old resolver")
    q2 = zz.queries()
    raises_errno(EAGAIN, call, FG, m.gai, "rebind.test", 80)
    eq(zz.queries(), q2 + 1, "the rebound seam starts a fresh query")
    zz.complete(10, 0, 0, 88)
    got = call(FG, m.gai, "rebind.test", 80)
    eq(got, [(2, 1, 0, "", ("10.0.0.88", 80))], "the rebound lookup takes its answer")


def case_lookup_errors():
    clean()
    context(FG, "names")
    m = entry(FG)
    raises(ValueError, call, FG, m.gai, "", 80)
    raises(ValueError, call, FG, m.gai, "10.0.0.1", 70000)
    raises_errno(EAFNOSUPPORT, call, FG, m.gai, "10.0.0.1", 80, 10)
    raises_errno(EOPNOTSUPP, call, FG, m.gai, "10.0.0.1", 80, 0, 99)
    raises_errno(EINVAL, call, FG, m.gai, "10.0.0.1", 80, 0, 2, 6)
    raises_errno(EOPNOTSUPP, call, FG, m.gai, "10.0.0.1", 80, 0, 0, 0, 1)
    zz.no_identity(True)
    raises_errno(ENODEV, call, FG, m.gai, "slow.test", 80)
    zz.no_identity(False)


CASES = (
    ("standard_imports", case_standard_imports),
    ("package_shadowing", case_package_shadowing),
    ("unbound_system_imports", case_unbound_system_imports),
    ("cache_isolation", case_cache_isolation),
    ("numeric_lookup", case_numeric_lookup),
    ("named_lookup", case_named_lookup),
    ("teardown_cancels", case_teardown_cancels),
    ("reset_cancels", case_reset_cancels),
    ("worker_lookup", case_worker_lookup),
    ("rebind_cancels", case_rebind_cancels),
    ("lookup_errors", case_lookup_errors),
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
print("guest resolver: ok")
