#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Runs the native networking host fixtures and the N01 and N02 replays.

  run.py --upy <micropython> --netcfg-upy <micropython>
         --netconfig-log <wifi_network.log> [--python <python3>]
         [--repo DIR] [--only NAME ...] [--jobs N]

--upy is the `netnative` port of experiment/unix-ports.nix. Each native
fixture gets its own directory with only harness.py and its fixture, and an
environment without the port's default module directories. A native
fixture passes if it exits with status 0 and its last line is "<name>: ok".

The replays are the V1 traces of N01 (test/legacy) and N02 (test/system).
Each runs in its own copy of the repository subset under --repo (default:
this checkout), with an environment that holds only PATH, TMPDIR, HOME and
PYTHONDONTWRITEBYTECODE. A replay has one of three kinds:

  python  CPython in isolated mode (-I) runs the script.
  log     the same, given a copy of the S06 wifi_network.log that the
          netconfig-tests check keeps (--netconfig-log).
  fat     the pinned `netcfg` unix port (--netcfg-upy) runs the script,
          staged on the S06 FAT harness by system/fat_fixture.py.

A replay passes if it exits with status 0 and its last line matches its
row in REPLAYS.

Each mutant edits a copy of one file and must fail with the exit status
and an output line its table row names. A native mutant edits its fixture
or plants a defect into the C fake. A replay mutant edits a V1 source or
the S06 log the replay checks. A mutant that passes, or fails in another
way, fails the suite. Exit status 0 only if everything passes.

Only the options the selected runs use are required. --jobs runs that many
fixtures, replays and mutants at once; the results are printed in the order
of the tables.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
TIMEOUT_S = 60
REPLAY_TIMEOUT_S = 600

FIXTURES = ("smoke", "fake")

START = "nf.reset()  # start\n"


def plant(defect):
    """Plants defect `defect` of netfake.h in the fake right after the reset."""
    return [(START, START + "nf.defect(%d)\n" % defect)]


# label, fixture, [(old, new), ...], exit status, text a line of the output
# must contain
MUTANTS = (
    ("broken assertion", "smoke",
     [('== "zeniba-netnative"', '== "another-port"')],
     1, "FAIL runs on the netnative port"),
    ("missing module", "smoke",
     [('importable("struct")', 'importable("zeniba_absent")')],
     1, "FAIL built-in modules import"),
    # Exits with status 0, so only the missing last line gives it away.
    ("fixture stops early", "smoke",
     [('finish("smoke")\n', "")],
     0, "ok   no V1 module zeniba_wifi"),
    # A fake that misbehaves must be caught: each row plants one defect of
    # netfake.h into the C fake itself.
    ("fake clock saturates", "fake", plant(1), 1, "FAIL advance wraps at 2^32"),
    ("fake read loses a byte", "fake", plant(2), 1, "FAIL device reads in order"),
    ("fake write overcounts", "fake", plant(3), 1, "FAIL write into a full ring is partial"),
    # The sanitizers stop these two before the fixture can look.
    ("fake ring overrun", "fake", plant(4), 1, "ERROR: AddressSanitizer: global-buffer-overflow"),
    ("fake undefined shift", "fake", plant(5), 1, "runtime error: shift exponent 32"),
)

LEGACY = "experiment/netnative/test/legacy/"
SYSTEM = "experiment/netnative/test/system/"
SERVICE = "experiment/network-service/zeniba_net.py"
NETAPI = "experiment/refapps/zeniba_netapi.py"
SHELL = "experiment/launcher/zeniba_shell.py"
WIFI = "experiment/netconfig/zeniba_wifi.py"
VOLUMES = "experiment/volumes/zeniba_volumes.py"
LOG = "wifi_network.log"


def trace_of(case):
    """The last line of an N02 replay: its JSON trace, on the fat kind
    after "TRACE "."""
    return r'(TRACE )?\{.*"case": "%s".*\}' % case


