# SPDX-License-Identifier: Apache-2.0
#
# The original blocking TCP echo loop, kept as a reference for the port in
# main.py. It never runs on the badge: the managed socket API refuses
# positive or infinite waits and has no nested event loop (N57/N58).
import socket


def listen(port):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("", port))
    listener.listen(4)
    return listener


def serve(listener):
    while True:
        conn, addr = listener.accept()
        while True:
            data = conn.recv(1024)
            if not data:
                break
            conn.sendall(data)
        conn.close()
