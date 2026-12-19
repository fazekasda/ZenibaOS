# SPDX-License-Identifier: Apache-2.0
#
# The original blocking UDP multicast echo loop, kept as a reference for the
# port in main.py. It never runs on the badge: the managed socket API refuses
# positive or infinite waits and has no nested event loop (N57/N58).
import socket

GROUP = (239, 0, 0, 1)
MREQ = bytes(GROUP) + bytes((0, 0, 0, 0))


def serve(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("", port))
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, MREQ)
    try:
        while True:
            data, addr = sock.recvfrom(1200)
            sock.sendto(data, addr)
    finally:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_DROP_MEMBERSHIP, MREQ)
        sock.close()
