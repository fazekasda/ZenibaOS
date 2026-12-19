# SPDX-License-Identifier: Apache-2.0
# N44: the worker handover (firmware/runtime/zeniba_net_handover.c) on the unix
# port. _zhtest plays the supervisor, the worker's dispatcher and the module
# cache. The V1 oracle is hand_over() of zeniba_netapi.py, loaded on the same
# port. Prints "case_<name>: ok" for each case and "handover: ok" last. A
# failing case prints "FAIL <name>" and the reason, then exits.
import sys

import _zhtest as zh
import zeniba_netapi as v1api

if sys.implementation._build != "zeniba-nethandover":
    raise SystemExit("wrong port: " + sys.implementation._build)

FG, WK = 0, 1
STARTING, RUNNING, HELD, STOPPING = 1, 2, 3, 4
EV_NET = 0x4E10
ERR_STALE, ERR_FULL = -3, -5
CASE = ["start"]

# Indices of stats().
(S_STEPS, S_OPENED, S_OPEN_REFUSED, S_OPEN_FAILED, S_INSTALLED, S_INSTALL_FAILED, S_INSTALL_STALE,
 S_POSTS, S_POST_FULL, S_POST_STALE, S_DROPPED) = range(11)
# Indices of state(slot).
(T_OPS, T_ROOTS, T_QUEUED, T_OK, T_FULL, T_STALE, T_LOCK, T_SVLOCK) = range(8)


class Fail(Exception):
    pass


def check(cond, what):
    if not cond:
        raise Fail("%s: %s" % (CASE[0], what))


def eq(a, b, what):
    if a != b:
        raise Fail("%s: %s: %r != %r" % (CASE[0], what, a, b))


def stat(i):
    return zh.stats()[i]


def st(i, slot=WK):
    return zh.state(slot)[i]


def has_facade(slot=WK):
    m = zh.modules(slot)
    return m is not None and "zeniba_net" in m


def clean():
    """No lock held and no supervisor call made under the lock."""
    eq(st(T_LOCK), 0, "port lock released")
    eq(st(T_SVLOCK), 0, "supervisor never called under the lock")


def fresh():
    zh.reset()
    zh.service(False)


def boot(phase=RUNNING, slot=WK):
    g = zh.launch(slot)
    zh.set_phase(slot, phase)
    return g


def turn():
    """One round of the shell: a step, the worker's dispatcher, a step, the
    dispatcher again."""
    zh.step()
    zh.dispatch(WK)
    zh.step()
    zh.dispatch(WK)


def settle(n=4):
    for _ in range(n):
        turn()
    return zh.take(WK)


# ---------------------------------------------------------------------------


def case_install_then_post():
    fresh()
    zh.service(True)
    g = boot(STARTING)
    zh.step()
    eq(stat(S_OPENED), 0, "no install while start() runs")
    eq(st(T_OPS), 0, "no entry while start() runs")
    zh.set_phase(WK, RUNNING)
    zh.step()
    eq(stat(S_OPENED), 1, "one install operation opened")
    eq(st(T_OPS), 1, "it uses one entry")
    check(not has_facade(), "nothing installed before the dispatcher ran")
    eq(st(T_QUEUED), 0, "nothing posted before the install")
    eq(zh.dispatch(WK), 1, "the dispatcher ran the operation event")
    check(has_facade(), "facade installed by the dispatcher")
    check(zh.modules(WK)["zeniba_net"] is zh.facade(), "it is the native facade object")
    eq(st(T_OPS), 0, "entry given back")
    eq(st(T_ROOTS), 0, "root cleared")
    eq(zh.take(WK), [], "no event for the worker yet")
    eq(st(T_QUEUED), 0, "EV_NET is not posted by the install")
    zh.step()
    eq(st(T_QUEUED), 1, "EV_NET posted after the install")
    check(has_facade(), "the facade was there when the event was queued")
    zh.dispatch(WK)
    eq(zh.take(WK), [(EV_NET, 0)], "the worker saw EV_NET once")
    for _ in range(6):
        turn()
    eq(zh.take(WK), [], "no second EV_NET")
    eq(stat(S_OPENED), 1, "no second install")
    eq(stat(S_INSTALLED), 1, "installed once")
    eq(stat(S_POSTS), 1, "posted once")
    f = zh.modules(WK)["zeniba_net"]
    eq((f.EV_NET, f.EV_READABLE, f.EV_END, f.OK), (0x4E10, 0x4E01, 0x4E02, 0), "frozen V1 numbers")
    check(g == 1, "generation")
    clean()