# name, kind, script, regular expression the last line must match
REPLAYS = (
    ("legacy", "python", LEGACY + "run.py", r"PASS: [1-9]\d* checks, 4 scenarios"),
    ("clock_sync", "python", SYSTEM + "clock_sync.py", trace_of("clock_sync")),
    ("handover_queue", "python", SYSTEM + "handover_queue.py", trace_of("handover_queue")),
    ("owner_stop", "python", SYSTEM + "owner_stop.py", trace_of("owner_stop")),
    ("home", "python", SYSTEM + "home.py", trace_of("home")),
    ("sleep", "python", SYSTEM + "sleep.py", trace_of("sleep")),
    ("reconnect", "log", SYSTEM + "reconnect.py", trace_of("reconnect")),
    ("save_during_download", "log", SYSTEM + "save_during_download.py",
     trace_of("save_during_download")),
    ("trial_failed", "fat", SYSTEM + "trial_failed.py", trace_of("trial_failed")),
    ("usb", "fat", SYSTEM + "usb.py", trace_of("usb_release_remount")),
)
KINDS = {name: kind for name, kind, _, _ in REPLAYS}

# label, replay, [(file, old, new), ...], text a line of the output must
# contain. Every replay mutant must exit with status 1. The file is a
# repository path in the copy, or LOG for the copied S06 log.
REPLAY_MUTANTS = (
    ("facade ring halved", "legacy",
     [(NETAPI, "BUFFER = 1024", "BUFFER = 512")],
     '"check": "facade-ring-1024"'),
    ("time reply rtt lost", "clock_sync",
     [(SERVICE, "q.rtt_ms = port.ticks_diff(q._read, q._sent)", "q.rtt_ms = 0")],
     "'rtt_ms': 0"),
    # Closing the known V1 gap changes the frozen contract too.
    ("hand-over retried", "handover_queue",
     [(NETAPI, '    STATE["gen"], STATE["svc"] = p.gen, sh.svc\n',
       '    if rc == 0:\n        STATE["gen"], STATE["svc"] = p.gen, sh.svc\n')],
     "AssertionError: space opens but the same generation is never retried"),
    ("owner stop cancels", "owner_stop",
     [(SERVICE, "# Ends a running transfer silently, forgets an ended one.\n"
       "                self._finish(t, ERR_STOPPED, 0)",
       "# Ends a running transfer silently, forgets an ended one.\n"
       "                self._finish(t, ERR_CANCELLED, 0)")],
     "AssertionError: the stop ends it with ERR_STOPPED"),
    ("Home does not hold", "home",
     [(SHELL, "            p.held = True\n", "            pass\n")],
     "assert sh.procs[js.FG].held and svc.link == zn.LINK_UP"),
    ("quiesce reports failure", "sleep",
     [(SHELL, "ok = free and empty and self.svc is None", "ok = free and empty and self.svc is not None")],
     "AssertionError: quiesce succeeded"),
    ("log without success", "reconnect",
     [(LOG, "\nwifi_network: ok\n", "\n")],
     "reconnect: fixture success: expected one line, found 0"),
    ("log with a FAIL line", "save_during_download",
     [(LOG, "\nwifi_network: ok\n", "\nFAIL planted\nwifi_network: ok\n")],
     "AssertionError: the log contains a FAIL line"),
    ("failed trial keeps credentials", "trial_failed",
     [(WIFI, "# The service left the radio and will not retry (join(once=True)).\n"
       '        svc.configure(None, _s["ca"])\n',
       "# The service left the radio and will not retry (join(once=True)).\n")],
     "FAIL credentials gone"),
    ("released volume refuses with EIO", "usb",
     [(VOLUMES, "    def _refuse(self, *args):\n        raise OSError(ENODEV)",
       "    def _refuse(self, *args):\n        raise OSError(5)"),
      (VOLUMES, "    if not public_available():\n        raise OSError(ENODEV)",
       "    if not public_available():\n        raise OSError(5)")],
     "FAIL released: save, select and forget are refused with ENODEV"),
)

