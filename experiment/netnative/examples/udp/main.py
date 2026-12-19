# SPDX-License-Identifier: Apache-2.0
#
# Callback-based UDP echo service with multicast membership (N61).
#
# The socket is bound and joins the group in the link-ready callback. Each
# callback polls once and replies to a bounded batch of datagrams, unicast or
# multicast, to the sender. stop() leaves the group explicitly before closing.
import select
import socket
import znet

PORT = 7001
GROUP = (239, 0, 0, 1)
MREQ = bytes(GROUP) + bytes((0, 0, 0, 0))
MAX_DATAGRAMS = 4
MAX_SIZE = 1200
EAGAIN = 11

S = {"sock": None, "poller": None, "joined": False}


def start(ctx):
    znet.watch(ready)


def ready(ctx, handle):
    events = znet.events(handle)
    if not events:
        return
    for source, kind, value, error in events:
        if source == znet.SOURCE_LINK:
            if value[1] == znet.PHASE_UP:
                setup()
            else:
                close()
    if S["poller"] is not None:
        serve()


def leave(sock):
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_DROP_MEMBERSHIP, MREQ)
    except OSError:
        pass


def setup():
    if S["sock"] is not None:
        return
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    joined = False
    try:
        sock.setblocking(False)
        sock.bind(("0.0.0.0", PORT))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, MREQ)
        joined = True
        poller = select.poll()
        poller.register(sock, select.POLLIN)
    except Exception:  # noqa: BLE001 - leave, close what setup created, then report
        if joined:
            leave(sock)
        try:
            sock.close()
        except OSError:
            pass
        raise
    S["sock"] = sock
    S["poller"] = poller
    S["joined"] = True


def close():
    sock = S["sock"]
    if sock is not None:
        if S["poller"] is not None:
            try:
                S["poller"].unregister(sock)
            except OSError:
                pass
        if S["joined"]:
            leave(sock)
            S["joined"] = False
        try:
            sock.close()
        except OSError:
            pass
    S["sock"] = None
    S["poller"] = None


def stop():
    close()
    try:
        znet.unwatch()
    except Exception:  # noqa: BLE001 - not watching is already stopped
        pass


def serve():
    poller = S["poller"]
    sock = S["sock"]
    if poller is None or sock is None:
        return
    try:
        ready = poller.poll(0)
    except OSError:
        return
    for obj, flags in ready:
        if obj is not sock or not (flags & select.POLLIN):
            continue
        for _ in range(MAX_DATAGRAMS):
            try:
                data, addr = sock.recvfrom(MAX_SIZE)
            except OSError as err:
                if err.args and err.args[0] == EAGAIN:
                    break
                return
            try:
                sock.sendto(data, addr)
            except OSError:
                pass
