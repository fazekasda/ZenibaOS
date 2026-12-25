# SPDX-License-Identifier: Apache-2.0
"""Stands in for window.py in a test: badgesim.py starts it with the same
arguments (the hidden --window-python), and it presses the badge's buttons. It
takes "press ID" and "release ID" lines from the FIFO named by PANEL_BUTTONS
and sends them to the emulator. It reads the frames and drops them; a test
looks at screen.png."""

import os
import select
import socket
import sys

sock = socket.socket(fileno=int(sys.argv[sys.argv.index("--fd") + 1]))
# Read and write, so that the FIFO never ends between two writers.
fifo = os.open(os.environ["PANEL_BUTTONS"], os.O_RDWR | os.O_NONBLOCK)
while True:
    ready = select.select([sock, fifo], [], [])[0]
    if fifo in ready:
        sock.sendall(os.read(fifo, 4096))
    if sock in ready and not sock.recv(1 << 20):
        break  # the emulator ended
