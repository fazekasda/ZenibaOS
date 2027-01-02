# SPDX-License-Identifier: Apache-2.0
"""A program in the background. It counts ticks, publishes the count, answers
the requests to `ticker` and now and then sends a notice."""

import ipc
import time
import zeniba

service = ipc.serve('ticker')
ticks = 0
for kind, what in zeniba.events(every=100, watch=[service]):
    if kind == zeniba.TICK:
        ticks += 1
        ipc.publish('ticker', ticks)
        print('ticker: %d at %d ms' % (ticks, time.ticks_ms()))
        if ticks % 100 == 1:
            try:
                zeniba.notify('Ticker', '%d ticks' % ticks)
            except OSError:
                pass  # too soon after the last one
    elif kind == zeniba.READY:
        try:
            question, call = what.recv(timeout_ms=0)
        except ipc.Timeout:
            continue
        call.reply(ticks)