def case_other_slot_and_modules_untouched():
    fresh()
    zh.service(True)
    boot(RUNNING, FG)
    boot(RUNNING, WK)
    zh.modules(WK)["keep"] = 1
    zh.modules(FG)["keep"] = 2
    settle()
    check(not has_facade(FG), "the foreground gets nothing")
    check("zeniba_net" not in zh.modules(FG), "foreground cache untouched")
    eq(zh.take(FG), [], "no event for the foreground")
    eq((zh.modules(WK)["keep"], zh.modules(FG)["keep"]), (1, 2), "other entries kept")
    check(has_facade(WK), "the worker has it")
    eq(stat(S_POSTS), 1, "one post")
    clean()


def case_early_worker():
    fresh()
    g = boot(RUNNING)
    for _ in range(5):
        turn()
    eq(stat(S_OPENED), 0, "no service, no install")
    check(not has_facade(), "no facade without a service")
    eq(zh.take(WK), [], "no event without a service")
    eq(st(T_OPS), 0, "no entry used")
    zh.service(True)
    check(not has_facade(), "service start alone installs nothing")
    zh.step()
    eq(stat(S_OPENED), 1, "the service start is noticed by the next step")
    zh.dispatch(WK)
    zh.step()
    zh.dispatch(WK)
    eq(zh.take(WK), [(EV_NET, 0)], "EV_NET once")
    check(has_facade(), "facade there")
    # A worker that is still starting when the service comes up waits.
    fresh()
    zh.service(True)
    boot(STARTING)
    for _ in range(3):
        turn()
    check(not has_facade(), "STARTING gets nothing")
    zh.set_phase(WK, RUNNING)
    eq(settle(), [(EV_NET, 0)], "handed over once start() returned")
    # HELD or STOPPING workers are not given the facade.
    fresh()
    zh.service(True)
    boot(STOPPING)
    for _ in range(3):
        turn()
    eq(stat(S_OPENED), 0, "STOPPING gets nothing")
    clean()


def case_full_queue_retries():
    fresh()
    zh.service(True)
    boot()
    zh.step()
    zh.dispatch(WK)
    check(has_facade(), "installed")
    obj = zh.modules(WK)["zeniba_net"]
    zh.fill(WK, 8)  # the shell's own posts filled the queue
    eq(st(T_QUEUED), 8, "queue full")
    zh.step()
    zh.step()
    eq(stat(S_POST_FULL), 2, "two refused posts, each retried on the next step")
    eq(stat(S_POSTS), 0, "none accepted")
    check(zh.modules(WK)["zeniba_net"] is obj, "the same facade stays")
    eq(stat(S_OPENED), 1, "no reinstall while the post is refused")
    eq(stat(S_INSTALLED), 1, "installed once")
    zh.dispatch(WK)  # the worker drains its queue
    eq(len(zh.take(WK)), 8, "fillers delivered first")
    zh.step()
    zh.dispatch(WK)
    eq(zh.take(WK), [(EV_NET, 0)], "EV_NET delivered after the retry")
    for _ in range(5):
        turn()
    eq(zh.take(WK), [], "never twice")
    eq(stat(S_POSTS), 1, "one accepted post")
    eq(stat(S_OPENED), 1, "still one install")
    clean()


def case_full_queue_blocks_install_event():
    # The install operation event waits behind the worker's own events; the
    # runtime retries a refused post, so the install still happens.
    fresh()
    zh.service(True)
    boot()
    zh.fill(WK, 8)
    zh.step()
    check(not has_facade(), "not yet")
    eq(zh.dispatch(WK), 9, "eight events, then the operation")
    zh.take(WK)
    check(has_facade(), "installed after the queue drained")
    zh.step()
    zh.dispatch(WK)
    eq(zh.take(WK), [(EV_NET, 0)], "EV_NET once")
    clean()


