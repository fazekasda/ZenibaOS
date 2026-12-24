# SPDX-License-Identifier: Apache-2.0
#
# The live rounds in the worker (docs/ctf-live-rounds.md): the secret and the
# rounds of each session, the three UDP ports and the relay's streams. The
# HTTP routes are in web.py, the rules in ranges.py, relay.py and zones.py.
# The ports are opened by web.py as the last step of a start of the hotspot and
# closed with it, and the rounds go with them.
#
# Everything is bounded: two sessions with three rounds and one stream each,
# ten times of AGAIN for each session and PENDING replies. A datagram that
# runs out of memory is lost, as UDP allows, and changes nothing else. As in
# worker.py, everything is imported here.
import os
import time

import _zeniba as z

import ranges
import relay
import zones

LIVE = ("ranges", "relay", "zones")
RULES = {"ranges": ranges, "relay": relay, "zones": zones}
PORTS = (4210, 5300, 5301)  # relay, then the two name servers
EACH = 4  # datagrams in one callback
GAP_MS = 40  # between two datagrams of a stream
QUIET_MS = 1000  # after a stream, before the next one of a session
AGAIN_MAX = 10  # parts in a second for AGAIN, for one session
PENDING = 4  # replies that the badge had no room for
SEND_MS = 1000  # to try to send one of them, or the next of a stream

_ticks = time.ticks_ms


def no_memory(e):
    """As web.no_memory(), which imports this module."""
    return isinstance(e, MemoryError) or not e.args


class Stream:
    def __init__(self, to, datagrams, now):
        self.to = to
        self.datagrams = datagrams  # None once it is over
        self.at = 0
        self.due = now
        self.since = None  # of the first send that the badge refused in a row
        self.done = now

    def end(self, now):
        self.datagrams, self.done = None, now


class Live:
    def __init__(self, worker):
        self.w = worker
        self.ends = [None] * len(PORTS)
        self.made = {}  # {sid: (secret, {id: Round})}
        self.streams = {}  # {sid: Stream}
        self.asked = {}  # {sid: the times of the last replies to AGAIN}
        self.waiting = []  # [port index, data, to, since]
        self.budget = 0  # datagrams that this callback may still take
        self.first = 0  # the port that is read next
        self.timer = False

    # ---- the ports ----

    def listen(self, znet):
        """Opens the ports that are not open. An OSError leaves the others
        open: the next call goes on, and close() takes them down."""
        for i in range(len(PORTS)):
            if self.ends[i] is None:
                self.ends[i] = znet.udp_listen(PORTS[i])

    def close(self):
        """Ends the ports, the streams and the rounds. It needs no memory."""
        for i in range(len(PORTS)):
            if self.ends[i] is not None:
                self.ends[i].close()
                self.ends[i] = None
        self.made.clear()
        self.streams.clear()
        self.asked.clear()
        self.waiting.clear()

    def drop(self, sid):
        """A session has ended, and its secret with it."""
        self.made.pop(sid, None)
        self.streams.pop(sid, None)
        self.asked.pop(sid, None)

    # ---- the rounds ----

    def round(self, sid, id, seed):
        """The round of a session, made at the first request that needs it."""
        made = self.made.get(sid)
        if made is None:
            made = self.made[sid] = os.urandom(16), {}
        r = made[1].get(id)
        if r is None:
            r = made[1][id] = RULES[id].Round(seed, made[0])
        return r

    def find(self, id, seed):
        """The round of the running session that has this seed, or None."""
        sid = self.w.game.find(id, seed)
        return None if sid is None else self.round(sid, id, seed)

    def zone(self, seed):
        return self.find("zones", seed)

    def page(self, code):
        """The text of /zones/CODE, or None. Only a round that was asked for
        by name has a code, so none is made here."""
        for secret, made in self.made.values():
            if "zones" in made:
                text = made["zones"].page(code)
                if text is not None:
                    return text
        return None

    # ---- datagrams ----

    def turn(self):
        """Takes what has come, at most `budget` datagrams, and sends what is
        due. True if something is left for a moment later."""
        now = _ticks()
        self.flush(now)
        idle = 0
        while self.budget and idle < len(PORTS):
            i = self.first
            self.first = (i + 1) % len(PORTS)
            if self.ends[i] is None:
                idle += 1
                continue
            try:
                got = self.ends[i].recvfrom()
                if got is None:
                    idle += 1
                    continue
                idle = 0
                self.budget -= 1
                self.take(i, got[0], got[1], now)
            except Exception as e:  # noqa: BLE001
                # The datagram is lost. An OSError: the endpoint has ended,
                # which the watch of the network sees.
                if not no_memory(e) and not isinstance(e, OSError):
                    raise
                idle += 1
        self.pump(now)
        return not self.budget or bool(self.waiting)

    def take(self, i, data, to, now):
        if i:
            reply = zones.answer(i - 1, data, self.zone)
            if reply is not None:
                self.send(i, reply, to, now)
            return
        said = relay.parse(data)
        if said is None:
            return
        sid = self.w.game.find("relay", said[1])
        if sid is None:
            return
        round_ = self.round(sid, "relay", said[1])
        if said[0] == "hello":
            s = self.streams.get(sid)
            # A difference below 0 means that the ticks have gone round.
            if s is None or s.datagrams is None and not 0 <= time.ticks_diff(now, s.done) < QUIET_MS:
                self.streams[sid] = Stream(to, round_.stream(), now)
            return
        reply = round_.part(said[2])
        if reply is None:
            return
        times = self.asked.get(sid)
        if times is None:
            times = self.asked[sid] = []
        if len(times) >= AGAIN_MAX:
            if 0 <= time.ticks_diff(now, times[0]) < 1000:
                return
            times.pop(0)
        times.append(now)
        self.send(i, reply, to, now)

    def put(self, i, data, to):
        """True if the badge took the datagram, False to try later, None if it
        never will."""
        try:
            return self.ends[i].sendto(data, to)
        except Exception as e:  # noqa: BLE001
            if no_memory(e):
                return False
            if isinstance(e, OSError):
                return None  # the endpoint has ended
            raise

    def send(self, i, data, to, now):
        if self.put(i, data, to) is False and len(self.waiting) < PENDING:
            self.waiting.append((i, data, to, now))

    def flush(self, now):
        at = 0  # no copy of the list: this needs no memory
        while at < len(self.waiting):
            entry = self.waiting[at]
            if self.put(entry[0], entry[1], entry[2]) is not False or \
                    not 0 <= time.ticks_diff(now, entry[3]) < SEND_MS:
                self.waiting.pop(at)
            else:
                at += 1

    def pump(self, now):
        """The next datagram of each stream that is due."""
        wait = None
        for sid in self.streams:  # values() would need memory
            s = self.streams[sid]
            if s.datagrams is None:
                continue
            left = time.ticks_diff(s.due, now)
            if left <= 0:
                sent = self.put(0, s.datagrams[s.at], s.to)
                if sent:
                    s.at += 1
                    s.since = None
                    if s.at == len(s.datagrams):
                        s.end(now)
                        continue
                else:
                    if s.since is None:
                        s.since = now
                    if sent is None or time.ticks_diff(now, s.since) >= SEND_MS:
                        s.end(now)
                        continue
                left = GAP_MS
                s.due = time.ticks_add(now, left)
            if wait is None or left < wait:
                wait = left
        if wait is not None and not self.timer:
            z.after(max(1, wait), self.woke)
            self.timer = True

    def woke(self, ctx, handle):
        self.timer = False
        return self.w.go()
