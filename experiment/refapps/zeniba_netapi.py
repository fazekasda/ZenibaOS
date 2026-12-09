# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS U04: the V1 guest network facade, a shell extension frozen into
# the U04 image (docs/reference-apps.md). A worker sees only its own module
# cache, so system code hands it the network: once the worker's start()
# has returned (phase RUNNING) and the shell's network service exists, this
# module puts a Facade into _zeniba.modules(WORKER) as "zeniba_net" and
# then posts EV_NET (0x4E10) to that generation. The worker must not touch
# the network before EV_NET arrives. This is P08's adopt_worker() pattern.
#
# The hand-over runs from the "step" hook, not only "started": at boot the
# shell starts the saved worker before start_network() creates the
# service, so the "started" notice comes while Shell.svc is still None.
# Each worker generation, and each new service after quiesce() and
# start_defaults(), gets the facade once.
import zeniba_net as zn

WORKER = 1
PHASE_RUNNING = 2
EV_NET = 0x4E10
DEADLINE_MS = 60000
IDLE_MS = 15000
BUFFER = 1024

STATE = {"gen": 0, "svc": None}
INJECTED = []  # worker generations that got the facade, oldest first


class Facade:
    """What a worker sees of the network service: HTTPS GETs it owns,
    reported by EV_READABLE and EV_END events, and the service's clock."""

    EV_NET = EV_NET
    EV_READABLE = zn.EV_READABLE
    EV_END = zn.EV_END
    OK = zn.OK

    def __init__(self, svc):
        self._svc = svc

    def open(self, url, deadline_ms=DEADLINE_MS, idle_ms=IDLE_MS):
        """Queues a GET owned by the calling instance; returns its Transfer.
        Read it on EV_READABLE (readinto), take result() on EV_END, then
        close() it."""
        return self._svc.open(url, buffer=BUFFER, deadline_ms=deadline_ms, idle_ms=idle_ms)

    def transfer(self, tid):
        return self._svc.transfer(tid)

    def end_id(self, arg):
        return zn.end_id(arg)

    def end_code(self, arg):
        return zn.end_code(arg)

    def ticks_ms(self):
        return self._svc.port.ticks_ms()

    def ticks_diff(self, a, b):
        return self._svc.port.ticks_diff(a, b)


def hand_over(sh):
    """The step hook: gives a running worker the facade once per
    (generation, service), then posts EV_NET."""
    p = sh.procs[WORKER]
    if p is None or sh.svc is None or not sh.runtime:
        return
    if STATE["gen"] == p.gen and STATE["svc"] is sh.svc:
        return
    if sh.z.occupant(WORKER) != p.gen or sh.z.phase(WORKER) != PHASE_RUNNING:
        return
    mods = sh.z.modules(WORKER)
    if mods is None:
        return
    mods["zeniba_net"] = Facade(sh.svc)
    rc = sh.z.post(WORKER, p.gen, EV_NET, 0)
    STATE["gen"], STATE["svc"] = p.gen, sh.svc
    INJECTED.append(p.gen)
    sh.log("netapi: zeniba_net handed to worker %d (post %d)" % (p.gen, rc))


def attach(sh):
    STATE["gen"], STATE["svc"] = 0, None
    del INJECTED[:]
    sh.on("step", lambda: hand_over(sh))
