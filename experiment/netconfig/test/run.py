#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Runs the S06 host fixtures and their mutants on the pinned unix port.

  run.py --upy <micropython> --control-upy <the same port without the S06
         patch> --src <S06, S03, S02 and P07 modules>
         --fakes <fake rp2.py, zeniba_p08.py, _zeniba_flash.py>
         --fixture <tools/paced-fixture/fixture.py> [--log DIR] [--only NAME ...]
         [--jobs N]

--upy is built with experiment/netconfig/c/vfs-fat-close-invalidates.patch
applied, as the image is. wifi_deferred_close runs on it and, as a control,
on --control-upy, where it must show the late-close hazard the patch removes.

The fixtures and s03_harness.py must sit beside this file; the fixtures run
with this directory as working directory.

wifi_network.py needs two P06 servers for the fixture host on one port: one
on 127.0.0.1 for simulated network A and one on 127.0.0.2 for network B.
This runner starts a pair with throwaway certificates for each run of it,
so no run sees another's requests. It then checks each request the fixture
announced against the server logs: exactly one request on the expected
network's server, none on the other, the expected digest for a completed one
and no repeat anywhere.

Every fixture's output and every server log is scanned for the synthetic
SSIDs and keys. Each mutant removes one safeguard from a copy of the sources
and must make its fixture fail. Exit status 0 only if everything passes.

--jobs runs that many fixtures and mutants at once; the results are printed
in the order of the tables below. The wait for a wifi_network run is the
servers' pacing, so those runs overlap even on one core.
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = ("wifi_storage", "wifi_boot", "wifi_network", "wifi_deferred_close", "wifi_trial")
HOST = "zeniba-fixture.test"
BODY_SHA256 = "ac209b592a5202a8b8c5127367ac3d97113ffea1ec9b60202f27d51e5038862f"
NETWORKS = {"A": "127.0.0.1", "B": "127.0.0.2"}
# The synthetic identities of s06_harness.py. Checked against its source.
SECRETS = ("zeniba-synthetic-a", "synthetic-passphrase-a1", "zeniba-synthetic-b", "synthetic-passphrase-b2",
           "zeniba-synthetic-c", "zeniba-synthetic-d", "ab" * 32, "synthetic-wrong-key-9",
           "zeniba-synthetic-e", "synthetic-passphrase-e5")

