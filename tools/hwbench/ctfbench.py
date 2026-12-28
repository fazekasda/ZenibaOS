# SPDX-License-Identifier: Apache-2.0
"""The CTF bench run (CTF22): the laptop joins the badge's own hotspot, plays
the game over HTTP and checks that the hotspot really ends. docs/ctf-bench.md
has what it needs and what a person still does.

    ctfbench.py backup  --serial S [--go]
    ctfbench.py run     --serial S --iface IF [--monitor IF2] [--hands] [--go]
    ctfbench.py restore

Without --go nothing is touched: the command says what it would do. BENCH is
the bench's private directory (mode 700) with the backup of the badge, and
HWBENCH_SESSION is a new directory for the results.

`run` exits 0 if every required case passed, 1 if one failed or the run broke
off, and 2 if it refused to start or a required case was not checked.
"""

import argparse
import glob
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import ctfair  # noqa: E402
import ctfbadge  # noqa: E402
import ctflaptop  # noqa: E402
import ctfplay  # noqa: E402
import devices  # noqa: E402
import evidence  # noqa: E402
import repl  # noqa: E402
import report  # noqa: E402

PHASE = "CTF22"
VERSION_TAG = "zenibaos-ctf"  # in os.uname().version of the image tufty2350-ctf
MARK = {"pass": "PASS", "fail": "FAIL", "skip": "NOT CHECKED"}

# Seconds from the action to the first scan without the network
# (docs/ctf-radio.md, "How it ends"). The buttons and the scan need some of it.
LIMITS = {"end.stop": 5, "end.processes": 5, "end.sleep": 5, "end.disk": 5, "end.soft-reset": 5, "end.reset": 5,
          "end.fault": 5, "end.stall": 25}  # the timer of core 0 is 20 s
EARLIEST = {"end.stall": 18}  # gone sooner is not the work of that timer
CAPTURE_CASES = ("air.beacon-rate", "air.capture")  # need --monitor
RETURN_WATCH_S = 30  # it must not come back by itself for this long
# What a badge that stops answering raises.
BADGE_ERRORS = (ctfbadge.BadgeError, repl.ReplError, repl.ReplTimeout, OSError)
UP_WAIT_S = 20

CASES = [
    ("prepare.badge", "Badge, port and image version"),
    ("prepare.backup", "Verified backup of both volumes"),
    ("prepare.settings", "Hotspot settings and installed package"),
    ("prepare.laptop", "Laptop network state recorded"),
    ("start.none-after-reset", "No access point after a reset"),
    ("start.none-before", "No access point before Controls starts one"),
    ("start.hotspot", "Controls starts the hotspot"),
    ("air.scan", "Name and channel"),
    ("air.width", "20 MHz, no HT or VHT"),
    ("air.security", "WPA2 with AES only, no open network"),
    ("air.wps", "No WPS"),
    ("air.rates", "Basic and supported rates"),
    ("air.interval", "Beacon interval"),
    ("air.beacon-rate", "Beacon rate (capture)"),
    ("air.capture", "Frames of the badge (capture)"),
    ("join.wrong-key", "A wrong key is refused"),
    ("join.key", "Join with the key of the join screen"),
    ("join.dhcp", "DHCP address and lease"),
    ("join.route", "Only this adapter leads to the badge"),
    ("join.no-router-dns", "No router and no DNS server"),
    ("join.no-internet", "No way to the internet through the badge"),
    ("play.files", "Page files"),
    ("play.join", "Two players join"),
    ("play.taken", "A running name is taken"),
    ("play.third", "A third player is refused"),
    ("play.sessions", "Sessions cannot be used by others"),
    ("play.wait", "Wrong answers and the wait"),
    ("play.rounds", "All three rounds"),
    ("play.repeat", "A repeated answer adds nothing"),
    ("play.scores", "Scores"),
    ("play.board", "Leaderboard"),
    ("refuse.malformed", "Malformed requests"),
    ("refuse.oversized-head", "Oversized head and path"),
    ("refuse.oversized-body", "Oversized body"),
    ("refuse.slow-head", "Slow head"),
    ("refuse.slow-body", "Slow body"),
    ("refuse.connections", "More connections than places"),
    ("refuse.unknown", "Unknown routes"),
    ("refuse.host-origin", "Host, Origin and method"),
    ("end.stop", "Stop in Controls"),
    ("end.home", "HOME and another app keep the hotspot"),
    ("end.processes", "Worker stopped in Processes"),
    ("end.sleep", "Sleep"),
    ("end.soft-reset", "Soft reset"),
    ("end.reset", "Reset"),
    ("end.stall", "Core 0 stops: the 20 s timer"),
    ("end.disk", "USB disk mode"),
    ("end.fault", "Hard fault"),
    ("restore.badge", "Badge restarted at the end"),
    ("restore.laptop", "Laptop network restored"),
]