# The port is built with AddressSanitizer and UndefinedBehaviorSanitizer.
# MicroPython frees nothing at exit, so leak checks stay off. Any report
# ends the run with status 1.
ENV = {
    "MICROPYPATH": "",
    "ASAN_OPTIONS": "detect_leaks=0:exitcode=1",
    "UBSAN_OPTIONS": "halt_on_error=1:print_stacktrace=1",
}

# Runs one script on the S06 FAT harness and prints its output whatever
# its exit status: fat_fixture.run_fixture() raises without it.
FAT_DRIVER = """\
import subprocess, sys
sys.path.insert(0, sys.argv[1])
from fat_fixture import run_fixture
try:
    out = run_fixture(sys.argv[2], sys.argv[3], timeout=%d)
except subprocess.CalledProcessError as e:
    sys.stdout.write(e.stdout + e.stderr)
    sys.exit(1)
sys.stdout.write(out)
""" % REPLAY_TIMEOUT_S


def run(upy, fixture, edits=()):
    """Runs one fixture. Returns whether it passed, its exit status (None
    after a timeout) and its output."""
    work = tempfile.mkdtemp(prefix="netnative-")
    try:
        shutil.copy(os.path.join(HERE, "harness.py"), work)
        with open(os.path.join(HERE, fixture + ".py")) as f:
            text = f.read()
        for old, new in edits:
            if text.count(old) != 1:
                return False, None, "pattern found %d times: %r\n" % (text.count(old), old)
            text = text.replace(old, new)
        path = os.path.join(work, fixture + ".py")
        with open(path, "w") as f:
            f.write(text)
        try:
            p = subprocess.run([upy, path], cwd=work, env=ENV, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired as e:
            return False, None, (e.stdout or b"").decode(errors="replace") + "timeout\n"
        out = p.stdout.decode(errors="replace")
        return p.returncode == 0 and out.splitlines()[-1:] == [fixture + ": ok"], p.returncode, out
    finally:
        shutil.rmtree(work)


def replay(cfg, name, edits=()):
    """Runs one replay in a fresh, writable copy of the repository subset.
    Returns whether it passed, its exit status (None after a timeout or an
    edit that does not apply) and its output."""
    _, kind, script, want = [r for r in REPLAYS if r[0] == name][0]
    work = tempfile.mkdtemp(prefix="netnative-replay-")
    try:
        repo = os.path.join(work, "repo")
        # The store copy is read-only: copy file contents without their
        # modes, then open the directories.
        shutil.copytree(cfg.repo, repo, copy_function=shutil.copyfile,
                        ignore=shutil.ignore_patterns("__pycache__", ".git", "result", "result-*"))
        for root, _, _ in os.walk(repo):
            os.chmod(root, 0o755)
        if kind == "log":
            shutil.copyfile(cfg.netconfig_log, os.path.join(work, LOG))
        for rel, old, new in edits:
            path = os.path.join(work, LOG) if rel == LOG else os.path.join(repo, rel)
            with open(path) as f:
                text = f.read()
            if text.count(old) != 1:
                return False, None, "pattern found %d times in %s: %r\n" % (text.count(old), rel, old)
            with open(path, "w") as f:
                f.write(text.replace(old, new))
        tmp = os.path.join(work, "tmp")
        os.mkdir(tmp)
        env = {"PATH": os.environ.get("PATH", ""), "TMPDIR": tmp, "HOME": work,
               "PYTHONDONTWRITEBYTECODE": "1"}
        path = os.path.join(repo, script)
        if kind == "python":
            argv = [cfg.python, "-I", path]
        elif kind == "log":
            argv = [cfg.python, "-I", path, os.path.join(work, LOG)]
        else:
            argv = [cfg.python, "-I", "-c", FAT_DRIVER, os.path.join(repo, SYSTEM), cfg.netcfg_upy, path]
        try:
            p = subprocess.run(argv, cwd=work, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=REPLAY_TIMEOUT_S)
        except subprocess.TimeoutExpired as e:
            return False, None, (e.stdout or b"").decode(errors="replace") + "timeout\n"
        out = p.stdout.decode(errors="replace")
        last = out.splitlines()[-1:]
        ok = p.returncode == 0 and bool(last) and re.fullmatch(want, last[0]) is not None
        return ok, p.returncode, out
    finally:
        shutil.rmtree(work)


def tail(out, n=40):
    """The last n lines of an output: a replay prints whole traces."""
    return "".join(out.splitlines(True)[-n:])


def fixture_run(upy, name):
    ok, status, out = run(upy, name)
    return ok, "%s%s fixture %s (status %s)" % (out, "ok  " if ok else "FAIL", name, status)


def mutant_run(upy, label, fixture, edits, want_status, want_line):
    passed, status, out = run(upy, fixture, edits)
    if not passed and status == want_status and any(want_line in line for line in out.splitlines()):
        return True, "ok   mutant %s: %s fails (status %s, %r)" % (label, fixture, status, want_line)
    return False, "%sFAIL mutant %s: %s %s (status %s), expected status %s and %r" % (
        out, label, fixture, "passed" if passed else "failed differently", status, want_status, want_line)


def replay_run(cfg, name):
    ok, status, out = replay(cfg, name)
    return ok, "%s%s replay %s (status %s)" % ("" if ok else tail(out), "ok  " if ok else "FAIL", name, status)


def replay_mutant_run(cfg, label, name, edits, want_line):
    passed, status, out = replay(cfg, name, edits)
    if not passed and status == 1 and any(want_line in line for line in out.splitlines()):
        return True, "ok   replay mutant %s: %s fails (status 1, %r)" % (label, name, want_line)
    return False, "%sFAIL replay mutant %s: %s %s (status %s), expected status 1 and %r" % (
        tail(out), label, name, "passed" if passed else "failed differently", status, want_line)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    names = FIXTURES + tuple(KINDS)
    ap.add_argument("--upy", help="the netnative port, for the native fixtures")
    ap.add_argument("--netcfg-upy", help="the netcfg port, for the fat replays")
    ap.add_argument("--netconfig-log", help="wifi_network.log from netconfig-tests, for the log replays")
    ap.add_argument("--python", default=sys.executable, help="CPython for the replays")
    ap.add_argument("--repo", default=os.path.join(HERE, "../../../.."),
                    help="the repository subset the replays copy")
    ap.add_argument("--only", nargs="+", choices=names, default=names)
    ap.add_argument("--jobs", type=int, default=1)
    a = ap.parse_args()
    need = (("upy", any(n in FIXTURES for n in a.only)),
            ("netcfg_upy", any(KINDS.get(n) == "fat" for n in a.only)),
            ("netconfig_log", any(KINDS.get(n) == "log" for n in a.only)))
    missing = ["--" + opt.replace("_", "-") for opt, used in need if used and not getattr(a, opt)]
    if missing:
        ap.error("the selected runs need %s" % ", ".join(missing))
    for opt in ("upy", "netcfg_upy", "netconfig_log", "python", "repo"):
        if getattr(a, opt):
            setattr(a, opt, os.path.abspath(getattr(a, opt)))
    failed = 0
    with ThreadPoolExecutor(max(1, a.jobs)) as pool:
        tasks = [pool.submit(fixture_run, a.upy, name) for name in FIXTURES if name in a.only]
        tasks += [pool.submit(mutant_run, a.upy, *m) for m in MUTANTS if m[1] in a.only]
        tasks += [pool.submit(replay_run, a, name) for name in KINDS if name in a.only]
        tasks += [pool.submit(replay_mutant_run, a, *m) for m in REPLAY_MUTANTS if m[1] in a.only]
        for task in tasks:
            ok, report = task.result()
            print(report, flush=True)
            failed += not ok
    if failed:
        print("netnative host tests: FAILED %d of %d runs" % (failed, len(tasks)))
        return 1
    print("netnative host tests: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