def case_replacement():
    # Replaced after the install, before the post.
    fresh()
    zh.service(True)
    g1 = boot()
    zh.step()
    zh.dispatch(WK)
    check(has_facade(), "installed for the first worker")
    zh.stop(WK)
    g2 = boot()
    check(g2 != g1, "a new generation")
    check(not has_facade(), "the new worker has a new, empty cache")
    zh.step()
    eq(stat(S_DROPPED), 1, "the record of the old worker was dropped")
    eq(stat(S_POSTS), 0, "no EV_NET for the old worker, and none yet for the new one")
    eq(stat(S_POST_STALE), 0, "the old generation was never posted to")
    eq(settle(), [(EV_NET, 0)], "the new worker gets exactly one EV_NET")
    eq(stat(S_INSTALLED), 2, "one install per worker")
    # Replaced while the install operation is pending: stop cancels it.
    fresh()
    zh.service(True)
    boot()
    zh.step()
    eq(st(T_OPS), 1, "operation pending")
    eq(zh.stop(WK), 1, "the stop cancelled the install operation")
    boot()
    zh.step()
    eq(stat(S_DROPPED), 1, "dropped")
    eq(stat(S_OPENED), 2, "a new operation for the new worker")
    eq(settle(), [(EV_NET, 0)], "one EV_NET")
    eq(stat(S_INSTALLED), 1, "only the new worker was installed")
    eq(stat(S_INSTALL_STALE), 0, "the cancelled callback never ran")
    # The worker exits and nothing replaces it.
    fresh()
    zh.service(True)
    boot()
    settle()
    zh.stop(WK)
    for _ in range(3):
        turn()
    eq(stat(S_POSTS), 1, "nothing for an empty slot")
    eq(stat(S_OPENED), 1, "nothing opened for an empty slot")
    # The supervisor refuses the post as stale at the last moment.
    fresh()
    zh.service(True)
    boot()
    zh.step()
    zh.dispatch(WK)
    zh.force_post(ERR_STALE)
    zh.step()
    eq(stat(S_POST_STALE), 1, "stale post counted")
    eq(stat(S_POSTS), 0, "not accepted")
    for _ in range(3):
        turn()
    eq(zh.take(WK), [], "a stale generation is not retried")
    eq(stat(S_OPENED), 1, "and not installed again")
    # A worker that starts stopping after the install is not posted to.
    fresh()
    zh.service(True)
    boot()
    zh.step()
    zh.dispatch(WK)
    zh.set_phase(WK, STOPPING)
    zh.step()
    eq(st(T_QUEUED), 0, "no event for a stopping worker")
    eq(st(T_STALE), 0, "not even attempted")
    clean()


def case_service_epoch():
    # The service restarts while the install is pending: the old callback must
    # not install, and the new service gets its own.
    fresh()
    zh.service(True)
    boot()
    zh.step()
    zh.service(False)
    zh.service(True)
    eq(zh.dispatch(WK), 1, "the old operation still runs")
    check(not has_facade(), "but installs nothing for a service that is gone")
    eq(stat(S_INSTALL_STALE), 1, "counted")
    eq(st(T_OPS), 0, "it gave its entry back")
    eq(settle(), [(EV_NET, 0)], "the new service's install and post")
    eq(stat(S_INSTALLED), 1, "one install")
    # The service stops while the install is pending and stays down.
    fresh()
    zh.service(True)
    boot()
    zh.step()
    zh.service(False)
    zh.dispatch(WK)
    check(not has_facade(), "no install for a stopped service")
    eq(st(T_OPS), 0, "entry given back")
    for _ in range(3):
        turn()
    eq(stat(S_OPENED), 1, "nothing more while the service is down")
    eq(zh.take(WK), [], "no event")
    zh.service(True)
    eq(settle(), [(EV_NET, 0)], "one EV_NET after the service starts")
    clean()


def case_wake():
    # Sleep: the service quiesces and starts again. The same worker is told
    # again, once, with the same facade object.
    fresh()
    zh.service(True)
    boot()
    eq(settle(), [(EV_NET, 0)], "first service")
    obj = zh.modules(WK)["zeniba_net"]
    zh.service(False)
    for _ in range(4):
        turn()
    eq(zh.take(WK), [], "nothing while quiesced")
    eq(stat(S_OPENED), 1, "no install while quiesced")
    check(zh.modules(WK)["zeniba_net"] is obj, "the facade stays in the cache")
    zh.service(True)
    eq(settle(), [(EV_NET, 0)], "second service: one more EV_NET")
    check(zh.modules(WK)["zeniba_net"] is obj, "the same object")
    eq(stat(S_INSTALLED), 2, "one install per service")
    eq(stat(S_POSTS), 2, "one post per service")
    # A normal boot after wake: the worker is gone, a new one starts later.
    zh.service(False)
    zh.stop(WK)
    for _ in range(3):
        turn()
    zh.service(True)
    for _ in range(3):
        turn()
    eq(stat(S_OPENED), 2, "no worker, nothing opened")
    boot()
    eq(settle(), [(EV_NET, 0)], "the next worker gets its one EV_NET")
    eq(stat(S_POSTS), 3, "three in all")
    # A worker replaced while the service is down gets nothing until it is up.
    zh.service(False)
    zh.stop(WK)
    boot()
    for _ in range(3):
        turn()
    check(not has_facade(), "no facade while down")
    zh.service(True)
    eq(settle(), [(EV_NET, 0)], "one after the service is up")
    clean()


