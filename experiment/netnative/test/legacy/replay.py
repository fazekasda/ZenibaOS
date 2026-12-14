"""N01 replay harness: runs the real V1 worker (apps/minutely/worker.py)
against the real P07 network service (experiment/network-service/zeniba_net.py)
on the existing host rig (experiment/network-service/test/host_rig.py), with
the P06 paced HTTPS fixture serving synthetic bodies, and records one
deterministic trace per scenario.

The worker sees the real V1 facade: experiment/refapps/zeniba_netapi.py is
imported before any module replacement, and its Facade (1024-byte ring,
60 s deadline, 15 s idle defaults, transfer()/end_id()/end_code()/ticks)
is installed as `zeniba_net` for the scenario's lifetime. A thin subclass
observes open() and delegates through super(); nothing is re-implemented.

Standalone by design: nothing here registers into a shared test registry.
N05 (experiment/netnative/test/native, the isolated unix-port entry and
host runner) later imports run_scenario() and its trace format to register
these fixtures into the host check.

Trace determinism: request IDs are fixed per scenario and every run starts
a fresh fixture (new certificates, new event logs, counters from zero), so
the recorded traces carry no random values and no timing. Client events are
harness sequence numbers; server events keep the fixture log's order.
Timing-dependent values (per-delivery READABLE counts, poll counts, fixture
durations) are excluded; after the first real READABLE (recorded with its
transfer ID), READABLE deliveries collapse into one "body" event carrying
the worker's final byte count and rolling digest.
"""

import hashlib
import socket
import sys
import types
import urllib.parse
from pathlib import Path

LEGACY_DIR = Path(__file__).resolve().parent
REPO_ROOT = LEGACY_DIR.parents[3]  # experiment/netnative/test/legacy -> root
SERVICE_DIR = REPO_ROOT / "experiment" / "network-service"

# The real facade module, the P07 service and the host rig are imported
# read-only; this directory owns nothing they need. zeniba_netapi must be
# imported before any sys.modules replacement happens below.
sys.path.insert(0, str(SERVICE_DIR))
sys.path.insert(0, str(SERVICE_DIR / "test"))
sys.path.insert(0, str(REPO_ROOT / "experiment" / "refapps"))

import zeniba_net as zn  # noqa: E402  the real P07 service
import zeniba_netapi as netapi  # noqa: E402  the real V1 facade module
from host_rig import FIXTURE_HOST, Fixture, HostRig  # noqa: E402  host rig reuse

WORKER_PATH = REPO_ROOT / "apps" / "minutely" / "worker.py"
WORKER_REF = 31  # app ref for the worker instance in the fake supervisor
WORKER_SLOT = 1  # the fake supervisor's worker slot, like the P07 cases
TICK_MS = 10  # poll/dispatch quantum, same as the P07 acceptance cases

EV_NET = 0x4E10
NOTICE_STOPPED = 2

# Body recipe from docs/paced-transfer-fixture.md. run.py checks the
# computed SHA-256 against the manifest constant before any scenario runs,
# so a fixture change fails loudly instead of silently drifting.
BODY_DOMAIN = b"zenibaos-paced-v1:"
DEFAULT_SEED = "zenibaos"
DEFAULT_SIZE = 64 * 1024
BODY_SHA256 = "ac209b592a5202a8b8c5127367ac3d97113ffea1ec9b60202f27d51e5038862f"
REQUEST_PARAM_KEYS = ("size", "seed", "chunk", "first_pause_ms", "interval_ms", "framing")


def fixture_body(size=DEFAULT_SIZE, seed=DEFAULT_SEED):
    """The deterministic synthetic body the fixture serves, recomputed."""
    out = bytearray()
    index = 0
    while len(out) < size:
        block = hashlib.sha256(BODY_DOMAIN + seed.encode() + b":" + index.to_bytes(8, "big")).digest()
        out += block
        index += 1
    return bytes(out[:size])


def worker_digest(body):
    """The worker's rolling digest: d = (d * 31 + byte) mod 2**32."""
    d = 0
    for b in body:
        d = (d * 31 + b) & 0xFFFFFFFF
    return "%08x" % d