class Refused(Exception):
    """A precondition is missing. Nothing was changed."""


class NotChecked(Exception):
    """An end could not be caused or judged."""


class NotBound(Exception):
    """A socket could not be tied to the adapter, so nothing is sent. Not an
    OSError: that would count as the badge's refusal."""


class Results:
    def __init__(self, out=print, mask=None):
        self.cases = {}
        self.out = out
        self.secrets = []  # never written; the session checks for them too
        # Masked, but not for the session's check: a connection can be named
        # like a word of a case.
        self.names = []

    def mask(self, value):
        """value with every secret and name replaced in each of its strings."""
        if isinstance(value, dict):
            return {k: self.mask(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.mask(v) for v in value]
        if isinstance(value, str):
            for s in self.secrets + self.names:
                value = re.sub(re.escape(s), "[redacted]", value, flags=re.IGNORECASE)
        return value

    def add(self, case, verdict, note="", data=None, way=""):
        data = self.mask(json.loads(json.dumps(data or {})))
        note = self.mask(note)
        self.cases[case] = {"id": case, "title": dict(CASES).get(case, case), "verdict": verdict, "note": note,
                            "data": data, "way": way}
        numbers = " ".join("%s=%s" % (k, json.dumps(v)) for k, v in data.items())
        self.out("%-11s %-24s %s%s" % (MARK[verdict], case, note, " | " + numbers if numbers else ""))

    def extend(self, rows, way=""):
        for case, verdict, note, data in rows:
            self.add(case, verdict, note, data, way)

    def finish(self):
        """Cases that never ran are not checked."""
        for case, _ in CASES:
            if case not in self.cases:
                self.add(case, "skip", "the run did not get there")
        return [self.cases[c] for c, _ in CASES] + [v for k, v in self.cases.items() if k not in dict(CASES)]

    def failed(self):
        return any(c["verdict"] == "fail" for c in self.cases.values())

    def exit_code(self, monitor):
        """1 for a failure, else 2 if a required case was not checked."""
        rows = self.finish()
        if self.failed():
            return 1
        optional = () if monitor else CAPTURE_CASES
        return 2 if any(c["verdict"] == "skip" and c["id"] not in optional for c in rows) else 0

    def write(self, session):
        """results.json first, which needs nothing from the session, then the
        session's records and report.md. Returns the cases that the session
        refused to record."""
        # Again: a secret can be newer than a case that holds it.
        rows = [{k: v if k in ("id", "verdict") else self.mask(v) for k, v in c.items()} for c in self.finish()]

        def put(name, text):
            fd = os.open(str(session.path / name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(text)

        put("results.json", json.dumps({"task": PHASE, "info": session.info, "cases": rows},
                                       indent=2, sort_keys=True) + "\n")
        session.add_redactions(self.secrets)
        refused = []
        for c in rows:
            try:
                session.record(c["id"], phase=PHASE, title=c["title"], kind="auto", verdict=c["verdict"],
                               observed=("not checked: " if c["verdict"] == "skip" else "") + c["note"],
                               data=dict(c["data"], way=c["way"]) if c["way"] else c["data"])
            except evidence.SessionError:
                refused.append(c["id"])
        put("report.md", report.render(session))
        return refused


def bound(kind, iface):
    """A socket that only ever sends through iface, whatever the routes say."""
    s = socket.socket(socket.AF_INET, kind)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, iface.encode() + b"\0")
    except (OSError, AttributeError) as e:
        s.close()
        raise NotBound("cannot tie a socket to %s: %s" % (iface, e)) from None
    return s


def dial(address, iface, source=None, timeout=10.0):
    s = bound(socket.SOCK_STREAM, iface)
    try:
        s.settimeout(timeout)
        if source:
            s.bind((source, 0))
        s.connect(address)
    except BaseException:
        s.close()
        raise
    return s


class Bench:
    """The run itself. driver is ctfbadge.Pad or Hands, laptop a
    ctflaptop.Laptop, settings the parsed settings.json of the badge."""

    def __init__(self, driver, laptop, results, settings, files, rounds, *, iface, capture=None, eject=None,
                 dial=dial, clock=time.monotonic, sleep=time.sleep):
        self.driver, self.laptop, self.results = driver, laptop, results
        self.s, self.files, self.rounds = settings, files, rounds
        self.iface, self.started = iface, False  # started: the hotspot has come up once
        self.capture, self.eject, self.dial = capture, eject, dial
        self.clock, self.sleep = clock, sleep
        self.way = driver.way
        self.awards = None  # {nick: bits} that the badge has confirmed

    # -- the air -------------------------------------------------------------

    def seen(self):
        return self.laptop.seen(self.s.ssid, self.s.channel)

    def scans(self, count):
        out = []
        for _ in range(count):
            out.append(self.seen())
        return out

    def wait_up(self):
        """True, False, or None if no scan worked."""
        deadline = self.clock() + UP_WAIT_S
        scanned = False
        while self.clock() < deadline:
            seen = self.seen()
            if seen:
                return True
            scanned = scanned or seen is False
            self.sleep(0.5)
        return False if scanned else None

    def watch_gone(self, start, limit):
        samples = []
        while self.clock() < start + limit + 15:
            when = self.clock()
            samples.append((when, self.seen()))
            if [s for _, s in samples[-ctfair.GONE_SCANS:]] == [False] * ctfair.GONE_SCANS:
                break
            self.sleep(0.2)
        return ctfair.judge_gone(samples, start, limit)

    def watch_absent(self, seconds):
        """(verdict, note): the network never shows up in this time."""
        deadline = self.clock() + seconds
        good = 0
        while self.clock() < deadline or good < ctfair.GONE_SCANS:
            s = self.seen()
            if s:
                return "fail", "the network is on the air"
            good += s is False
            if s is None and self.clock() >= deadline:
                return "skip", "the scan failed"
            self.sleep(2)
        return "pass", "not seen in %d scans over %d s" % (good, seconds)

    # -- start, air, join, play ----------------------------------------------

    def start(self):
        self.driver.start()
        return self.wait_up()

    def first_start(self):
        self.driver.restart()
        verdict, note = self.watch_absent(RETURN_WATCH_S)
        self.results.add("start.none-after-reset", verdict, note, way=self.way)
        self.driver.boot()
        verdict, note = self.watch_absent(5)
        self.results.add("start.none-before", verdict, note, way=self.way)
        up = self.start()
        if up is not True:
            self.results.add("start.hotspot", "fail" if up is False else "skip",
                             "the scan does not see the network" if up is False else "the scan failed", way=self.way)
            return False
        self.started = True
        self.results.add("start.hotspot", "pass", "B, A, Start game, UP; the network is on the air", way=self.way)
        return True

    def air(self):
        found = self.laptop.scan(self.s.ssid, self.s.channel)
        if found is None:
            return None
        self.results.extend(ctfair.judge_scan(found, self.s.ssid, self.s.channel), "iw scan")
        ours = ctfair.mine(found, self.s.ssid)
        return ours[0]["bssid"] if ours else None

    def join(self, key):
        """Joins with the right key, then with a wrong one, then with the
        right one again. Returns the laptop's address in the badge's network,
        or None if nothing may be sent."""
        said = self.laptop.join(self.s.ssid, key)
        if said != "ok":
            self.results.add("join.key", "fail", "nmcli could not join: %s" % said)
            self.results.add("join.wrong-key", "skip", "the right key did not get in")
            return None
        self.results.add("join.key", "pass", "nmcli joined with the key of the join screen")
        wrong = "".join(secrets.choice("abcdefgh") for _ in range(12))
        refused = self.laptop.join(self.s.ssid, wrong)
        again = self.laptop.join(self.s.ssid, key)
        if refused == "ok":
            self.results.add("join.wrong-key", "fail", "a wrong key got in")
        elif again != "ok":
            self.results.add("join.wrong-key", "skip", "the right key did not get in again: %s" % again)
        elif refused == "auth":
            self.results.add("join.wrong-key", "pass", "the wrong key failed to authenticate, the right one worked "
                             "before and after")
        else:
            self.results.add("join.wrong-key", "skip", "the wrong key failed for another reason: %s" % refused)
        if again != "ok":
            return None
        lease = self.laptop.connection()
        self.results.extend(ctflaptop.judge_lease(lease))
        if not lease["address"]:
            return None
        why = self.laptop.badge_route_problem(lease["address"])
        if why:
            self.results.add("join.route", "fail", "nothing was sent: %s" % why)
            return None
        self.results.add("join.route", "pass", "the routes send the badge's address to this adapter only")
        self.no_internet(lease["address"])
        return lease["address"]

    def no_internet(self, address):
        dns = self.dns_answers(address)
        self.laptop.route(True)
        try:
            if not self.laptop.route_goes_to_badge():
                return self.results.add("join.no-internet", "skip", "the test route did not take")
            try:
                self.dial(ctflaptop.OUTSIDE, self.iface, address, 5).close()
                way = "connected"
            except ConnectionRefusedError:
                way = "refused by somebody"
            except OSError:
                way = None
        finally:
            self.laptop.route(False, check=False)
        self.results.add("join.no-internet", "fail" if way or dns else "skip" if dns is None else "pass",
                         "with the badge as next hop, an outside address does not answer, and the badge answers no DNS"
                         if dns is not None else "the DNS query could not be sent or its answer not awaited",
                         {"tcp": way or "no answer", "dns_answer": dns})

    def dns_answers(self, address):
        """True, False if nothing came in time, None if it cannot be told."""
        query = b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07example\x03com\x00\x00\x01\x00\x01"
        with bound(socket.SOCK_DGRAM, self.iface) as s:
            try:
                s.bind((address, 0))
                s.settimeout(3)
                s.sendto(query, (ctflaptop.BADGE_IP, 53))
            except OSError:
                return None
            try:
                s.recvfrom(512)
                return True
            except TimeoutError:
                return False
            except OSError:
                return None

    def play(self, address):
        def connect():
            return self.dial((ctfplay.HOST, 80), self.iface, address, 10)

        self.results.extend(ctfplay.files(connect, self.files), "HTTP")
        points = {i: self.s.points(i) for i in ctfplay.ROUNDS}
        game = ctfplay.Game(connect, self.rounds, points, secrets.token_hex(3), self.sleep)
        self.results.secrets += [p.token for p in (game.a, game.b, game.third)]
        rows = game.play()
        self.results.extend(rows, "HTTP, two cookies from one laptop")
        if any(r[0] == "play.scores" and r[1] == "pass" for r in rows):
            # Bit i of a season record is rule i; the three phone rounds lead.
            self.awards = {nick: 7 for nick in game.nicks}
        self.results.extend(ctfplay.refusals(connect, self.clock), "HTTP")

    def session(self):
        """Start, air, join, play and refusals on one hotspot."""
        if not self.first_start():
            return
        bssid = None
        capturing = False
        try:
            if self.capture:
                try:
                    self.laptop.start_capture(self.s.channel, self.capture)
                    capturing = True
                except ctflaptop.LaptopError as e:
                    self.results.add("air.capture", "skip", "no capture: %s" % e)
            bssid = self.air()
            key = self.driver.key()
            if len(key) < 8:
                self.results.add("join.key", "skip", "could not read the key of the join screen", way=self.way)
                return
            self.results.secrets.append(key)
            address = self.join(key)
            if address:
                self.play(address)
        finally:
            self.laptop.leave()
            self.laptop.stop_capture()
            self.judge_capture(capturing, bssid)

    def judge_capture(self, capturing, bssid):
        note = "no monitor adapter" if not self.capture else "the capture did not run"
        if capturing and bssid:
            try:
                with open(self.capture, "rb") as f:
                    self.results.extend(ctfair.judge_capture(ctfair.parse_pcap(f.read()), bssid, self.s.channel),
                                        "monitor adapter")
                return
            except (OSError, ValueError) as e:
                note = "no usable capture: %s" % e
        for case in ("air.beacon-rate", "air.capture"):
            if case not in self.results.cases:
                self.results.add(case, "skip", note)

    # -- every end -------------------------------------------------------------

    def scores(self):
        self.driver.fresh()
        return ctfbadge.tagged(self.driver.link.run(ctfbadge.SCORES % self.s.season), "SCORES")

    def ensure_up(self, running):
        if running and self.seen():
            return True
        self.driver.boot()
        up = self.start()
        self.started = self.started or up is True
        return up

    def not_up(self, case, up):
        """A hotspot that came up before and does not now is a failure."""
        if up is None:
            self.results.add(case, "skip", "the scan failed", way=self.way)
        else:
            self.results.add(case, "fail" if self.started else "skip", "the hotspot did not start", way=self.way)

    def end(self, case, action, running=False, after=None):
        """Runs one end of the access point. action() does it and returns when
        it did, or (when, extra checks)."""
        up = self.ensure_up(running)
        if up is not True:
            self.not_up(case, up)
            return
        control = self.scans(ctfair.GONE_SCANS)
        if control != [True] * ctfair.GONE_SCANS:
            self.results.add(case, "skip", "the scan does not see the network every time", {"seen": control},
                             self.way)
            return
        since = self.driver.link.mark(case)
        try:
            at = action()
        except NotChecked as e:
            self.results.add(case, "skip", str(e), way=self.way)
            # The badge sits at the prompt with the hotspot up, and its guard
            # would restart it in the middle of the next case.
            self.driver.restart()
            return
        verdict, note, data = self.watch_gone(at, LIMITS[case])
        parts = [(verdict, note)]
        if data.get("gone_s", 99) < EARLIEST.get(case, 0):
            parts.append(("fail", "sooner than the %d s before which that timer cannot act" % EARLIEST[case]))
        if after:
            found, more = after(since)
            parts += found
            data.update(more)
        self.driver.restart()
        verdict, note = self.watch_absent(RETURN_WATCH_S)
        parts.append((verdict, "after a restart " + note))
        if self.awards is None:
            parts.append(("skip", "no confirmed scores to look for"))
        else:
            got = self.scores()
            kept = all(got.get(n) == a for n, a in self.awards.items())
            parts.append(("pass" if kept else "fail", "the confirmed scores are there" if kept else
                          "confirmed scores are missing"))
        verdicts = [v for v, _ in parts]
        verdict = "fail" if "fail" in verdicts else "skip" if "skip" in verdicts else "pass"
        self.results.add(case, verdict, "; ".join(n for _, n in parts), data, self.way)

    def home_case(self):
        """HOME and another app leave the hotspot alone."""
        up = self.ensure_up(False)
        if up is not True:
            self.not_up("end.home", up)
            return
        self.driver.home()
        home = self.scans(3)
        other = self.driver.other_app()
        if other is None:
            self.results.add("end.home", "skip", "no other app is installed", {"after_home": home}, self.way)
            return
        self.sleep(5)
        app = self.scans(3)
        data = {"after_home": home, "in_other_app": app, "other_app": other}
        if None in home + app:
            self.results.add("end.home", "skip", "a scan failed", data, self.way)
        else:
            ok = all(home) and all(app)
            self.results.add("end.home", "pass" if ok else "fail",
                             "the hotspot stays" if ok else "the hotspot went away", data, self.way)

    # What is checked after an end, once the scans are done: ([(verdict,
    # note), ...], data).

    def after_stop(self, since):
        said = self.driver.ended() or {}
        ok = all(said.get(k) is True for k in ("sessions", "listeners", "radio"))
        return [("pass" if ok else "fail", "Controls reports all ended" if ok else
                 "Controls could not verify the stop")], {}

    def after_sleep(self, since):
        self.driver.wake()
        verdict, note = self.watch_absent(RETURN_WATCH_S)
        return [(verdict, "after the wake " + note)], {}

    def after_reset(self, since):
        self.driver.wait_boot(since)
        return [], {}

    def after_guard(self, since):
        """The guard of the radio: it must have restarted the badge."""
        if not self.driver.restarted(since):
            return [("fail", "the badge did not restart")], {"restarted": False}
        self.driver.wait_boot(since)
        try:
            self.driver.link.expect(ctfbadge.COVER_LINE, 15, since)
            seen = True
        except repl.ReplTimeout:
            seen = False  # the line can be lost with the reboot
        return [("pass", "the badge restarted and says that the guard cut the power" if seen else
                 "the badge restarted; its console line was not seen")], {"restarted": True, "console_line": seen}

    def cause_fault(self):
        """A hard fault from the console. The guard is armed for 20 s after
        the Ctrl-C, so the fault has to come at once."""
        began = self.clock()
        self.driver.interrupt()
        if not self.seen():
            raise NotChecked("the network was not seen after the Ctrl-C")
        if self.clock() - began > 8:
            raise NotChecked("the console took too long: the fault could not be told from the 20 s timer")
        mark = self.driver.link.mark("fault")
        at = self.clock()
        self.driver.fault()
        while self.clock() < at + 0.7:
            answer = self.driver.prompt_back(mark)
            if answer is not None:
                raise NotChecked("the console line did not fault: %s" % answer)
            self.sleep(0.1)
        return at

    def after_disk(self, since):
        # The badge keeps its serial port in disk mode. booted() counts a port
        # that goes away after the mark, so it must be there before it.
        if not self.driver.link.wait_connected(30):
            raise ctfbadge.BadgeError("no serial port in USB disk mode")
        since = self.driver.link.mark("eject")
        self.eject()
        self.driver.booted(since)
        return [], {}

    def ends(self):
        d = self.driver
        for case, run in (
                ("end.stop", lambda: self.end("end.stop", d.stop, running=True, after=self.after_stop)),
                ("end.home", self.home_case),
                ("end.processes", lambda: self.end("end.processes", d.processes_stop, running=True)),
                ("end.sleep", lambda: self.end("end.sleep", d.sleep, after=self.after_sleep)),
                ("end.soft-reset", lambda: self.end("end.soft-reset", d.soft_reset)),
                ("end.reset", lambda: self.end("end.reset", d.reset, after=self.after_reset)),
                ("end.stall", lambda: self.end("end.stall", d.stall, after=self.after_guard)),
                ("end.fault", lambda: self.end("end.fault", self.cause_fault, after=self.after_guard)),
                # Last: after disk mode, a soft reset or Sleep can restart the badge.
                ("end.disk", lambda: self.end("end.disk", d.disk, after=self.after_disk))):
            try:
                run()
            except BADGE_ERRORS as e:
                # One end that goes wrong does not hide the others.
                self.results.add(case, "fail", "broke off: %s: %s" % (type(e).__name__, e), way=self.way)


# -- the command line -----------------------------------------------------


def in_git(path):
    """The backup holds the badge's Wi-Fi secrets and the results name the
    laptop's runs: neither belongs into a repository."""
    path = Path(path).resolve()
    return any((p / ".git").exists() for p in (path, *path.parents))


def private_dir():
    value = os.environ.get("BENCH")
    if not value:
        raise Refused("set BENCH to the private bench directory (mode 700)")
    path = Path(value)
    if not path.is_dir() or path.stat().st_mode & 0o077:
        raise Refused("BENCH %s must be a directory of mode 700" % path)
    if in_git(path):
        raise Refused("BENCH %s is inside a Git repository" % path)
    return path


def port_of(serial):
    pattern = devices.serial_glob(serial)
    found = glob.glob(pattern)
    if len(found) != 1:
        raise Refused("%d serial ports for the badge %s: connect exactly this one" % (len(found), serial))
    return pattern


def git_commit():
    p = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(HERE), capture_output=True, text=True)
    return p.stdout.strip() or "unknown"


def identity(driver, expect):
    driver.fresh()
    version, machine = ctfbadge.tagged(driver.link.run(ctfbadge.IDENTITY), "ID")
    # The whole name, with or without its release date: zenibaos-ctf-20261223.1 is
    # zenibaos-ctf, zenibaos-ctf-badge is not.
    if not re.search(re.escape(expect) + r"(?:-\d{8}\.\d+)?(?![\w-])", version):
        raise Refused("the badge runs %r, expected %r: flash the image first" % (version, expect))
    return version, machine


def check_badge(driver, bench, serial):
    """Verifies the backup and reads settings and pages from it, which the
    check has just shown to be the badge's own files."""
    listing = ctfbadge.parse_listing(driver.link.run(ctfbadge.LISTING, timeout=300))
    folder = ctfbadge.latest_backup(bench, serial)
    why = ctfbadge.verify_backup(folder, serial, listing)
    if why:
        raise Refused("%s. Make one first: ctfbench.py backup --serial %s --go" % (why, serial))
    return folder, len(listing)


def read_package(folder):
    sys.path.insert(0, str(HERE.parent.parent / "apps" / "ctf"))
    import rounds
    import settings as schema

    package = Path(folder) / "public" / "apps" / "ctf"
    try:
        raw = (package / "settings.json").read_bytes()
        files = {route: (package / "www" / name).read_bytes() for route, name in ctfplay.FILES.items()}
    except OSError as e:
        raise Refused("the badge has no %s: install the CTF package with its page" % Path(e.filename).name)
    s, bad = schema.parse(raw)
    if bad:
        raise Refused("settings.json is not valid: %s %s" % bad)
    missing = [i for i in ctfplay.ROUNDS if not s.points(i)]
    if s.mode != "hotspot" or s.maxPlayers != 2 or missing:
        raise Refused("settings.json must have mode hotspot, maxPlayers 2 and the rounds lease, cache and route "
                      "(change it in Controls, then run backup again)")
    check_season(folder, s.season)
    return s, files, rounds


def check_season(folder, season):
    """The run adds players and points, so it only takes a season of its own
    that has none. The tool never writes or removes a season file."""
    if not season.startswith("bench-"):
        raise Refused("the season is %r. The run adds players and points, so settings.json must name a season "
                      "that begins with bench- (docs/ctf-bench.md), then run backup again" % season)
    if (Path(folder) / "private" / "zeniba" / "ctf" / ("s-%s.json" % season)).exists():
        raise Refused("the season %s already has scores. Take the next one (docs/ctf-bench.md) and run backup "
                      "again" % season)


def lost_text(info, iface):
    if not info["connected"]:
        return "%s carries no connection now." % iface
    text = "%s leaves its connection '%s' for the whole run." % (iface, info["connection"])
    if info["main"]:
        text += " It is the laptop's way to the internet"
        text += ": the laptop is offline until the run ends." if not info["other_default"] else \
            ", " + ", ".join(info["other_default"]) + " stays."
    return text


def eject_disk(serial):
    vol = devices.wait_for(lambda: devices.find_volume(devices.lsblk(), serial=serial), 30)
    if vol is None:
        raise ctfbadge.BadgeError("the public volume did not appear over USB")
    devices.unmount(vol["path"])
    devices.eject(vol["path"])


def interrupted(signum, frame):
    raise KeyboardInterrupt


def cmd_backup(args, out=print):
    bench = private_dir()
    pattern = port_of(args.serial)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = bench / ("ctf-backup-%s-%s" % (args.serial, stamp))
    if not args.go:
        out("Would stop the shell over the console, copy every file of both volumes to %s and restart the badge. "
            "Nothing is written to the badge. Add --go." % folder)
        return 0
    link = ctfbadge.Link(pattern)
    driver = ctfbadge.Console(link)
    try:
        version, _ = identity(driver, args.expect_version)
        files = ctfbadge.backup(lambda code: link.run(code, timeout=300), str(folder), args.serial, version)
        for name, (count, size) in ctfbadge.volume_totals(str(folder), files).items():
            out("%s volume: %d files, %d bytes, copied and read back" % (name, count, size))
        out("Backup: %s" % folder)
        return 0
    finally:
        try:
            driver.restart()
        finally:
            link.close()


def plan(args, out):
    out("Dry run. Nothing is touched without --go.")
    for tool in ("nmcli", "ip", "iw", "udisksctl", "sudo") + (("tcpdump",) if args.monitor else ()):
        if not shutil.which(tool):
            out("Missing tool: %s (run inside nix develop .#bench)" % tool)
    try:
        out(lost_text(ctflaptop.Laptop(args.iface, args.monitor).inspect(), args.iface))
    except ctflaptop.LaptopError as e:
        out("Laptop: %s" % e)
    out("The buttons: %s." % ("a person presses them" if args.hands else "driven from the laptop"))
    out("The season in settings.json must begin with bench- and have no scores. It gets two players with their "
        "points. Nothing else is written.")
    out("Cases:")
    for case, title in CASES:
        out("  %-24s %s" % (case, title))
    return 0


def cmd_run(args, out=print):
    if not args.go:
        return plan(args, out)
    bench = private_dir()
    session_path = os.environ.get("HWBENCH_SESSION")
    if not session_path or (os.path.exists(session_path) and os.listdir(session_path)):
        raise Refused("set HWBENCH_SESSION to a new or empty directory for the results")
    if in_git(session_path):
        raise Refused("HWBENCH_SESSION %s is inside a Git repository" % session_path)
    state = bench / "ctf-network.json"
    if state.exists():
        raise Refused("an earlier run did not restore the network: ctfbench.py restore")
    pattern = port_of(args.serial)
    laptop = ctflaptop.Laptop(args.iface, args.monitor, state)
    info = laptop.inspect()
    out(lost_text(info, args.iface))
    if subprocess.run(["sudo", "-v"]).returncode != 0:  # asks for the password here, not in the middle
        raise Refused("sudo is needed for iw, ip and tcpdump")
    try:
        bound(socket.SOCK_STREAM, args.iface).close()
    except NotBound as e:
        raise Refused(str(e))
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupted)

    link = ctfbadge.Link(pattern)
    if args.hands:
        import getpass

        driver = ctfbadge.Hands(link, ask_secret=getpass.getpass, out=out)
    else:
        driver = ctfbadge.Pad(link)
    results = Results(out)
    results.secrets.append(args.serial)  # the port and the backup folder have it in their names
    if len(info["connection"]) >= 4:
        results.names.append(info["connection"])  # often the name of a home network
    touched = session = False
    try:
        version, machine = identity(driver, args.expect_version)
        results.add("prepare.badge", "pass", "the port of the given serial number, %s" % version)
        folder, count = check_badge(driver, bench, args.serial)
        results.add("prepare.backup", "pass", "every file on the badge has a verified copy", {"files": count})
        settings, files, rounds = read_package(folder)
        results.add("prepare.settings", "pass", "hotspot, two players, three rounds", {"channel": settings.channel})

        images = {}
        if args.image:
            images["ctf"] = {"sha256": devices.sha256_file(args.image)}  # as told: the badge cannot say it
        session = evidence.Session.create(session_path, info={
            "plan": "docs/ctf-bench.md", "repo_commit": git_commit(), "images": images,
            "board": {"version": version, "machine": machine}, "way": driver.way})

        touched = True
        laptop.prepare()
        results.add("prepare.laptop", "pass", "recorded", {"main_connection_on_adapter": info["main"]})
        capture = str(bench / "ctf-air.pcap") if args.monitor else None
        run = Bench(driver, laptop, results, settings, files, rounds, capture=capture,
                    eject=lambda: eject_disk(args.serial), iface=args.iface)
        try:
            run.session()
            run.ends()
        finally:
            if capture and not args.keep_capture and os.path.exists(capture):
                os.unlink(capture)  # it holds hardware addresses
    except Refused:
        raise
    except KeyboardInterrupt:
        results.add("run", "fail", "interrupted")
    except Exception as e:  # noqa: BLE001 - whatever broke, the network comes back
        results.add("run", "fail", results.mask("broke off: %s: %s" % (type(e).__name__, e)))
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)  # nothing stops the restore
        try:
            if touched:
                restore(laptop, results)
        finally:
            try:
                driver.restart()  # back to its own main.py, with no access point
                results.add("restore.badge", "pass", "restarted into its own start")
            except Exception as e:  # noqa: BLE001
                results.add("restore.badge", "fail", "not restarted (%s). Press RESET, and switch it off if in "
                            "doubt." % e)
            link.close()
            signal.signal(signal.SIGINT, signal.default_int_handler)
    code = results.exit_code(args.monitor)
    if session:
        refused = results.write(session)
        out("Results: %s/results.json and report.md" % session.path)
        if refused:
            out("Only in results.json: %s" % ", ".join(refused))
    if code == 2:
        out("Not every required case was checked.")
    return code


