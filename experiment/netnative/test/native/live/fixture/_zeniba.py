# SPDX-License-Identifier: Apache-2.0
#
# Test-only stand-in for the `_zeniba` timer subset used by the N73 live
# example. The host test script fires due callbacks with the instance bound on
# the scripted znet runtime; the badge uses the real built-in `_zeniba`.
_now = 0
_next = 1
_timers = {}


def reset():
    global _now, _next, _timers
    _now = 0
    _next = 1
    _timers = {}


def after(ms, callback, period_ms=None):
    global _next
    h = _next
    _next += 1
    _timers[h] = [callback, _now + ms, period_ms]
    return h


def cancel(h):
    return _timers.pop(h, None) is not None


def pending():
    return len(_timers)


def advance(ms):
    global _now
    _now += ms
    due = []
    for h in sorted(_timers):
        callback, due_at, period = _timers[h]
        if due_at <= _now:
            due.append((h, callback))
            if period:
                _timers[h][1] = _now + period
            else:
                del _timers[h]
    return due
