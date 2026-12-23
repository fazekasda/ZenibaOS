#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N46: regenerate every V1 parity trace by running V1 in this build.

Runs, read-only against the repository:
  * N01 legacy replay: experiment/netnative/test/legacy/run.py --json
  * N02 system traces: experiment/netnative/test/system/*.py with the real
    V1 modules (CPython for the scripted service/shell traces, the netcfg
    unix port for the S06 FAT fixtures)
  * the S06 wifi_network fixture (experiment/netconfig/test/run.py) on the
    netcfg unix port to produce the log that N02 reconnect.py and
    save_during_download.py read
  * V1 scenarios on the V1 unix ports for cases the N01/N02 scripts do not
    cover: v1_time_two.py (V1 network-service harness), v1_tls_mpy.py (V1
    network service + device port + mbedTLS on netcfg), v1_settings_mpy.py
    (S06 harness on netcfg), v1_wake_mpy.py (V1 shellkit on the shell port)
No trace value is written by hand: each field is copied from the raw V1 run
or computed from what that run observed.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from normalize import normalize_trace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
SYSTEM = ROOT / "experiment" / "netnative" / "test" / "system"
LEGACY = ROOT / "experiment" / "netnative" / "test" / "legacy"


def run(cmd, cwd=None, env=None, timeout=1800):
    p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise SystemExit("V1 command failed (%r):\n%s%s" %
                         (cmd, p.stdout[-3000:], p.stderr[-3000:]))
    return p.stdout


def run_py(script, *args):
    return run([sys.executable, "-I", str(script)] + list(args), cwd=str(ROOT))


def last_json(text):
    for line in reversed(text.splitlines()):
        s = line.strip()
        if s.startswith("{"):
            return json.loads(s)
    raise ValueError("no JSON trace in output: " + text[-1000:])


def trace_line(text):
    for line in reversed(text.splitlines()):
        if line.startswith("TRACE "):
            return json.loads(line[len("TRACE "):])
    raise ValueError("no TRACE line in output: " + text[-1000:])


ERROR_KINDS = ("open_error", "event_error", "pump_timeout", "error")


def scan_aux(raw):
    """Return the observed error and after-close events of a V1 trace.

    N01 and the parity V1 scripts record these explicitly; the N02 scripts
    that do not produce them still return an observed empty list from their
    own event stream rather than writing an error field by hand.
    """
    events = raw.get("events", [])
    errors = list(raw["errors"]) if raw.get("errors") else \
        [e for e in events if e.get("kind") in ERROR_KINDS]
    after_close = list(raw["after_close"]) if "after_close" in raw else \
        [e for e in events if e.get("kind") == "after_close"]
    return errors, after_close


def harness_failures(output):
    return sum(1 for line in output.splitlines() if line.startswith("FAIL "))


# ---- N01 legacy replay -----------------------------------------------------

def trace_legacy():
    doc = json.loads(run_py(LEGACY / "run.py", "--json"))
    out = {}
    for tr in doc["scenarios"]:
        case = "legacy_" + tr["case"]
        events = []
        errors = []
        after_close = []
        for e in tr["events"]:
            if e.get("side") == "server":
                if e.get("kind") in ("error", "tls_error", "failed"):
                    errors.append(dict(e))
                continue
            kind = e["kind"]
            if kind in ("start", "ev_net"):
                events.append({"kind": kind})
            elif kind == "open":
                events.append({"kind": "open", "tid": e["tid"], "deadline_ms": e["deadline_ms"],
                               "idle_ms": e["idle_ms"]})
            elif kind in ("readable", "close"):
                events.append({"kind": kind, "tid": e["tid"]})
            elif kind == "end":
                events.append({"kind": "end", "code": e["code"], "tid": e["tid"]})
            elif kind == "body":
                events.append({"kind": "body", "bytes": e["bytes"], "digest": e["digest"]})
            elif kind == "result":
                events.append({"kind": "result", "status": e["status"],
                               "latest_seq": e["latest_seq"]})
            elif kind in ERROR_KINDS:
                errors.append(dict(e))
            elif kind == "after_close":
                after_close.append(dict(e))
            else:
                raise SystemExit("unmapped N01 event kind: %r" % (kind,))
        counters = {
            "worker_starts": tr["counters"]["worker"]["starts"],
            "peer_gets": tr["counters"]["server"]["request_count"],
        }
        server_term = [e for e in tr["events"] if e.get("side") == "server"
                       and e["kind"] in ("complete", "aborted")]
        if server_term and "partial" in server_term[-1]:
            counters["peer_partial"] = server_term[-1]["partial"]
        svc = tr["counters"]["service"]
        dispatch = tr["counters"]["dispatch"]
        cleanup = {
            "open_handles": svc["opened"] - sum(svc["ended"].values()),
            "open_sockets": svc["sockets_open_final"],
            "active_transfers": svc["active_final"],
            "dns_pending": svc["dns_pending_final"],
            "double_end": svc["double_end"],
            "event_errors": dispatch["event_errors"],
        }
        out[case] = {
            "case": case,
            "events": events,
            "result": dict(tr["result"]),
            "errors": errors,
            "after_close": after_close,
            "cleanup": cleanup,
            "counters": counters,
        }
    return out

# ---- N02 scripted traces ---------------------------------------------------

def observed_script(scenario, script, *args):
    return last_json(run_py(HERE / "v1_observe.py", scenario, script, *args))


def trace_clock_sync():
    raw = observed_script("clock_sync", SYSTEM / "clock_sync.py")
    return {
        "case": "clock_sync",
        "events": raw["events"],
        "result": raw["result"],
        "errors": raw["errors"],
        "after_close": raw["after_close"],
        "cleanup": raw["cleanup"],
        "counters": {
            "requests_sent": raw["counters"]["requests_sent"],
            "time_ended_ok": raw["counters"]["time_ended_ok"],
        },
    }


def trace_handover_queue():
    raw = observed_script("handover_queue", SYSTEM / "handover_queue.py")
    return {
        "case": "handover_queue",
        "events": raw["events"],
        "result": raw["result"],
        "errors": raw["errors"],
        "after_close": raw["after_close"],
        "cleanup": raw["cleanup"],
        "counters": raw["counters"],
    }


def trace_owner_stop():
    raw = observed_script("owner_stop", SYSTEM / "owner_stop.py")
    return {
        "case": "owner_stop",
        "events": raw["events"],
        "result": raw["result"],
        "errors": raw["errors"],
        "after_close": raw["after_close"],
        "cleanup": raw["cleanup"],
        "counters": {k: raw["counters"][k] for k in
                     ("ended_stopped", "ended_other", "double_end")},
    }


def trace_home():
    raw = observed_script("home", SYSTEM / "home.py")
    counters = {k: raw["counters"][k] for k in
                ("ended_ok", "ended_other", "double_end", "link_notes")}
    return {
        "case": "home",
        "events": raw["events"],
        "home": raw["home"],
        "result": raw["result"],
        "errors": raw["errors"],
        "after_close": raw["after_close"],
        "cleanup": raw["cleanup"],
        "counters": counters,
    }


def trace_sleep():
    raw = observed_script("sleep", SYSTEM / "sleep.py")
    return {
        "case": "sleep",
        "events": raw["events"],
        "result": raw["result"],
        "errors": raw["errors"],
        "after_close": raw["after_close"],
        "cleanup": raw["cleanup"],
        "counters": {
            "ended_stopped": raw["counters"]["ended_stopped"],
            "ended_other": raw["counters"]["ended_other"],
            "double_end": raw["counters"]["double_end"],
            "queued_after": raw["counters"]["queued_after"],
            "logs": raw["counters"]["logs"],
        },
    }


def trace_trial_failed(netcfg_up):
    sys.path.insert(0, str(SYSTEM))
    from fat_fixture import run_fixture
    out = run_fixture(netcfg_up, str(SYSTEM / "trial_failed.py"), timeout=600)
    raw = trace_line(out)
    errors, after_close = scan_aux(raw)
    return {
        "case": "trial_failed",
        "events": raw["events"],
        "result": raw["result"],
        "errors": errors,
        "after_close": after_close,
        "cleanup": {
            "active_transfers": raw["counters"]["transfers"],
            "harness_failures": harness_failures(out),
        },
        "counters": raw["counters"],
    }


def trace_usb(netcfg_up):
    sys.path.insert(0, str(SYSTEM))
    from fat_fixture import run_fixture
    out = run_fixture(netcfg_up, str(SYSTEM / "usb.py"), timeout=600)
    raw = trace_line(out)
    errors, after_close = scan_aux(raw)
    return {
        "case": "usb",
        "events": raw["events"],
        "result": raw["result"],
        "errors": errors,
        "after_close": after_close,
        "cleanup": {"harness_failures": harness_failures(out)},
        "counters": raw["counters"],
    }


def trace_log_scripts(log):
    raw_r = observed_script("reconnect", SYSTEM / "reconnect.py", log)
    reconnect = {
        "case": "reconnect",
        "events": raw_r["events"],
        "result": raw_r["result"],
        "errors": raw_r["errors"],
        "after_close": raw_r["after_close"],
        "cleanup": raw_r["cleanup"],
        "counters": raw_r["counters"],
    }
    raw_s = observed_script("save_during_download", SYSTEM / "save_during_download.py", log)
    save = {
        "case": "save_during_download",
        "events": raw_s["events"],
        "result": raw_s["result"],
        "errors": raw_s["errors"],
        "after_close": raw_s["after_close"],
        "cleanup": raw_s["cleanup"],
        "counters": raw_s["counters"],
    }
    return reconnect, save

def stage_netcfg(work):
    src = work / "netcfg-src"
    fakes = work / "netcfg-fakes"
    tests = work / "netcfg-tests"
    for d in (src, fakes, tests):
        d.mkdir(parents=True, exist_ok=True)
    src_files = (
        "experiment/netconfig/main.py",
        "experiment/netconfig/zeniba_wifi.py",
        "experiment/volumes/_boot_fat.py",
        "experiment/volumes/zeniba_volumes.py",
        "experiment/volumes/zeniba_settings.py",
        "experiment/volumes/zeniba_recovery.py",
        "experiment/storage/zeniba_storage.py",
        "experiment/network-service/zeniba_net.py",
        "experiment/network-service/zeniba_net_device.py",
    )
    for rel in src_files:
        shutil.copy(ROOT / rel, src / Path(rel).name)
    run([sys.executable, "-I", str(ROOT / "experiment/storage/test/gen_layout.py"),
         str(ROOT / "firmware/storage/zeniba_layout.h"), str(fakes / "_zeniba_flash.py")])
    for rel in ("experiment/storage/test/fake/rp2.py",
                "experiment/volumes/test/fake/zeniba_p08.py",
                "experiment/volumes/test/fake/shadowlog.py"):
        shutil.copy(ROOT / rel, fakes / Path(rel).name)
    for p in (ROOT / "experiment/netconfig/test").glob("*.py"):
        shutil.copy(p, tests / p.name)
    shutil.copy(ROOT / "experiment/volumes/test/s03_harness.py", tests / "s03_harness.py")
    for name in ("v1_tls_mpy.py", "v1_settings_mpy.py"):
        shutil.copy(HERE / name, tests / name)
    return src, fakes, tests


def trace_time_two(case):
    raw = json.loads(run_py(HERE / "v1_time_two.py", case))
    return raw


def trace_tls(case, netcfg_up, work, src, fakes, tests):
    sys.path.insert(0, str(ROOT / "experiment" / "network-service" / "test"))
    from host_rig import Fixture
    fx = Fixture().start()
    try:
        variant = {"tls_unset_clock": "good", "tls_wrong_name": "wrong-host",
                   "tls_untrusted": "untrusted"}[case]
        ca = str(fx.state / "ca.der")
        cmd = [str(netcfg_up), "-X", "heapsize=96M", "v1_tls_mpy.py", str(src), str(fakes),
               case, str(fx.ports["good"]), str(fx.ports["wrong-host"]),
               str(fx.ports["untrusted"]), ca]
        out = run(cmd, cwd=str(tests), timeout=300)
        raw = trace_line(out)
        reqs = sum(1 for e in fx.events(variant) if e.get("event") == "request")
        raw["counters"]["peer_gets"] = reqs
        return raw
    finally:
        fx.stop()


def trace_settings(netcfg_up, src, fakes, tests):
    out = run([str(netcfg_up), "-X", "heapsize=96M", "v1_settings_mpy.py", str(src), str(fakes)],
              cwd=str(tests), timeout=300)
    return trace_line(out)


def stage_shell(work):
    src = work / "shell-src"
    fakes = work / "shell-fakes"
    src.mkdir(parents=True, exist_ok=True)
    fakes.mkdir(parents=True, exist_ok=True)
    src_files = (
        "experiment/volumes/_boot_fat.py",
        "experiment/volumes/zeniba_volumes.py",
        "experiment/volumes/zeniba_settings.py",
        "experiment/volumes/zeniba_recovery.py",
        "experiment/storage/zeniba_storage.py",
        "experiment/usbdisk/zeniba_disk.py",
        "experiment/packages/zeniba_packages.py",
        "experiment/netconfig/zeniba_wifi.py",
        "experiment/network-service/zeniba_net.py",
        "experiment/launcher/zeniba_shell.py",
        "experiment/launcher/zeniba_ui.py",
        "experiment/launcher/zeniba_icons.py",
        "experiment/launcher/main.py",
        "experiment/refapps/zeniba_netapi.py",
    )
    for rel in src_files:
        shutil.copy(ROOT / rel, src / Path(rel).name)
    run([sys.executable, "-I", str(ROOT / "experiment/storage/test/gen_layout.py"),
         str(ROOT / "firmware/storage/zeniba_layout.h"), str(fakes / "_zeniba_flash.py")])
    shutil.copy(ROOT / "experiment/usbdisk/test/fake/rp2.py", fakes / "rp2.py")
    shutil.copy(ROOT / "experiment/storage/test/fake/rp2.py", fakes / "rp2_s02.py")
    shutil.copy(ROOT / "experiment/volumes/test/fake/zeniba_p08.py", fakes / "zeniba_p08.py")
    shutil.copy(ROOT / "experiment/volumes/test/fake/shadowlog.py", fakes / "shadowlog.py")
    for p in (ROOT / "experiment/launcher/test/fake").glob("*.py"):
        shutil.copy(p, fakes / p.name)
    return src, fakes


def trace_wake(shell_up, work, src, fakes):
    env = dict(os.environ)
    env["MICROPYPATH"] = str(ROOT / "experiment/launcher/test")
    cmd = [str(shell_up), "-X", "heapsize=96M", str(HERE / "v1_wake_mpy.py"),
           str(src), str(fakes), str(ROOT / "experiment/volumes/test")]
    out = run(cmd, cwd=str(work), env=env, timeout=300)
    return trace_line(out)


def run_netconfig_fixture(netcfg_up, work, src, fakes, tests):
    logdir = work / "netcfg-logs"
    logdir.mkdir(parents=True, exist_ok=True)
    out = run([sys.executable, "-I", str(tests / "run.py"),
               "--upy", str(netcfg_up), "--control-upy", str(netcfg_up),
               "--src", str(src), "--fakes", str(fakes),
               "--fixture", str(ROOT / "tools" / "paced-fixture" / "fixture.py"),
               "--only", "wifi_network", "--log", str(logdir)], cwd=str(tests), timeout=600)
    if "ok   fixture wifi_network" not in out:
        raise SystemExit("wifi_network fixture did not pass:\n" + out[-3000:])
    return logdir / "wifi_network.log"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--netcfg-upy", required=True)
    ap.add_argument("--shell-upy", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    work = Path(args.work)
    out = Path(args.out)
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    src, fakes, tests = stage_netcfg(work)
    logs = run_netconfig_fixture(Path(args.netcfg_upy), work, src, fakes, tests)
    traces = {}
    traces.update(trace_legacy())
    traces["clock_sync"] = trace_clock_sync()
    traces["handover_queue"] = trace_handover_queue()
    traces["owner_stop"] = trace_owner_stop()
    traces["home"] = trace_home()
    traces["sleep"] = trace_sleep()
    traces["trial_failed"] = trace_trial_failed(Path(args.netcfg_upy))
    traces["usb"] = trace_usb(Path(args.netcfg_upy))
    r, s = trace_log_scripts(logs)
    traces["reconnect"] = r
    traces["save_during_download"] = s
    for case in ("time_beside_transfer", "two_transfer"):
        traces[case] = trace_time_two(case)
    for case in ("tls_unset_clock", "tls_wrong_name", "tls_untrusted"):
        traces[case] = trace_tls(case, Path(args.netcfg_upy), work, src, fakes, tests)
    traces["settings_mutants"] = trace_settings(Path(args.netcfg_upy), src, fakes, tests)
    ssrc, sfakes = stage_shell(work)
    traces["wake"] = trace_wake(Path(args.shell_upy), work, ssrc, sfakes)
    for case, tr in sorted(traces.items()):
        if tr.get("case") != case:
            raise SystemExit("trace case mismatch: %r != %r" % (tr.get("case"), case))
        normalize_trace(tr)
        (out / (case + ".json")).write_text(json.dumps(tr, indent=1, sort_keys=True) + "\n")
        print("wrote", case)


if __name__ == "__main__":
    main()