# name, fixture that must fail, file, [(old, new), ...]
MUTANTS = (
    ("save returns before the commit", "wifi_storage", "zeniba_wifi.py",
     [("    os.rename(WIFI_TMP, WIFI_FILE)\n    if _read(WIFI_FILE) != data:\n        raise OSError(EIO)\n", "")]),
    ("no wifi.new fallback", "wifi_storage", "zeniba_wifi.py",
     [("        data, err = _read_retry(WIFI_TMP)\n", "")]),
    ("the reader repairs a malformed file", "wifi_storage", "zeniba_wifi.py",
     [("        return None, _summary(MALFORMED, \"%s: %s\" % (source, why), None, source)\n",
       "        _write({\"selected\": None, \"networks\": []}, False)\n"
       "        return None, _summary(MALFORMED, \"%s: %s\" % (source, why), None, source)\n")]),
    ("a save overwrites an unreadable file", "wifi_storage", "zeniba_wifi.py",
     [("        raise OSError(ENODEV)\n    raise OSError(EIO)\n",
       "        raise OSError(ENODEV)\n    return {\"selected\": None, \"networks\": [], \"promote\": False}\n")]),
    ("wifi.new reused without promoting it", "wifi_storage", "zeniba_wifi.py",
     [("    if promote:\n        os.rename(WIFI_TMP, WIFI_FILE)\n", "")]),
    ("validation echoes the key", "wifi_storage", "zeniba_wifi.py",
     [("    if key == \"\":\n        return None  # open network\n",
       "    if key == \"\":\n        return None  # open network\n    if len(key) < KEY_MIN:\n"
       "        return \"key %s is too short\" % key\n")]),
    ("the boot line names the network", "wifi_boot", "zeniba_wifi.py",
     [("            sel = \"one selected (%s)\" % (", "            sel = summ[\"selected\"] + \" selected (%s)\" % (")]),
    ("main.py skips the boot reader", "wifi_boot", "main.py",
     [("    zeniba_wifi.boot_read(print)\n", "")]),
    ("a save rejoins", "wifi_network", "zeniba_wifi.py",
     [("        if select:\n            rec[\"selected\"] = ssid\n        return _commit(rec)\n",
       "        if select:\n            rec[\"selected\"] = ssid\n        if _s[\"svc\"] is not None:\n"
       "            _s[\"svc\"].join()\n        return _commit(rec)\n")]),
    ("reconnect leaves live transfers to the poll", "wifi_network", "zeniba_wifi.py",
     [("        _interrupt(svc, zn, count)\n", "        pass\n")]),
    ("reconnect ends a stopped owner's transfer as link", "wifi_network", "zeniba_wifi.py",
     [("        if svc._owner_alive(t):\n", "        if True:\n")]),
    ("reconnect applies unusable settings", "wifi_network", "zeniba_wifi.py",
     [("    if summ[\"state\"] not in (OK, ABSENT):\n", "    if False:\n")]),
    ("result() reports the latest operation", "wifi_network", "zeniba_wifi.py",
     [("        for op in _s[\"ops\"]:\n            if op[0] <= n <= op[1]:\n                return op[2:]\n",
       "        return _s[\"ops\"][-1][2:]\n")]),
    ("a radio exception escapes the reconnect", "wifi_network", "zeniba_wifi.py",
     [("    except Exception as e:  # noqa: BLE001 - the core 0 loop must go on\n",
       "    except WifiError as e:  # noqa: BLE001 - the core 0 loop must go on\n")]),
    ("a guest's reconnect runs at once", "wifi_network", "zeniba_wifi.py",
     [("        return _request()\n",
       "        n = _request()\n        _s[\"applied\"] = n\n"
       "        _s[\"ops\"].append((n, n) + _run())\n        return n\n")]),
    ("an automatic rejoin ignores leave() (HF11)", "wifi_network", "zeniba_net.py",
     [("            elif self._config is not None and not self._left:\n",
       "            elif self._config is not None:\n")]),
    # SET03
    ("leave keeps the old DHCP address", "wifi_trial", "zeniba_net_device.py",
     [("                w.ipconfig(dhcp4=False)\n", "")]),
    ("a failed trial leaves its credentials in the service", "wifi_trial", "zeniba_wifi.py",
     [("        # The service left the radio and will not retry (join(once=True)).\n"
       "        svc.configure(None, _s[\"ca\"])\n",
       "        # The service left the radio and will not retry (join(once=True)).\n")]),
    ("a Join & save trial saves when the join fails", "wifi_trial", "zeniba_wifi.py",
     [("    if svc.link == zn.LINK_UP:\n        if t[\"mode\"] == SAVED:\n",
       "    if svc.link in (zn.LINK_UP, zn.LINK_FAILED):\n        if t[\"mode\"] == SAVED:\n")]),
    ("forgetting the live network keeps the link", "wifi_trial", "zeniba_wifi.py",
     [("        return True, _go_offline(svc)\n", "        return True, 0\n")]),
    ("cancel_join() leaves the join running", "wifi_trial", "zeniba_wifi.py",
     [("    try:\n        svc.leave()\n    except Exception:  # noqa: BLE001\n        pass\n"
       "    svc.configure(None, _s[\"ca\"])\n    svc._set_link(zn.LINK_OFF)\n",
       "    svc.configure(None, _s[\"ca\"])\n    svc._set_link(zn.LINK_OFF)\n")]),
    ("status reports the saved selection as the live network", "wifi_trial", "zeniba_wifi.py",
     [("        out[\"ssid\"] = net\n", "        out[\"ssid\"] = summ[\"selected\"]\n")]),
    ("a trial keeps its key after it ends", "wifi_trial", "zeniba_wifi.py",
     [("    t[\"key\"] = None  # the unsaved key lives on only in the service's config\n", "")]),
)


