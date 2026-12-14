#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N08c: transient page request beside four durable peers (stdlib only).

Serves one short-lived HTTP GET/200 from an extra client to the N08a
fixture's listener between two round trips, then checks the durable
peers are untouched: exact synthetic request and response bytes, clean
EOF after the response, the four peer sockets neither replaced nor
evicted, per-peer integrity, and elapsed times reported from
time.monotonic. Bounded timeouts, context-manager cleanup, no threads
or sleeps. Host loopback only; fifth durable refusal is N08d.

Standalone: nix develop -c python3 experiment/netnative/test/peers/transient_page.py
"""

import socket
import time

from loopback import PEER_COUNT, TIMEOUT, PeerError, PeerFixture

BODY = b"page-ok"
REQUEST = b"GET /transient HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n"
RESPONSE = b"HTTP/1.0 200 OK\r\nContent-Length: %d\r\n\r\n" % len(BODY) + BODY


def transient_exchange(fx):
    """One extra client: exact GET in, exact 200 out, then EOF."""
    started = time.monotonic()
    with socket.create_connection(fx.addr, timeout=TIMEOUT) as client:
        client.sendall(REQUEST)
        server, _ = fx.listener.accept()
        with server:
            got = fx._recv_exact(server, len(REQUEST))
            if got != REQUEST:
                raise PeerError("transient request bytes changed in flight")
            server.sendall(RESPONSE)
            server.shutdown(socket.SHUT_WR)
        back = fx._recv_exact(client, len(RESPONSE))
        if back != RESPONSE:
            raise PeerError("transient response bytes changed in flight")
        if client.recv(16) != b"":
            raise PeerError("no EOF after the 200 response")
    return time.monotonic() - started


def main():
    with PeerFixture() as fx:
        durable = (list(fx.clients), list(fx.servers))
        before = time.monotonic()
        fx.round_trip([b"pre-%d" % i for i in range(PEER_COUNT)])
        pre_ms = (time.monotonic() - before) * 1e3
        page_ms = transient_exchange(fx) * 1e3
        after = time.monotonic()
        fx.round_trip([b"post-%d" % i for i in range(PEER_COUNT)])
        post_ms = (time.monotonic() - after) * 1e3
        if (fx.clients, fx.servers) != durable or len(fx.clients) != 4:
            raise PeerError("durable peers were replaced during the page request")
        if len(fx.latencies) != 2 * PEER_COUNT or min(fx.latencies) < 0.0:
            raise PeerError("per-peer latency record incomplete")
        for i, seconds in enumerate(fx.latencies):
            phase = "pre " if i < PEER_COUNT else "post"
            print(f"peer {i % PEER_COUNT:02d}: {phase} round-trip "
                  f"{seconds * 1e3:.3f} ms (integrity ok)")
        print(f"transient GET/200 + EOF: {page_ms:.3f} ms; "
              f"durable rounds {pre_ms:.3f}/{post_ms:.3f} ms")
    print("N08c transient page: 4 durable peers intact around one short request")


if __name__ == "__main__":
    main()