def case_operation_entries():
    fresh()
    zh.service(True)
    boot()
    held = zh.ops(WK, 8)
    eq(len(held), 8, "the app holds every entry")
    for _ in range(3):
        turn()
    eq(stat(S_OPENED), 0, "no entry, no install")
    check(stat(S_OPEN_REFUSED) >= 3, "each step noticed")
    check(not has_facade(), "no facade")
    eq(zh.take(WK), [], "no EV_NET without the facade")
    check(zh.release(WK, held[0]), "the app frees one entry")
    eq(settle(), [(EV_NET, 0)], "the next steps hand over")
    eq(st(T_OPS), 7, "the app's seven remain; the install's entry is back")
    eq(st(T_ROOTS), 7, "roots of the app untouched")
    clean()


def case_open_failure():
    fresh()
    zh.service(True)
    boot()
    zh.fail_handle(1)
    zh.step()
    eq(stat(S_OPEN_FAILED), 1, "the allocation failure stayed inside the step")
    eq(stat(S_OPENED), 0, "nothing opened")
    eq(st(T_OPS), 0, "the entry was given back")
    eq(st(T_ROOTS), 0, "nothing rooted")
    eq(settle(), [(EV_NET, 0)], "the next step succeeds")
    clean()


def case_install_failure():
    fresh()
    zh.service(True)
    boot()
    zh.step()
    zh.drop_modules(WK)  # the cache is gone when the dispatcher runs
    zh.dispatch(WK)  # must not raise: that would stop the worker
    eq(stat(S_INSTALL_FAILED), 1, "counted")
    eq(st(T_OPS), 0, "entry given back")
    eq(zh.take(WK), [], "no event")
    zh.new_modules(WK)
    eq(settle(), [(EV_NET, 0)], "retried and handed over")
    eq(stat(S_INSTALLED), 1, "installed once")
    clean()


def case_lost_entry():
    # The install entry vanishes without its callback running.
    fresh()
    zh.service(True)
    boot()
    zh.step()
    eq(zh.drop_ops(WK), 1, "entry gone")
    zh.step()
    eq(stat(S_OPENED), 1, "the step noticed and reset the record")
    eq(settle(), [(EV_NET, 0)], "handed over after a reopen")
    eq(stat(S_OPENED), 2, "one reopen")
    eq(stat(S_INSTALLED), 1, "one install")
    clean()


def case_post_recheck():
    # The worker is replaced between the step's first look and the post.
    fresh()
    zh.service(True)
    boot()
    zh.step()
    zh.dispatch(WK)
    zh.race(3)  # 1,2: step start; 3: the recheck before the post
    zh.step()
    eq(stat(S_POST_STALE), 1, "stale post counted")
    eq(st(T_STALE), 0, "the supervisor was never asked for a gone generation")
    eq(stat(S_POSTS), 0, "nothing accepted")
    clean()


def case_system_calls_do_not_raise():
    # Steps with no worker, no cache, a closed table or a full queue raise
    # nothing into the shell.
    fresh()
    zh.service(True)
    for _ in range(3):
        zh.step()
    boot()
    zh.drop_modules(WK)
    zh.step()
    zh.dispatch(WK)
    zh.step()
    zh.stop(WK)
    zh.step()
    clean()


# ---- the V1 oracle ----------------------------------------------------------


class Proc:
    def __init__(self, gen):
        self.gen = gen


class Zone:
    def __init__(self):
        self.occupants, self.phases, self.mods, self.queues = {}, {}, {}, {}
        self.posts = []

    def occupant(self, slot):
        return self.occupants.get(slot)

    def phase(self, slot):
        return self.phases.get(slot)

    def modules(self, slot):
        return self.mods.get(slot)

    def post(self, slot, gen, kind, arg):
        if self.occupants.get(slot) != gen:
            return -3
        self.queues.setdefault(gen, []).append((kind, arg))
        self.posts.append((gen, kind, arg))
        return 0