class Servers:
    """Two P06 servers on one port, one per simulated network."""

    # One pair starts at a time: the port is free until its servers listen.
    starting = threading.Lock()

    def __init__(self, fixture, state, workdir):
        self.fixture = fixture
        self.work = workdir
        self.state = state
        self.procs = []
        self.logs = {}

    def start(self):
        try:
            with self.starting:
                self._start()
        except BaseException:
            self.stop()
            raise
        return self

    def _start(self):
        for _ in range(20):
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            try:
                with socket.socket() as s:
                    s.bind(("127.0.0.2", port))
            except OSError:
                continue
            break
        self.port = port
        for net, addr in NETWORKS.items():
            log = os.path.join(self.work, "server-%s.jsonl" % net)
            open(log, "w").close()
            self.logs[net] = log
            self.procs.append(subprocess.Popen(
                [sys.executable, self.fixture, "serve", "--state-dir", self.state, "--variant", "good",
                 "--bind", addr, "--port", str(port), "--log", log],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        deadline = time.monotonic() + 20
        for log in self.logs.values():
            while '"listening"' not in open(log).read():
                if time.monotonic() > deadline:
                    raise RuntimeError("P06 server did not start")
                time.sleep(0.05)

    def events(self, net):
        with open(self.logs[net]) as f:
            return [json.loads(line) for line in f if line.strip()]

    def stop(self):
        for p in self.procs:
            p.terminate()
        for p in self.procs:
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()


def server_checks(out, servers):
    """Checks every announced request against the server logs. Returns a
    list of failures and of report lines."""
    fails, lines = [], []
    events = {net: servers.events(net) for net in NETWORKS}
    announced = [l.split()[2:5] for l in out.splitlines() if l.startswith("S06 REQUEST ")]
    if len(announced) < 6:
        fails.append("only %d requests announced" % len(announced))
    for rid, net, expect in announced:
        other = "B" if net == "A" else "A"
        mine = [e for e in events[net] if e.get("request_id") == rid and e["event"] == "request"]
        theirs = [e for e in events[other] if e.get("request_id") == rid and e["event"] == "request"]
        done = [e for e in events[net] if e.get("request_id") == rid and e["event"] == "complete"]
        ok = len(mine) == 1 and not theirs
        if expect == "ok":
            ok = ok and len(done) == 1 and done[0]["sha256"] == BODY_SHA256
        else:
            ok = ok and not done
        lines.append("%s server %s: %s %s requests=%d other=%d complete=%d" % (
            "ok  " if ok else "FAIL", net, rid, expect, len(mine), len(theirs), len(done)))
        if not ok:
            fails.append("server log for " + rid)
    for net in NETWORKS:
        rep = [e for e in events[net] if e["event"] == "repeat_detected"]
        lines.append("%s server %s: %d repeat_detected" % ("ok  " if not rep else "FAIL", net, len(rep)))
        if rep:
            fails.append("repeat on " + net)
    return fails, lines


def leaks(text):
    return [s for s in SECRETS if s in text]


def run_fixture(a, src, name, servers, run_id, control=False):
    upy = a.control_upy if control else a.upy
    cmd = [upy, "-X", "heapsize=96M", os.path.join(HERE, name + ".py"), src, a.fakes]
    if name == "wifi_network":
        cmd += [HOST, str(servers.port), os.path.join(servers.state, "ca.der"), run_id]
    if name == "wifi_deferred_close":
        cmd += ["control" if control else "patched"]
    p = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, timeout=1800)
    out = p.stdout + p.stderr
    ok = p.returncode == 0 and (name + (" control" if control else "") + ": ok") in out.splitlines()
    extra = []
    leaked = leaks(out)
    if leaked:
        ok = False
        extra.append("FAIL output contains synthetic credentials: %d strings" % len(leaked))
    if name == "wifi_network" and p.returncode == 0:
        fails, lines = server_checks(out, servers)
        extra += lines
        ok = ok and not fails
    return ok, out + "".join("\n" + l for l in extra)


def run(a, src, name, run_id, control=False):
    """One run of a fixture. Returns whether it passed, its output and the
    logs of the servers it had, if any."""
    if name != "wifi_network":
        return run_fixture(a, src, name, None, run_id, control) + ({},)
    work = tempfile.mkdtemp(prefix="s06-servers-")
    try:
        servers = Servers(a.fixture, a.state, work).start()
        try:
            ok, out = run_fixture(a, src, name, servers, run_id, control)
        finally:
            servers.stop()
        logs = {}
        for net, log in servers.logs.items():
            with open(log) as f:
                logs[net] = f.read()
        return ok, out, logs
    finally:
        shutil.rmtree(work)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--upy", required=True)
    ap.add_argument("--control-upy", required=True)
    ap.add_argument("--src", required=True)
    ap.add_argument("--fakes", required=True)
    ap.add_argument("--fixture", required=True)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--log")
    ap.add_argument("--jobs", type=int, default=1)
    a = ap.parse_args()
    a.upy, a.control_upy, a.src, a.fakes, a.fixture = (
        os.path.abspath(x) for x in (a.upy, a.control_upy, a.src, a.fakes, a.fixture))
    with open(os.path.join(HERE, "s06_harness.py")) as f:
        harness = f.read()
    missing = [s for s in SECRETS if s not in harness and s not in open(os.path.join(HERE, "wifi_network.py")).read()
               and s != "ab" * 32]
    if missing:
        print("FAIL runner SECRETS out of step with s06_harness.py: %r" % missing)
        sys.exit(1)
    if a.log:
        a.log = os.path.abspath(a.log)
        os.makedirs(a.log, exist_ok=True)
    failed = []

    def save(name, out):
        if a.log:
            safe = "".join(c if c.isalnum() else "_" for c in name)
            with open(os.path.join(a.log, safe + ".log"), "w") as f:
                f.write(out)

    def save_servers(name, logs):
        """Keeps the server logs. Returns a report line and a failure for
        each one that names a synthetic credential."""
        lines, names = [], []
        for net, text in logs.items():
            if leaks(text):
                lines.append("FAIL server log %s of %s contains synthetic credentials" % (net, name))
                names.append("server log %s of %s" % (net, name))
            if a.log:
                safe = "".join(c if c.isalnum() else "_" for c in name)
                with open(os.path.join(a.log, "%s-server-%s.jsonl" % (safe, net)), "w") as f:
                    f.write(text)
        return lines, names

    # Each task returns its report lines and the names of what failed.
    def fixture_run(run_id, name, control):
        ok, out, logs = run(a, a.src, name, run_id, control)
        label = name + (" control" if control else "")
        save(label, out)
        lines, names = save_servers(label, logs)
        what = "control %s on the unpatched port" % name if control else "fixture " + name
        return [out, "%s %s" % ("ok  " if ok else "FAIL", what)] + lines, ([] if ok else [label]) + names

    def mutant_run(run_id, label, fixture, fname, edits):
        name = "mutant " + label
        mwork = tempfile.mkdtemp(prefix="s06-mutant-")
        try:
            msrc = os.path.join(mwork, "src")
            shutil.copytree(a.src, msrc)
            path = os.path.join(msrc, fname)
            with open(path) as f:
                text = f.read()
            for old, new in edits:
                if text.count(old) != 1:
                    return ["FAIL mutant %r: pattern found %d times: %r" % (label, text.count(old), old)], [name]
                text = text.replace(old, new)
            with open(path, "w") as f:
                f.write(text)
            ok, out, logs = run(a, msrc, fixture, run_id)
        finally:
            shutil.rmtree(mwork)
        save(name, out)
        lines, names = save_servers(name, logs)
        fails = [l for l in out.splitlines() if l.startswith("FAIL ")]
        return ["%s mutant %s: %s %s" % ("FAIL" if ok else "ok  ", label, fixture,
                                         "passed" if ok else "fails (%s)" % (
                                             fails[0] if fails else out.strip().splitlines()[-1:]))] + lines, (
            [name] if ok else []) + names

    state = tempfile.mkdtemp(prefix="s06-state-")
    try:
        a.state = os.path.join(state, "state")
        subprocess.run([sys.executable, a.fixture, "certs", "--state-dir", a.state, "--hostname", HOST],
                       check=True, capture_output=True)
        with ThreadPoolExecutor(max(1, a.jobs)) as pool:
            tasks = []

            def submit(fn, *args):
                tasks.append(pool.submit(fn, "s06-%x-%d" % (os.getpid(), len(tasks) + 1), *args))

            for name in FIXTURES:
                if a.only and name not in a.only:
                    continue
                submit(fixture_run, name, False)
                if name == "wifi_deferred_close":
                    submit(fixture_run, name, True)
            for mutant in MUTANTS:
                if a.only and mutant[1] not in a.only:
                    continue
                submit(mutant_run, *mutant)
            for task in tasks:
                lines, names = task.result()
                print("\n".join(lines), flush=True)
                failed += names
    finally:
        shutil.rmtree(state)
    if failed:
        print("FAILED: " + ", ".join(failed))
        sys.exit(1)
    print("s06 host tests: ok")


main()
