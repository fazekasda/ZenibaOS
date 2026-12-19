# SPDX-License-Identifier: Apache-2.0
#
# Callback-based TCP echo service for the managed socket API (N61).
#
# Setup runs in the link-ready callback. Each callback polls once, accepts a
# bounded batch when the listener is readable, reads a bounded batch per
# client and keeps unsent bytes in the client's tail until a writable
# notification. A partial send or EAGAIN leaves the tail and the poll mask for
# the next callback; nothing spins.
import select
import socket
import znet

PORT = 7000
MAX_CLIENTS = 4
READ_SIZE = 256
MAX_READS = 2
MAX_ACCEPTS = 4
EAGAIN = 11
ENOMEM = 12

S = {"listener": None, "poller": None, "clients": []}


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
                teardown()
    if S["poller"] is not None:
        serve()


def setup():
    if S["listener"] is not None:
        return
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setblocking(False)
    listener.bind(("0.0.0.0", PORT))
    listener.listen(MAX_CLIENTS)
    poller = select.poll()
    poller.register(listener, select.POLLIN)
    S["listener"] = listener
    S["poller"] = poller


def teardown():
    for client in list(S["clients"]):
        drop(client)
    if S["listener"] is not None:
        if S["poller"] is not None:
            try:
                S["poller"].unregister(S["listener"])
            except OSError:
                pass
        try:
            S["listener"].close()
        except OSError:
            pass
        S["listener"] = None
    S["poller"] = None
    S["clients"] = []


def stop():
    teardown()
    try:
        znet.unwatch()
    except Exception:  # noqa: BLE001 - not watching is already stopped
        pass


def drop(client):
    sock = client["sock"]
    if S["poller"] is not None:
        try:
            S["poller"].unregister(sock)
        except OSError:
            pass
    try:
        sock.close()
    except OSError:
        pass
    if client in S["clients"]:
        S["clients"].remove(client)


def mask_for(client):
    if client["out"]:
        if client["eof"]:
            return select.POLLOUT
        return select.POLLIN | select.POLLOUT
    return select.POLLIN


def interested(client):
    try:
        S["poller"].modify(client["sock"], mask_for(client))
    except OSError:
        drop(client)


def accept():
    for _ in range(MAX_ACCEPTS):
        try:
            sock, addr = S["listener"].accept()
        except OSError as err:
            if err.args and err.args[0] == EAGAIN:
                break
            if err.args and err.args[0] == ENOMEM:
                continue
            break
        if len(S["clients"]) >= MAX_CLIENTS:
            try:
                sock.close()
            except OSError:
                pass
            continue
        sock.setblocking(False)
        client = {"sock": sock, "addr": addr, "out": bytearray(), "eof": False}
        S["clients"].append(client)
        try:
            S["poller"].register(sock, select.POLLIN)
        except OSError:
            S["clients"].remove(client)
            try:
                sock.close()
            except OSError:
                pass


def send_once(client):
    out = client["out"]
    try:
        n = client["sock"].send(out)
    except OSError as err:
        if err.args and err.args[0] == EAGAIN:
            return
        drop(client)
        return
    if n:
        client["out"] = out[n:]
    if not client["out"] and client["eof"]:
        drop(client)


def read(client):
    sock = client["sock"]
    for _ in range(MAX_READS):
        try:
            data = sock.recv(READ_SIZE)
        except OSError as err:
            if err.args and err.args[0] == EAGAIN:
                break
            drop(client)
            return
        if not data:
            client["eof"] = True
            if not client["out"]:
                drop(client)
                return
            break
        client["out"].extend(data)
    if client["out"]:
        send_once(client)
    if client in S["clients"]:
        interested(client)


def serve():
    poller = S["poller"]
    listener = S["listener"]
    if poller is None or listener is None:
        return
    try:
        ready = poller.poll(0)
    except OSError:
        return
    for sock, flags in ready:
        if sock is listener:
            if flags & select.POLLIN:
                accept()
            if flags & select.POLLNVAL:
                teardown()
                return
            continue
        client = None
        for item in S["clients"]:
            if item["sock"] is sock:
                client = item
                break
        if client is None:
            continue
        if flags & select.POLLIN:
            read(client)
        elif client in S["clients"] and flags & select.POLLOUT:
            send_once(client)
            if client in S["clients"]:
                interested(client)
        if client in S["clients"] and flags & (select.POLLERR | select.POLLHUP | select.POLLNVAL):
            drop(client)
