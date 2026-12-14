#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N08a: loopback multi-peer TCP fixture (stdlib only, no threads).

Opens PEER_COUNT independent client/server peer pairs to one listener
bound to 127.0.0.1 port 0, keeps them all connected at once, and
echoes each round_trip() payload back per peer: integrity is verified
per peer and monotonic latency is recorded per peer (report only, no
thresholds). Bounded timeouts; cleanup on success or failure. Later N08
rows (slow reader, transient request, fifth refusal) are separate tasks.

Standalone: nix develop -c python3 experiment/netnative/test/peers/loopback.py
Reusable:  with PeerFixture() as fx: fx.round_trip([b"a", b"b", b"c", b"d"])
"""

import socket
import time

TIMEOUT = 5.0  # seconds; bounds every accept and recv wait
PEER_COUNT = 4


class PeerError(RuntimeError):
    """A peer broke its contract: wrong echo, early close or timeout."""


class PeerFixture:
    """One listener, PEER_COUNT peers connected at once, echo server side."""

    def __init__(self, peer_count=PEER_COUNT):
        self.peer_count = peer_count
        self.listener = self.addr = None
        self.clients, self.servers = [], []
        self.latencies = []  # monotonic round-trip seconds, one per peer/round

    def __enter__(self):
        if self.listener is not None and self.listener.fileno() >= 0:
            raise RuntimeError("fixture already active")
        self.clients.clear()
        self.servers.clear()
        self.latencies.clear()
        try:
            self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.listener.bind(("127.0.0.1", 0))
            self.listener.listen(self.peer_count)
            self.listener.settimeout(TIMEOUT)
            self.addr = self.listener.getsockname()
            for _ in range(self.peer_count):
                self.clients.append(socket.create_connection(self.addr, timeout=TIMEOUT))
            while len(self.servers) < self.peer_count:
                server, _ = self.listener.accept()
                self.servers.append(server)
                server.settimeout(TIMEOUT)
            return self
        except BaseException:
            self.close()
            raise

    def __exit__(self, *exc):
        self.close()

    def close(self):
        for sock in self.clients + self.servers + [self.listener]:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def _recv_exact(self, sock, size):
        got = b""
        deadline = time.monotonic() + TIMEOUT
        while len(got) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PeerError("bounded receive timed out")
            sock.settimeout(remaining)
            try:
                chunk = sock.recv(size - len(got))
            except (socket.timeout, TimeoutError):
                raise PeerError("bounded receive timed out") from None
            if not chunk:
                raise PeerError("peer closed before the full payload echoed")
            got += chunk
        return got

    def round_trip(self, payloads):
        """Send one small payload per peer before reading any echoes."""
        if len(payloads) != self.peer_count:
            raise ValueError("expected one payload per peer")
        started = []
        for client, payload in zip(self.clients, payloads, strict=True):
            started.append(time.monotonic())
            client.sendall(payload)
        for server, payload in zip(self.servers, payloads, strict=True):
            echo = self._recv_exact(server, len(payload))
            if echo != payload:
                raise PeerError("payload received by the wrong peer or corrupted")
            server.sendall(echo)
        for client, payload, start in zip(self.clients, payloads, started, strict=True):
            back = self._recv_exact(client, len(payload))
            if back != payload:
                raise PeerError("echo integrity failed")
            self.latencies.append(time.monotonic() - start)


def _self_test():
    with PeerFixture() as fx:
        assert len(fx.servers) == PEER_COUNT, "not every peer stayed connected"
        for turn in range(4):
            fx.round_trip([bytes([peer, turn]) + b"z" * (11 + 37 * turn)
                           for peer in range(PEER_COUNT)])
        assert len(fx.latencies) == PEER_COUNT * 4
        for i, seconds in enumerate(fx.latencies[-PEER_COUNT:]):
            print(f"peer {i:02d}: round-trip {seconds * 1e3:.3f} ms (integrity ok)")
    print("N08a loopback fixture: 4 peers connected, integrity ok")


if __name__ == "__main__":
    _self_test()
