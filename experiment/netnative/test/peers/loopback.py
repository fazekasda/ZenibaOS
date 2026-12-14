#!/usr/bin/env python3
"""N08a: loopback multi-peer TCP fixture (stdlib only, no threads).

Opens PEER_COUNT independent client/server peer pairs to one listener
bound to 127.0.0.1 port 0, keeps them all connected at once, and
echoes each round_trip() payload back per peer: integrity is verified
per peer and monotonic latency is recorded per peer (report only, no
thresholds). Bounded timeouts; cleanup on success or failure. Later N08
rows (slow reader, transient request, fifth refusal) are separate tasks.

Standalone: nix develop -c python3 experiment/netnative/test/peers/loopback.py
Reusable:  with PeerFixture() as fx: fx.round_trip(unique_payload)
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
                server.settimeout(TIMEOUT)
                self.servers.append(server)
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
            sock.settimeout(max(0.0, deadline - time.monotonic()))
            try:
                chunk = sock.recv(size - len(got))
            except (socket.timeout, TimeoutError):
                raise PeerError("bounded receive timed out") from None
            if not chunk:
                raise PeerError("peer closed before the full payload echoed")
            got += chunk
        return got

    def round_trip(self, payload):
        """Send payload to every peer in turn; verify echo; record latency."""
        for client, server in zip(self.clients, self.servers):
            started = time.monotonic()
            client.sendall(payload)
            echo = self._recv_exact(server, len(payload))
            server.sendall(echo)
            back = self._recv_exact(client, len(payload))
            if back != payload:
                raise PeerError(f"integrity failed: {back!r} != {payload!r}")
            self.latencies.append(time.monotonic() - started)


def _self_test():
    payloads = [bytes(f"round{i:02d}-" + "z" * (11 + 37 * i), "ascii")
                for i in range(PEER_COUNT)]
    with PeerFixture() as fx:
        assert len(fx.servers) == PEER_COUNT, "not every peer stayed connected"
        for payload in payloads:
            fx.round_trip(payload)
        assert len(fx.latencies) == PEER_COUNT * len(payloads)
        for i, seconds in enumerate(fx.latencies[-PEER_COUNT:]):
            print(f"peer {i:02d}: round-trip {seconds * 1e3:.3f} ms (integrity ok)")
    print("N08a loopback fixture: 4 peers connected, integrity ok")


if __name__ == "__main__":
    _self_test()