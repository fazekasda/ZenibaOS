# SPDX-License-Identifier: Apache-2.0
# V1 Settings-mutant observable trace on the V1 netcfg unix port using the
# S06 FAT harness and the real V1 zeniba_wifi Settings module.
#
#   micropython v1_settings_mpy.py <src> <fakes>
import sys

SRC, FAKES = sys.argv[1:3]
sys.path.insert(0, FAKES)
sys.path.insert(0, SRC)

from s06_harness import (NET_A, NET_B, boot, capture, case, down, host_read, host_write, no_secret,
                         platform_note, ssids)
import s03_harness as h

CASE = "settings_mutants"
platform_note()
case("settings_mutants")
b = boot()
b.wf.save(*NET_A)
file_a = host_read("wifi.json")
down()
b = boot()
log = capture()
summ = b.wf.boot_read(log)
boot_line = log.lines[0] if log.lines else None

file_before = host_read("wifi.json")
key_echoed = False
rejected = False
try:
    b.wf.save(NET_B[0], "short")
except ValueError as e:
    rejected = True
    key_echoed = "short" in str(e)
unchanged = host_read("wifi.json") == file_before
rules = bool(b.wf.valid_ssid("\u00e9" * 16) and not b.wf.valid_ssid("\u00e9" * 17)
             and b.wf.valid_key(NET_B[1]) and b.wf.valid_key(""))
loaded = b.wf.load()
selected = loaded["selected"]
nets = ssids(loaded)

bad = b'{"v": 1, "selected": "x", "networks": ['
b.zv.release_public()
host_write("wifi.json", bad)
down()
b = boot()
try:
    ms = b.wf.load()
    mal_state = ms["state"]
except Exception:
    mal_state = "error"
mal_unchanged = host_read("wifi.json") == bad
rep = b.wf.save(*NET_B)
rep_selected = rep["selected"]
final = b.wf.load()
persisted = {
    "file_present": host_read("wifi.json") is not None,
    "state": final["state"],
    "selected": final["selected"],
    "networks": ssids(final),
}
events = [
    {"kind": "boot_line", "line": boot_line},
    {"kind": "validation", "rejected": rejected, "key_echoed": key_echoed,
     "unchanged": unchanged, "rules": rules},
    {"kind": "load", "state": loaded["state"], "selected": selected, "networks": nets},
    {"kind": "malformed", "state": mal_state, "unchanged": mal_unchanged},
    {"kind": "replace", "state": rep["state"], "selected": rep_selected},
]
tr = {
    "case": CASE,
    "events": events,
    "result": {
        "invalid_rejected": rejected,
        "key_not_echoed": not key_echoed,
        "unchanged": unchanged,
        "rules": rules,
        "malformed_state": mal_state,
        "malformed_unchanged": mal_unchanged,
        "replace_state": rep["state"],
        "replace_selected": rep_selected,
    },
    "errors": list(h.failures),
    "after_close": [e for e in events if e.get("kind") == "after_close"],
    "cleanup": {"harness_failures": len(h.failures)},
    "counters": {"networks_after_replace": len(rep["networks"])},
    "persisted": persisted,
}


def dump(o):
    if o is None:
        return "null"
    if o is True:
        return "true"
    if o is False:
        return "false"
    if isinstance(o, int):
        return str(o)
    if isinstance(o, str):
        out = ['"']
        for ch in o:
            c = ord(ch)
            if ch == '"':
                out.append('\\"')
            elif ch == "\\":
                out.append("\\\\")
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            elif c < 32:
                out.append("\\u%04x" % c)
            else:
                out.append(ch)
        out.append('"')
        return "".join(out)
    if isinstance(o, (list, tuple)):
        return "[" + ", ".join(dump(v) for v in o) + "]"
    if isinstance(o, dict):
        return "{" + ", ".join(dump(k) + ": " + dump(o[k]) for k in sorted(o)) + "}"
    return dump(str(o))


line = "TRACE " + dump(tr)
if h.failures:
    sys.exit(1)
print(line)
