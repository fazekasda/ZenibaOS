#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N02b: the full handover queue (a known V1 gap) against the real facade.

A minimal shell double with V1's bounded eight-entry event queue drives
experiment/refapps/zeniba_netapi.py: generation 1 boots full, its EV_NET
post is refused with FULL (-5), the facade installed before the post stays,
the same generation is never retried once space opens, and generation 2
gets its one successful post. Synthetic only; run standalone:

    python3 experiment/netnative/test/system/handover_queue.py
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[4]
for _p in (ROOT / "experiment/network-service", ROOT / "experiment/refapps"):
    sys.path.insert(0, str(_p))

import zeniba_netapi as na  # noqa: E402

CASE = "handover_queue"
WORKER = na.WORKER
EV_NET = 0x4E10  # frozen V1 event number
FULL = -5  # V1 refuses a ninth event and drops it (docs/author-guide.md)
DEPTH = 8  # EVENT_QUEUE_DEPTH, one per instance
FILLER = 0x100  # events the shell queues before the step hook runs


class Zone:
    """Bounded per-generation queues, module dicts, and every post recorded
    with whether the facade was already installed at that moment."""

    def __init__(self):
        self.queues, self.mods, self.posts = {}, {}, []
        self.occupants, self.phases = {}, {}

    def post(self, slot, gen, kind, arg):
        assert slot == WORKER and gen == self.occupant(slot)
        assert (kind, arg) == (EV_NET, 0), "expected the V1 handover event"
        q = self.queues.setdefault(gen, [])
        rc = FULL if len(q) >= DEPTH else 0
        if rc == 0:
            q.append((kind, arg))
        self.posts.append({"gen": gen, "rc": rc,
                           "facade_installed": isinstance(self.mods[slot].get("zeniba_net"), na.Facade)})
        return rc

    def fill(self, gen, n):
        self.queues.setdefault(gen, []).extend((FILLER, i) for i in range(n))

    def drain(self, gen):
        n = len(self.queues[gen])
        del self.queues[gen][:]
        return n

    def occupant(self, slot): return self.occupants.get(slot)
    def phase(self, slot): return self.phases.get(slot)
    def modules(self, slot): return self.mods.get(slot)


class Shell:
    """The slice of the shell that hand_over() touches."""

    def __init__(self):
        self.procs = {0: None, WORKER: None}
        self.svc, self.runtime = object(), True
        self.z, self.logs, self.hooks = Zone(), [], []

    def on(self, event, hook):
        assert event == "step"
        self.hooks.append(hook)

    def log(self, line): self.logs.append(line)

    def step(self):
        for hook in self.hooks:
            hook()

    def boot(self, gen):
        self.procs[WORKER] = SimpleNamespace(gen=gen)
        self.z.occupants[WORKER], self.z.phases[WORKER] = gen, na.PHASE_RUNNING
        self.z.mods[WORKER] = {}


def trace():
    sh = Shell()
    na.attach(sh)  # resets STATE/INJECTED: isolated per run
    events = [{"kind": "attach", "hooks": len(sh.hooks)}]

    sh.boot(1)
    sh.z.fill(1, DEPTH)  # the shell's own posts filled the queue
    events.append({"kind": "queue_full", "gen": 1, "queued": len(sh.z.queues[1])})
    sh.step()
    p1 = sh.z.posts[-1]
    events.append({"kind": "handover", "gen": 1, "rc": p1["rc"],
                   "facade_installed_at_post": p1["facade_installed"],
                   "facade_in_modules": "zeniba_net" in sh.z.mods[WORKER],
                   "injected": list(na.INJECTED)})

    drained = sh.z.drain(1)  # space opens; the same generation is not retried
    sh.step()
    posts_same_gen = len(sh.z.posts)
    events.append({"kind": "drain_step", "drained": drained, "posts": posts_same_gen,
                   "queued": len(sh.z.queues[1]),
                   "facade_still_installed": "zeniba_net" in sh.z.mods[WORKER]})

    sh.boot(2)  # next generation: fresh process, fresh module dict, room left
    sh.step()
    p2 = sh.z.posts[-1]
    sh.step()  # A further step must not deliver the event twice.
    events.append({"kind": "handover_next_gen", "gen": 2, "rc": p2["rc"],
                   "queued": [list(e) for e in sh.z.queues[2]]})

    return {
        "case": CASE,
        "events": events,
        "result": {
            "facade_before_post": p1["facade_installed"] and p2["facade_installed"],
            "refused_with": p1["rc"], "posts_same_generation": posts_same_gen,
            "next_gen_rc": p2["rc"], "next_gen_delivered": sh.z.queues[2] == [(EV_NET, 0)],
            "injected": list(na.INJECTED),
        },
        "counters": {
            "posts": len(sh.z.posts),
            "refused": sum(1 for p in sh.z.posts if p["rc"] == FULL),
            "accepted": sum(1 for p in sh.z.posts if p["rc"] == 0),
            "queue_gen1": len(sh.z.queues[1]), "queue_gen2": len(sh.z.queues[2]),
            "injected": len(na.INJECTED),
        },
    }


def main():
    tr = trace()
    assert tr["case"] == CASE
    e = tr["events"]
    assert e[0]["hooks"] == 1, "attach registers the step hook"
    assert e[1]["queued"] == DEPTH, "generation 1 boots with a full queue"
    assert e[2]["rc"] == FULL, "the full queue refuses EV_NET with FULL"
    assert e[2]["facade_installed_at_post"] and e[2]["facade_in_modules"], \
        "the facade was installed before the refused post and stays"
    assert e[2]["injected"] == [1], "the refused hand-over is still recorded"
    assert e[3]["drained"] == DEPTH, "the refused post did not enlarge the queue"
    assert (e[3]["posts"], e[3]["queued"]) == (1, 0), \
        "space opens but the same generation is never retried: known V1 gap"
    assert e[3]["facade_still_installed"], "the worker keeps the facade without EV_NET"
    assert e[4]["rc"] == 0 and e[4]["queued"] == [[EV_NET, 0]], \
        "the next generation gets its one successful post"
    r = tr["result"]
    assert r["facade_before_post"] is True and (r["refused_with"], r["posts_same_generation"]) == (FULL, 1)
    assert r["next_gen_rc"] == 0 and r["next_gen_delivered"] is True
    assert r["injected"] == [1, 2], "both generations were handed the facade"
    c = tr["counters"]
    assert (c["posts"], c["refused"], c["accepted"]) == (2, 1, 1)
    assert c["queue_gen1"] == 0 and c["queue_gen2"] == 1
    print(json.dumps(tr, sort_keys=True))


if __name__ == "__main__":
    main()