class Shell:
    def __init__(self):
        self.procs = {0: None, WK: None}
        self.svc = None
        self.runtime = True
        self.z = Zone()
        self.hooks = []

    def on(self, event, hook):
        self.hooks.append(hook)

    def log(self, line):
        pass

    def step(self):
        for h in self.hooks:
            h()


def lcg(x):
    return (x * 1103515245 + 12345) & 0x7FFFFFFF


def run_sequence(seed, length):
    """The same random sequence of shell moves on V1 and on the native
    handover. Returns the number of observations compared and the differences."""
    sh = Shell()
    v1api.attach(sh)
    fresh()
    gen = [0]  # the native test supervisor numbers generations from 1
    v1_gen = [0]
    x = seed
    compared = diffs = 0
    svc_up = False
    worker = None  # (v1 gen) or None
    phase = None
    nat_events = {}  # native generation -> EV_NET count
    v1_events = {}
    pairing = {}  # v1 gen -> native gen
    for step in range(length):
        x = lcg(x)
        op = (x >> 8) % 8
        label = None
        if op == 0 and worker is None:
            v1_gen[0] += 1
            worker = v1_gen[0]
            phase = STARTING
            sh.procs[WK] = Proc(worker)
            sh.z.occupants[WK] = worker
            sh.z.phases[WK] = STARTING
            sh.z.mods[WK] = {}
            pairing[worker] = zh.launch(WK)
            zh.set_phase(WK, STARTING)
            label = "launch"
        elif op == 1 and worker is not None and phase == STARTING:
            phase = RUNNING
            sh.z.phases[WK] = RUNNING
            zh.set_phase(WK, RUNNING)
            label = "running"
        elif op == 2 and worker is not None:
            sh.procs[WK] = None
            sh.z.occupants[WK] = None
            sh.z.phases[WK] = None
            sh.z.mods[WK] = None
            zh.stop(WK)
            worker = None
            label = "stop"
        elif op == 3 and not svc_up:
            svc_up = True
            sh.svc = object()
            zh.service(True)
            label = "service up"
        elif op == 4 and svc_up:
            svc_up = False
            sh.svc = None
            zh.service(False)
            label = "service down"
        else:
            label = "turn"
        # One round for each side.
        sh.step()
        turn()
        # Compare what each worker generation has seen so far.
        if worker is not None:
            n = zh.take(WK)
            nat_events[pairing[worker]] = nat_events.get(pairing[worker], 0) + len(n)
            for (kind, arg) in n:
                if (kind, arg) != (EV_NET, 0):
                    diffs += 1
            v1_events[worker] = len(sh.z.queues.get(worker, []))
            a = v1_events[worker]
            b = nat_events.get(pairing[worker], 0)
            fa = isinstance(sh.z.mods[WK].get("zeniba_net"), v1api.Facade)
            fb = has_facade()
            compared += 2
            if a != b or fa != fb:
                diffs += 1
                print("DIFF", seed, step, label, "events", a, b, "facade", fa, fb)
                return compared, diffs
    return compared, diffs


def case_differential_sequences():
    total = diffs = 0
    for seed in range(1, 301):
        n, d = run_sequence(seed * 7919, 60)
        total += n
        diffs += d
    print("note differential sequences: 300 sequences, %d observations compared with V1, %d differences" % (total, diffs))
    eq(diffs, 0, "differences from V1")


CASES = [
    ("install_then_post", case_install_then_post),
    ("other_slot_and_modules_untouched", case_other_slot_and_modules_untouched),
    ("early_worker", case_early_worker),
    ("full_queue_retries", case_full_queue_retries),
    ("full_queue_blocks_install_event", case_full_queue_blocks_install_event),
    ("replacement", case_replacement),
    ("service_epoch", case_service_epoch),
    ("wake", case_wake),
    ("operation_entries", case_operation_entries),
    ("open_failure", case_open_failure),
    ("install_failure", case_install_failure),
    ("lost_entry", case_lost_entry),
    ("post_recheck", case_post_recheck),
    ("system_calls_do_not_raise", case_system_calls_do_not_raise),
    ("differential_sequences", case_differential_sequences),
]

for name, fn in CASES:
    CASE[0] = name
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        print("FAIL %s" % name)
        print(e if isinstance(e, Fail) else "%s: %r" % (type(e).__name__, e))
        raise SystemExit(1)
    print("case_%s: ok" % name)
print("handover: ok")
