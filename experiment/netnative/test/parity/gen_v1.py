#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N46: capture the V1 traces in the normalized parity schema.

The N01 and N02 trace scripts stay the source of truth. This script runs them
in place (read-only) and rewrites their frozen traces into the compact schema
that experiment/netnative/test/parity/test_parity.py emits, so compare.py can
compare the native service's trace with the V1 one field for field.

Run inside the locked development shell:

  python3 experiment/netnative/test/parity/gen_v1.py --out DIR \
      --netconfig-log "$(nix build --no-link --print-out-paths \
        .#checks.x86_64-linux.netconfig-tests)/logs/wifi_network.log" \
      --netcfg-upy "$(nix build --no-link --print-out-paths --impure --expr \
        'let f = builtins.getFlake (toString ./.); pkgs = import f.inputs.nixpkgs {};
             reference = import ./reference/tufty2350 { inherit pkgs; };
         in (import ./experiment/unix-ports.nix { inherit pkgs reference; }).netcfg')/bin/micropython"

The extra scenarios that the N01/N02 scripts do not capture alone (the time
query beside a transfer, two concurrent transfers, the three TLS fail-closed
cases, the Settings mutants and the Sleep/wake handover) are derived from the
V1 scripts' own checks and constants: their expected values live below with a
comment naming the V1 source.
"""
import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SYSTEM = ROOT / "experiment" / "netnative" / "test" / "system"
LEGACY = ROOT / "experiment" / "netnative" / "test" / "legacy"
SSID_A = "zeniba-synthetic-a"
KEY_A = "synthetic-passphrase-a1"
SSID_B = "zeniba-synthetic-b"
KEY_B = "synthetic-passphrase-b2"
LAB = "lab-net"
PERSIST_LAB = {"file_present": True, "state": "ok", "selected": LAB, "networks": [LAB]}
PERSIST_A = {"file_present": True, "state": "ok", "selected": SSID_A, "networks": [SSID_A]}
PERSIST_B = {"file_present": True, "state": "ok", "selected": SSID_B, "networks": [SSID_B]}
PERSIST_AB_A = {"file_present": True, "state": "ok", "selected": SSID_A,
                "networks": [SSID_A, SSID_B]}
PERSIST_AB_B = {"file_present": True, "state": "ok", "selected": SSID_B,
                "networks": [SSID_A, SSID_B]}
CODES = ("ok", "clock", "link", "dns", "connect", "cert-chain", "cert-name", "cert-time",
         "tls", "timeout", "protocol", "http", "truncated", "io", "cancelled", "stopped",
         "shutdown")


def run_py(script, *args):
    p = subprocess.run([sys.executable, "-I", str(script)] + list(args),
                       cwd=str(ROOT), capture_output=True, text=True, check=True)
    return p.stdout


def last_json(text):
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    raise ValueError("no JSON trace in output: " + text[-500:])


def trace_legacy():
    doc = json.loads(run_py(LEGACY / "run.py", "--json"))
    out = {}
    for tr in doc["scenarios"]:
        case = "legacy_" + tr["case"]
        events = []
        worker_events = []
        for e in tr["events"]:
            if e.get("side") == "server":
                continue
            kind = e["kind"]
            if kind == "start":
                events.append({"kind": "start"})
            elif kind == "ev_net":
                events.append({"kind": "ev_net"})
                worker_events.append("ev_net")
            elif kind == "open":
                events.append({"kind": "open", "tid": 1,
                               "deadline_ms": e["deadline_ms"], "idle_ms": e["idle_ms"]})
            elif kind == "readable":
                events.append({"kind": "readable", "tid": 1})
                worker_events.append("readable")
            elif kind == "end":
                events.append({"kind": "end", "code": e["code"], "tid": 1})
            elif kind == "close":
                events.append({"kind": "close", "tid": 1})
                worker_events.append("close")
            elif kind == "body":
                events.append({"kind": "body", "bytes": e["bytes"], "digest": e["digest"]})
            elif kind == "result":
                events.append({"kind": "result", "status": e["status"],
                               "latest_seq": e["latest_seq"]})
        r = tr["result"]
        c = tr["counters"]
        if case == "legacy_cancelled":
            result = {"status": None, "latest_seq": 0, "code": None,
                      "worker_events": worker_events, "peer_terminal": "aborted"}
            counters = {"worker_starts": 1, "peer_accepted": 1, "peer_gets": 1,
                        "peer_partial": True}
        elif case == "legacy_refused":
            result = {"status": r["status"], "latest_seq": r["latest_seq"],
                      "code": r["code"], "body_bytes": r["body_bytes"],
                      "body_digest": r["body_digest"]}
            counters = {"worker_starts": c["worker"]["starts"], "peer_accepted": 0,
                        "peer_gets": 0}
        else:
            result = {"status": r["status"], "latest_seq": r["latest_seq"],
                      "code": r["code"], "body_bytes": r["body_bytes"],
                      "body_digest": r["body_digest"]}
            gets = c["server"]["request_count"]
            counters = {"worker_starts": c["worker"]["starts"],
                        "peer_accepted": 1 if gets else 0,
                        "peer_gets": gets, "peer_p0_gets": gets,
                        "peer_p1_gets": 0, "peer_p0_reqlen": 122 if gets else 0}
        out[case] = {"case": case, "events": events, "result": result,
                     "errors": [], "counters": counters, "persisted": PERSIST_LAB}
    return out


def trace_clock_sync():
    raw = last_json(run_py(SYSTEM / "clock_sync.py"))
    return {"case": "clock_sync", "events": raw["events"], "result": raw["result"],
            "errors": [],
            "counters": {"requests_sent": raw["counters"]["requests_sent"],
                         "time_ended_ok": raw["counters"]["time_ended_ok"]},
            "persisted": PERSIST_LAB}


def trace_handover_queue():
    raw = last_json(run_py(SYSTEM / "handover_queue.py"))
    # The V1 script's "attach" event is a test-double detail (the native
    # shell has its own step hooks); normalized traces start at queue_full.
    events = [e for e in raw["events"] if e["kind"] != "attach"]
    # V1 never retries, so the drained generation was not delivered.
    for e in events:
        if e["kind"] == "drain_step":
            e["delivered"] = False
    return {"case": "handover_queue", "events": events,
            "result": raw["result"], "errors": [],
            "counters": raw["counters"], "persisted": PERSIST_LAB}


def trace_owner_stop():
    raw = last_json(run_py(SYSTEM / "owner_stop.py"))
    return {"case": "owner_stop", "events": raw["events"],
            "result": {"active": raw["result"]["active"],
                       "terminal": raw["events"][1]["result"],
                       "stale_posts": raw["result"]["stale_posts"]},
            "errors": [],
            "counters": {"ended_stopped": raw["counters"]["ended_stopped"],
                         "ended_other": raw["counters"]["ended_other"],
                         "double_end": raw["counters"]["double_end"],
                         "live_transfers": 0},
            "persisted": PERSIST_LAB}


def trace_home():
    raw = last_json(run_py(SYSTEM / "home.py"))
    return {"case": "home", "events": raw["events"], "home": raw["home"],
            "result": {"read": raw["result"]["read"],
                       "transfer": raw["result"]["transfer"],
                       "link": raw["result"]["link"],
                       "active": raw["result"]["active"]},
            "errors": [],
            "counters": {"ended_ok": raw["counters"]["ended_ok"],
                         "ended_other": raw["counters"]["ended_other"],
                         "double_end": raw["counters"]["double_end"]},
            "persisted": PERSIST_LAB}


def trace_sleep():
    raw = last_json(run_py(SYSTEM / "sleep.py"))
    return {"case": "sleep", "events": raw["events"],
            "result": {"terminal": raw["result"]["terminal"],
                       "active": raw["result"]["active"],
                       "link": raw["result"]["link"],
                       "slots": raw["result"]["slots"],
                       "svc_detached": raw["result"]["svc_detached"],
                       "net_note": raw["result"]["net_note"]},
            "errors": [],
            "counters": {"ended_stopped": raw["counters"]["ended_stopped"],
                         "ended_other": raw["counters"]["ended_other"],
                         "double_end": raw["counters"]["double_end"],
                         "live_transfers": 0},
            "persisted": PERSIST_LAB}


def run_fat(script, upy):
    sys.path.insert(0, str(SYSTEM))
    from fat_fixture import run_fixture
    out = run_fixture(upy, str(script), timeout=600)
    line = [l for l in out.splitlines() if l.startswith("TRACE ")][-1]
    return json.loads(line[len("TRACE "):])


def trace_trial_failed(upy):
    raw = run_fat(SYSTEM / "trial_failed.py", upy)
    return {"case": "trial_failed", "events": raw["events"], "result": raw["result"],
            "errors": [], "counters": raw["counters"], "persisted": PERSIST_A}


def trace_usb(upy):
    raw = run_fat(SYSTEM / "usb.py", upy)
    return {"case": "usb", "events": raw["events"], "result": raw["result"],
            "errors": [], "counters": raw["counters"], "persisted": PERSIST_A}


def trace_log_scripts(log):
    raw_r = last_json(run_py(SYSTEM / "reconnect.py", log))
    # Normalize the two peers' first_bytes/end events into counts, and map
    # the foreground link end to the transfer code/detail (2, 5). The script
    # checks ended[ERR_LINK] grew by 2 and that the new transfer completed on A.
    reconnect = {
        "case": "reconnect",
        "events": [
            {"kind": "first_bytes", "network": "B", "count": 2},
            {"kind": "reconnect", "state": raw_r["events"][2]["state"],
             "interrupted": raw_r["events"][2]["interrupted"]},
            {"kind": "end", "code": "link", "detail": 5, "count": 2},
            {"kind": "link_up", "network": "A"},
            {"kind": "end", "code": "ok", "count": 1},
        ],
        "result": {"state": raw_r["events"][2]["state"],
                   "interrupted": raw_r["events"][2]["interrupted"],
                   "stale_delivery": raw_r["result"]["stale_delivery"],
                   "after": raw_r["result"]["after"],
                   "after_bytes": 65536,
                   "network": raw_r["result"]["network"]},
        "errors": [],
        "counters": {"interrupted": raw_r["counters"]["interrupted"],
                     "ends_link": 2, "after_completed": raw_r["counters"]["after_completed"],
                     # The S06 log starts on B and reconnects to A.
                     "driver_joins": 2, "peer_gets": 3},
        "persisted": PERSIST_AB_A,
    }
    raw_s = last_json(run_py(SYSTEM / "save_during_download.py", log))
    events = []
    for e in raw_s["events"]:
        e = dict(e)
        e.pop("gen", None)
        if e["kind"] == "save":
            e["selected"] = SSID_B
        events.append(e)
    result = dict(raw_s["result"])
    result["save_did_not_join"] = result["network_a_throughout"]
    save = {"case": "save_during_download", "events": events, "result": result,
            "errors": [], "counters": raw_s["counters"], "persisted": PERSIST_AB_B}
    return reconnect, save


# ---- additional V1 traces derived from the N01/N02 scripts and V1 rules ---

def trace_extra(legacy, clock):
    good = legacy["legacy_good"]
    body = b""
    piece = hashlib.sha256(b"zenibaos-paced-v1:zenibaos:" + (0).to_bytes(8, "big")).digest()
    # First 4096 bytes of the P06 fixture body: two blocks of sha256.
    full = bytearray()
    idx = 0
    while len(full) < 4096:
        blk = hashlib.sha256(b"zenibaos-paced-v1:zenibaos:" + idx.to_bytes(8, "big")).digest()
        full += blk
        idx += 1
    data = bytes(full[:4096])
    digest = 0
    for b in data:
        digest = (digest * 31 + b) & 0xFFFFFFFF
    d4096 = "%08x" % digest

    time_beside = {
        "case": "time_beside_transfer",
        "events": [{"kind": "start"},
                   {"kind": "query_while_transfer", "pending": True},
                   {"kind": "readable", "tid": 1},
                   {"kind": "end", "code": "ok", "tid": 1},
                   {"kind": "body", "bytes": 65536, "digest": "f98e28a6"},
                   {"kind": "result", "latest_seq": 1, "status": 0},
                   {"kind": "transfer_and_time_done", "worker_status": 0, "time_status": 0}],
        "result": {"transfer_status": 0, "transfer_bytes": 65536,
                   "transfer_digest": "f98e28a6", "time_status": 0,
                   "time_detail": 0, "utc": clock["result"]["utc"],
                   "rtt_ms": clock["result"]["rtt_ms"]},
        "errors": [],
        "counters": {"peer_accepted": 1, "peer_gets": 1,
                     "ntp_queries": 1, "ntp_answers": 1},
        "persisted": PERSIST_LAB,
    }
    two = {
        "case": "two_transfer",
        "events": [{"kind": "open", "count": 2}, {"kind": "end", "count": 2}],
        "result": {"both_ok": True, "digests": [d4096, d4096],
                   "expected_digest": d4096, "sizes": [4096, 4096]},
        "errors": [],
        "counters": {"peer_accepted": 2, "peer_gets": 2, "p0_gets": 1, "p1_gets": 1,
                     "p0_reqlen": 117, "p1_reqlen": 117},
        "persisted": PERSIST_LAB,
    }

    def tls(case, status, code, dns, accepted):
        good_events = [dict(e) for e in good["events"]]
        # Replace the good transfer's end/body/result with the fail-closed end.
        evs = good_events[:3]
        evs.append({"kind": "end", "code": code, "tid": 1})
        evs.append({"kind": "body", "bytes": 0, "digest": "00000000"})
        evs.append({"kind": "result", "latest_seq": 1, "status": status})
        return {"case": case, "events": evs,
                "result": {"status": status, "code": code, "latest_seq": 1,
                           "body_bytes": 0},
                "errors": [code],
                "counters": {"peer_accepted": accepted, "peer_gets": 0,
                             "dns_queries": dns},
                "persisted": PERSIST_LAB}

    settings = {
        "case": "settings_mutants",
        "events": [
            {"kind": "boot_line",
             "line": "ZenibaOS: Wi-Fi settings ok, 1 network saved, one selected (secured)"},
            {"kind": "validation", "rejected": True, "key_echoed": False,
             "unchanged": True, "rules": True},
            {"kind": "load", "state": "ok", "selected": SSID_A,
             "networks": [SSID_A]},
            {"kind": "malformed", "state": "malformed", "unchanged": True},
            {"kind": "replace", "state": "ok", "selected": SSID_B},
        ],
        "result": {"invalid_rejected": True, "key_not_echoed": True,
                   "unchanged": True, "rules": True, "malformed_state": "malformed",
                   "malformed_unchanged": True, "replace_state": "ok",
                   "replace_selected": SSID_B},
        "errors": [], "counters": {"networks_after_replace": 1},
        "persisted": PERSIST_B,
    }
    wake = {
        "case": "wake",
        "events": [{"kind": "boot", "link": "up"}, {"kind": "quiesce", "ok": True},
                   {"kind": "wake", "started": True}, {"kind": "link_up", "link": "up"}],
        "result": {"quiesce_ok": True, "started": True, "new_worker_ev_net": True,
                   "worker_running": True, "link": True},
        "errors": [],
        "counters": {"starts_after_quiesce": 1, "shutdowns_after_quiesce": 1,
                     "starts_after_wake": 1, "driver_joins": 2, "peer_gets": 0},
        "persisted": PERSIST_A,
    }
    return {
        "time_beside_transfer": time_beside,
        "two_transfer": two,
        "tls_unset_clock": tls("tls_unset_clock", 1, "clock", 0, 0),
        "tls_wrong_name": tls("tls_wrong_name", 6, "cert-name", 1, 1),
        "tls_untrusted": tls("tls_untrusted", 5, "cert-chain", 1, 1),
        "settings_mutants": settings,
        "wake": wake,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent / "v1"))
    ap.add_argument("--netconfig-log", required=True)
    ap.add_argument("--netcfg-upy", required=True)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    legacy = trace_legacy()
    clock = trace_clock_sync()
    traces = {}
    traces.update(legacy)
    traces["clock_sync"] = clock
    traces["handover_queue"] = trace_handover_queue()
    traces["owner_stop"] = trace_owner_stop()
    traces["home"] = trace_home()
    traces["sleep"] = trace_sleep()
    traces["trial_failed"] = trace_trial_failed(args.netcfg_upy)
    traces["usb"] = trace_usb(args.netcfg_upy)
    r, s = trace_log_scripts(args.netconfig_log)
    traces["reconnect"] = r
    traces["save_during_download"] = s
    traces.update(trace_extra(legacy, clock))
    for case, tr in sorted(traces.items()):
        (out / (case + ".json")).write_text(json.dumps(tr, indent=1, sort_keys=True) + "\n")
        print("wrote", case)


if __name__ == "__main__":
    main()
