#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N08b: slow-reader peer test on the N08a loopback fixture (stdlib only).

Withholds reads on peer 0, shrinks the kernel buffers on that pair, and
writes bounded nonblocking chunks until real backpressure (BlockingIOError).
Peers 1-3 then exchange distinct small payloads with per-peer integrity and
strictly monotonic completion timestamps while peer 0 is stalled; the test
then drains exactly the bytes accepted on pair 0 and checks them intact.
Bounded time and memory; no sleeps, threads or latency thresholds.
Host loopback only: no board performance claim.

Standalone: nix develop -c python3 experiment/netnative/test/peers/slow_reader.py
"""

import socket
import time

from loopback import PeerError, PeerFixture

TIMEOUT = 5.0        # seconds; bounds every receive
CHUNK = 512          # bytes per nonblocking write attempt
MAX_ATTEMPTS = 512   # write-loop bound: 256 KiB ceiling
PAIR_BUF = 4096      # requested SO_RCVBUF/SO_SNDBUF on the stalled pair


def recv_bounded(sock, size):
    """Read exactly size bytes or raise PeerError at the timeout bound."""
    got, deadline = b"", time.monotonic() + TIMEOUT
    while len(got) < size:
        sock.settimeout(deadline - time.monotonic())
        try:
            chunk = sock.recv(size - len(got))
        except (socket.timeout, TimeoutError):
            raise PeerError("bounded receive timed out") from None
        if not chunk:
            raise PeerError("peer closed before the payload arrived")
        got += chunk
    return got


def main():
    with PeerFixture() as fx:
        slow, peer_server = fx.clients[0], fx.servers[0]
        for sock in (slow, peer_server):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, PAIR_BUF)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, PAIR_BUF)
        slow.setblocking(False)

        # Bounded nonblocking writes until the kernel says would block.
        accepted = b""
        chunk = bytes(i % 251 for i in range(CHUNK))
        for _ in range(MAX_ATTEMPTS):
            try:
                written = slow.send(chunk)
            except BlockingIOError:
                break
            if written == 0:
                raise PeerError("zero-length nonblocking send")
            accepted += chunk[:written]
        else:
            raise PeerError("no backpressure within the attempt bound")
        if not accepted:
            raise PeerError("kernel accepted nothing before blocking")

        # The other three peers still exchange distinct payloads, in order,
        # with strictly increasing monotonic completion timestamps.
        stamps, payloads = [], (b"slow-a", b"slow-bb", b"slow-ccc")
        for index, payload in zip((1, 2, 3), payloads, strict=True):
            started = time.monotonic()
            fx.clients[index].sendall(payload)
            echoed = recv_bounded(fx.servers[index], len(payload))
            if echoed != payload:
                raise PeerError(f"peer {index} received a corrupted payload")
            fx.servers[index].sendall(echoed)
            back = recv_bounded(fx.clients[index], len(payload))
            if back != payload:
                raise PeerError(f"peer {index} echo integrity failed")
            finished = time.monotonic()
            if stamps and finished <= stamps[-1]:
                raise PeerError("completion timestamps are not monotonic")
            stamps.append(finished)
            print(f"peer {index}: {len(payload)} B exchanged in "
                  f"{(finished - started) * 1e3:.3f} ms (integrity ok)")

        # Drain exactly what pair 0 accepted and verify integrity.
        drained = recv_bounded(peer_server, len(accepted))
        if drained != accepted:
            raise PeerError("stalled pair lost or reordered bytes")
        print(f"stalled peer 0: {len(accepted)} B accepted, "
              f"{len(drained)} B drained intact after backpressure")
    print("N08b slow reader: backpressure reached, peers 1-3 unaffected")


if __name__ == "__main__":
    main()
