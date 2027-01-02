# SPDX-License-Identifier: Apache-2.0
"""The app in front. It shows the count of `ticker`, asks it for the count at
button A and ends at HOME."""

import ipc
import zeniba

ticks = None
answer = None


def show():
    # It is drawn on the screen later.
    print('hello: ticks %s, answer %s' % (ticks, answer))


def bye():
    print('hello: bye')


zeniba.on_exit(bye)
topic = ipc.subscribe('ticker')
show()
for kind, what in zeniba.events(watch=[topic]):
    if kind == zeniba.READY:
        # With timeout_ms=0 it takes what is there and never waits.
        try:
            ticks = what.recv(timeout_ms=0)
        except (ipc.Timeout, ipc.PeerGone):
            continue
    elif kind == zeniba.PRESS and what == zeniba.A:
        try:
            answer = ipc.request('ticker', 'count')
        except OSError:
            answer = None  # ticker is not there
    else:
        continue
    show()