def code_name(code):
    return zn.NAMES[code] if 0 <= code < len(zn.NAMES) else str(code)


def reserve_port():
    """A loopback port reserved for the refused-connection case: bound but
    never listened on, and kept bound for the caller's lifetime so nothing
    else can take it. Connections to it get ECONNREFUSED."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    return s, s.getsockname()[1]


def paced_url(port, request_id, **params):
    q = urllib.parse.urlencode(sorted(params.items()))
    return "https://%s:%d/paced/%s?%s" % (FIXTURE_HOST, port, request_id, q)


# ---------------------------------------------------------------------------
# Stand-ins for the badge system modules the worker imports


class FakeZeniba:
    """The `_zeniba` surface the worker uses: read() of url.txt from the app
    folder (the V1-URL override) and after() for its poll timer. The worker
    never reaches Wi-Fi, storage or the launcher from here."""

    def __init__(self, url):
        self.url_file = url.encode("ascii")
        self.reads = []
        self.timers = []

    def read(self, name):
        self.reads.append(name)
        if name == "url.txt":
            return self.url_file
        raise OSError(2, "no such file")  # ENOENT: the built-in URL path

    def after(self, ms, fn, repeat=0):
        self.timers.append({"ms": ms, "fn": fn, "repeat": repeat})
        return len(self.timers)


class FakeIpc:
    """`zeniba_ipc` stand-in: records the service registration and replies."""

    def __init__(self):
        self.services = {}
        self.replies = []

    def register(self, name, handler):
        self.services[name] = handler

    def reply(self, rid, value):
        self.replies.append((rid, dict(value)))


class ObservedFacade(netapi.Facade):
    """The real V1 facade, observed. open() records the transfer ID and the
    ring/deadline/idle the worker actually got (the V1 contract: 1024-byte
    ring, 60 s deadline, 15 s idle, from zeniba_netapi's defaults), then
    delegates through super(). Everything else is the facade's own code."""

    def __init__(self, svc, record, state):
        super().__init__(svc)
        self._record = record
        self._state = state

    def open(self, url, *args, **kwargs):
        try:
            t = super().open(url, *args, **kwargs)
        except Exception as e:  # noqa: BLE001 - record it, then re-raise
            self._record("open_error", error=repr(e))
            raise
        # Keep the worker's own Transfer object reachable for the scenario
        # runner (owner-context operations use it, never the private table).
        self._state["transfer"] = t
        self._record("open", tid=t.id, buffer=len(t._ring),
                     deadline_ms=t.deadline_ms, idle_ms=t.idle_ms)
        return t


class WorkerApp:
    """One freshly loaded copy of apps/minutely/worker.py, wrapped so the
    harness records the events the worker receives in order. Module state
    (S, LATEST, STARTS) is fresh per scenario, like a fresh worker process
    on the badge. The worker hardcodes `import zeniba_net` inside on_event,
    so the facade stays in sys.modules for the scenario's lifetime; the
    scenario runner restores the real module afterwards."""

    def __init__(self, record):
        self._record = record
        self._settled = False
        self._readable_seen = False
        self.closed = False
        src = WORKER_PATH.read_text()
        self.mod = types.ModuleType("zeniba_minutely_worker")
        self.mod.__file__ = str(WORKER_PATH)
        exec(compile(src, str(WORKER_PATH), "exec"), self.mod.__dict__)

    def start(self, ctx):
        self._record("start")
        self.mod.start(ctx)

    def on_event(self, ctx, kind, arg):
        if self.closed:
            # Even a repeated READABLE must remain visible after cancellation.
            self._record("after_close", event_kind=kind)
        if kind == EV_NET:
            self._record("ev_net")
        elif kind == zn.EV_READABLE and not self._readable_seen:
            # The first real READABLE: the service only posts it when the
            # ring holds bytes, and arg carries the transfer ID.
            self._readable_seen = True
            self._record("readable", tid=arg)
        elif kind == zn.EV_END:
            self._record("end", code=code_name(zn.end_code(arg)), tid=zn.end_id(arg))
        try:
            self.mod.on_event(ctx, kind, arg)
        except zn.NetError as e:
            # A closed or foreign transfer raising inside the worker would
            # mean an event was delivered it must not see; record it so the
            # "no delivery after cancel" check can fail on it.
            self._record("event_error", event_kind=kind, error=str(e))

    def settle(self):
        """Records the collapsed body summary and the published result once
        the worker has finished its transfer, whether through EV_END or a
        synchronous open failure. Called from the pump after each dispatch
        batch, so ordering stays arrival order."""
        if self._settled or self.mod.LATEST["seq"] == 0:
            return
        self._settled = True
        self._record("body", bytes=self.mod.S["size"], digest=self.mod.LATEST["body_digest"])
        self._record("result", status=self.mod.LATEST["status"], latest_seq=self.mod.LATEST["seq"])


# ---------------------------------------------------------------------------
# Scenario runner


def server_events(fx, request_id, params):
    """The fixture log's events for one request ID, in log order, minus
    timing and peer details. Request IDs never collide across scenarios."""
    out = []
    for e in fx.events("good"):
        if e.get("request_id") != request_id:
            continue
        kind = e["event"]
        entry = {"side": "server", "kind": kind}
        if kind in ("request", "repeat_detected", "aborted"):
            entry["count"] = e["count"]
        if kind == "request":
            entry["params"] = {k: e[k] for k in REQUEST_PARAM_KEYS if k in e}
        elif kind == "first_chunk":
            entry["bytes"] = e["bytes"]
        elif kind == "pause":
            entry["ms"] = e["ms"]
        elif kind == "complete":
            entry["bytes"] = e["bytes"]
            entry["sha256"] = e["sha256"]
        elif kind == "aborted":
            # Socket buffering can admit an extra write before the reset.
            entry["partial"] = params["chunk"] <= e["bytes"] < params["size"]
        out.append(entry)
    return out


def run_scenario(rig, spec):
    """Runs one scenario end to end and returns its trace dict.

    spec keys: name, request_id, params, url, pump_ms (wall budget for the
    main wait), wait(rig, state) -> bool (when to stop pumping), optional
    act(rig, state) run once after wait returns True, and settle_until /
    settle_ms for extra pumping after act (the cancelled scenario waits
    here for the server's late `aborted` record).

    state carries: record, app, generation, transfer (the Transfer object
    the facade handed the worker, kept for owner-context operations).
    """
    trace = {"case": spec["name"], "request_id": spec["request_id"],
             "params": spec["params"], "events": [], "result": None,
             "counters": {}, "checks": []}
    seq = [0]
    zeniba = FakeZeniba(spec["url"])
    ipc = FakeIpc()
    state = {"record": None, "app": None, "generation": 0, "transfer": None}

    def record(kind, **fields):
        seq[0] += 1
        entry = {"seq": seq[0], "kind": kind}
        entry.update(fields)
        trace["events"].append(entry)

    state["record"] = record
    facade = ObservedFacade(rig.svc, record, state)
    svc = rig.svc
    ended_before = list(svc.stats["ended"])
    opened_before = svc.stats["opened"]
    end_posts_before = svc.stats["end_posts"]

    def pump(ms, until=None):
        end = rig.port.ticks_add(rig.port.ticks_ms(), ms)
        while rig.port.ticks_diff(end, rig.port.ticks_ms()) > 0:
            svc.poll()
            rig.sv.run(TICK_MS)
            for notice in rig.sv.notices():
                if notice[0] == NOTICE_STOPPED:
                    svc.instance_stopped(notice[1], notice[2])
            if state["app"] is not None:
                state["app"].settle()
            if until is not None and until(rig, state):
                return True
        return until is not None and until(rig, state)

    def factory():
        state["app"] = WorkerApp(record)
        return state["app"]

    saved = {}
    for mod_name, fake in (("_zeniba", zeniba), ("zeniba_ipc", ipc), ("zeniba_net", facade)):
        saved[mod_name] = sys.modules.get(mod_name)
        sys.modules[mod_name] = fake
    try:
        rig.sv.register(WORKER_REF, factory)
        generation = rig.sv.spawn_worker(WORKER_REF)
        if generation <= 0:
            raise RuntimeError("worker spawn failed")
        state["generation"] = generation
        # The system hands the facade to the worker as EV_NET, the way the
        # badge shell does once the instance is running.
        rig.sv.post(WORKER_SLOT, generation, EV_NET, 0)
        reached = pump(spec["pump_ms"], spec.get("wait"))
        if not reached:
            record("pump_timeout")
        if spec.get("act") is not None:
            spec["act"](rig, state)
        pump(spec.get("settle_ms", 300), spec.get("settle_until"))
        # Stop the worker like the launcher would; the service ends and
        # forgets whatever the worker still held.
        rig.sv.stop(WORKER_SLOT, generation)
        pump(200)
    finally:
        for mod_name, original in saved.items():
            if original is None:
                sys.modules.pop(mod_name, None)
            else:
                sys.modules[mod_name] = original

    app = state["app"]
    latest = app.mod.LATEST
    trace["events"].extend(server_events(rig.fixture, spec["request_id"], spec["params"]))

    result = {"latest_seq": latest["seq"]}
    if latest["seq"]:
        result["status"] = latest["status"]
        result["code"] = zn.NAMES[latest["status"]] if 0 <= latest["status"] < len(zn.NAMES) else str(latest["status"])
        result["body_bytes"] = app.mod.S["size"]
        result["body_digest"] = latest["body_digest"]
    else:
        result["status"] = None
    terminal = [e for e in trace["events"] if e["kind"] in ("complete", "aborted")]
    if terminal:
        result["server_terminal"] = terminal[-1]["kind"]
        if terminal[-1]["kind"] == "complete":
            result["server_sha256"] = terminal[-1]["sha256"]
    trace["result"] = result

    ended_delta = {}
    for code, n in enumerate(svc.stats["ended"]):
        d = n - ended_before[code]
        if d:
            ended_delta[zn.NAMES[code]] = d
    s = svc.stats
    trace["counters"] = {
        "worker": {
            "starts": len(app.mod.STARTS),
            "latest_seq": latest["seq"],
            "latest_status": latest["status"],
            # Byte count is only stable when the worker published a result;
            # cancellation can interrupt the first read at any byte.
            "body_bytes": app.mod.S["size"] if latest["seq"] else None,
        },
        "service": {
            "opened": s["opened"] - opened_before,
            "ended": ended_delta,
            "end_posts": s["end_posts"] - end_posts_before,
            "double_end": s["double_end"],
            "active_final": svc.active(),
            "sockets_open_final": len(rig.port.open_sockets),
            "dns_pending_final": rig.port.dns_pending(),
        },
        "server": {
            "request_events": sum(1 for e in trace["events"] if e["kind"] == "request"),
            "request_count": max([e["count"] for e in trace["events"] if e["kind"] == "request"], default=0),
            "repeat_detected": sum(1 for e in trace["events"] if e["kind"] == "repeat_detected"),
        },
        "dispatch": {
            "ends_delivered": sum(1 for e in trace["events"] if e["kind"] == "end"),
            "event_errors": sum(1 for e in trace["events"] if e["kind"] == "event_error"),
        },
    }
    return trace


def build_rig():
    """Fresh fixture (new throwaway certificates, empty logs) plus the host
    rig wired to the real service, joined and up."""
    fx = Fixture().start()
    rig = HostRig(fx)
    rig.svc.join()
    end = rig.port.ticks_add(rig.port.ticks_ms(), 10000)
    while rig.port.ticks_diff(end, rig.port.ticks_ms()) > 0:
        rig.svc.poll()
        rig.sv.run(TICK_MS)
        if rig.svc.link == zn.LINK_UP:
            break
    if rig.svc.link != zn.LINK_UP:
        raise RuntimeError("fixture link never came up")
    return fx, rig