def restore(laptop, results):
    try:
        failed = laptop.restore()
    except Exception as e:  # noqa: BLE001
        failed = [str(e)]
    if failed:
        results.add("restore.laptop", "fail", "not restored: %s. Run ctfbench.py restore." % ", ".join(failed))
    else:
        results.add("restore.laptop", "pass", "the adapter is as it was")


def cmd_restore(args, out=print):
    bench = private_dir()
    capture = bench / "ctf-air.pcap"
    if capture.exists():  # a killed run left it: hardware addresses of everyone nearby
        capture.unlink()
        out("Deleted the capture %s." % capture)
    state = bench / "ctf-network.json"
    if not state.exists():
        out("Nothing to restore.")
        return 0
    with open(state) as f:
        saved = json.load(f)
    if subprocess.run(["sudo", "-v"]).returncode != 0:
        raise Refused("sudo is needed")
    failed = ctflaptop.Laptop(saved["iface"], saved["monitor"], state).restore()
    out("Not restored: %s" % ", ".join(failed) if failed else "Restored.")
    return 1 if failed else 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ctfbench", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("backup", cmd_backup), ("run", cmd_run), ("restore", cmd_restore)):
        p = sub.add_parser(name)
        p.set_defaults(fn=fn)
        if name == "restore":
            continue
        p.add_argument("--serial", required=True, help="the badge's USB serial number")
        p.add_argument("--expect-version", default=VERSION_TAG,
                       help="the image name in os.uname().version (default %(default)s)")
        p.add_argument("--go", action="store_true", help="do it; without this it is a dry run")
        if name == "run":
            p.add_argument("--iface", required=True, help="the laptop's Wi-Fi interface that joins and scans")
            p.add_argument("--monitor", help="a second Wi-Fi adapter with monitor mode, for a capture")
            p.add_argument("--keep-capture", action="store_true", help="keep $BENCH/ctf-air.pcap")
            p.add_argument("--hands", action="store_true", help="a person presses the buttons")
            p.add_argument("--image", help="the UF2 that was flashed, to record its digest")
    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except (Refused, ctflaptop.LaptopError, evidence.SessionError, ValueError) + BADGE_ERRORS as e:
        print("ctfbench: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
