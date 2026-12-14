#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N08d: fifth-peer refusal host fixture (stdlib only, no threads).

Four durable peer pairs sit on the N08a loopback listener; a fifth
keep-alive request reaches the same listener and the test-side
responder models a busy badge: short HTTP 503, Connection: close,
then EOF. assert_refused() is the reusable client check: a bounded
read must see the refusal then EOF, and it rejects a synthetic
success (negative control). The four pairs round-trip distinct bytes
before and after. Host loopback fixture for the later native
admission checks (N55, N56, N67); no badge capability claim.

Standalone: nix develop -c python3 experiment/netnative/test/peers/fifth_peer.py
"""

import socket
import time

from loopback import TIMEOUT, PeerError, PeerFixture

REQUEST = (b"GET /keep-alive HTTP/1.1\r\nHost: badge\r\n"
           b"Connection: keep-alive\r\n\r\n")
REFUSAL = b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n\r\n"


def assert_refused(conn):
    """Reusable client assertion: bounded refusal, then EOF, never success."""
    deadline = time.monotonic() + TIMEOUT
    got = b""
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise PeerError("no bounded refusal within the read deadline")
        conn.settimeout(left)
        try:
            chunk = conn.recv(len(REFUSAL) + 1 - len(got))
        except TimeoutError:
            raise PeerError("no bounded refusal within the read deadline") from None
        if not chunk:
            break
        got += chunk
        if not REFUSAL.startswith(got):
            raise PeerError("unexpected fifth-peer response")
    if got != REFUSAL:
        raise PeerError("incomplete fifth-peer refusal")


def _refuse_one(fx):
    """Test-side responder: accept the fifth connection, refuse busy, EOF."""
    conn, _ = fx.listener.accept()
    with conn:
        if fx._recv_exact(conn, len(REQUEST)) != REQUEST:
            raise PeerError("unexpected fifth-peer request")
        conn.sendall(REFUSAL)


def main():
    with PeerFixture() as fx:
        fx.round_trip([f"pre{p}".encode() for p in range(fx.peer_count)])
        fifth = socket.create_connection(fx.addr, timeout=TIMEOUT)
        with fifth:
            fifth.sendall(REQUEST)
            _refuse_one(fx)
            assert_refused(fifth)
        print("fifth keep-alive: bounded 503 refusal then EOF verified")
        ok, peer = socket.socketpair()  # negative control for the assertion
        with ok, peer:
            peer.sendall(b"HTTP/1.1 200 OK\r\n\r\nadmitted")
            peer.shutdown(socket.SHUT_WR)
            try:
                assert_refused(ok)
            except PeerError:
                print("negative control: synthetic success rejected")
            else:
                raise PeerError("assert_refused accepted a synthetic success")
        fx.round_trip([f"post{p}".encode() for p in range(fx.peer_count)])
    print("N08d fifth peer: refusal verified, 4 durable pairs intact")


if __name__ == "__main__":
    main()
