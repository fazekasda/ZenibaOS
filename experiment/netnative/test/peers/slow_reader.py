#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N08b: slow-reader peer test on the N08a loopback fixture (stdlib only).

Withholds reads on peer 0, shrinks the kernel buffers on that pair, and
writes bounded nonblocking chunks until real backpressure (BlockingIOError).
Peers 1-3 then exchange distinct small payloads with per-peer integrity and
monotonic elapsed times while peer 0 is stalled; the test
then drains exactly the bytes accepted on pair 0 and checks them intact.
Bounded time and memory; no sleeps, threads or latency thresholds.
Host loopback only: no board performance claim.

Standalone: nix develop -c python3 experiment/netnative/test/peers/slow_reader.py
"""

import socket
import time

from loopback import PeerError, PeerFixture

CHUNK = 512          # bytes per nonblocking write attempt
MAX_ATTEMPTS = 512   # write-loop bound: 256 KiB ceiling
PAIR_BUF = 4096      # requested SO_RCVBUF/SO_SNDBUF on the stalled pair


def main():
    with PeerFixture() as fx:
        slow, peer_server = fx.clients[0], fx.servers[0]
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, PAIR_BUF)
        peer_server.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, PAIR_BUF)
        peer_server.setblocking(False)

        # The server must see backpressure before the slow client reads.
        accepted = bytearray()
        for attempt in range(MAX_ATTEMPTS):
            chunk = attempt.to_bytes(2, "big") * (CHUNK // 2)
            try:
                written = peer_server.send(chunk)
            except BlockingIOError:
                break
            if written == 0:
                raise PeerError("zero-length nonblocking send")
            accepted += chunk[:written]
        else:
            raise PeerError("no backpressure within the attempt bound")
        if not accepted:
            raise PeerError("kernel accepted nothing before blocking")

        # Exercise the other sockets while the slow client still has not read.
        payloads = (b"slow-a", b"slow-bb", b"slow-ccc")
        for index, payload in zip((1, 2, 3), payloads, strict=True):
            started = time.monotonic()
            fx.clients[index].sendall(payload)
            echoed = fx._recv_exact(fx.servers[index], len(payload))
            if echoed != payload:
                raise PeerError(f"peer {index} received a corrupted payload")
            fx.servers[index].sendall(echoed)
            back = fx._recv_exact(fx.clients[index], len(payload))
            if back != payload:
                raise PeerError(f"peer {index} echo integrity failed")
            finished = time.monotonic()
            print(f"peer {index}: {len(payload)} B exchanged in "
                  f"{(finished - started) * 1e3:.3f} ms (integrity ok)")

        # Drain exactly what pair 0 accepted and verify integrity.
        drained = fx._recv_exact(slow, len(accepted))
        if drained != accepted:
            raise PeerError("stalled pair lost or reordered bytes")
        print(f"stalled peer 0: {len(accepted)} B accepted, "
              f"{len(drained)} B drained intact after backpressure")
    print("N08b slow reader: backpressure reached, peers 1-3 completed")


if __name__ == "__main__":
    main()
