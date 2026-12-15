#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N02i: the save-during-download case of the real S06 network fixture.

experiment/netconfig/test/wifi_network.py joins synthetic network A, starts
a paced download and a guest saves network B inside its first-bytes
callback; the transfer ends ok on A and the P06 server log shows the
request completed on A alone. This extracts that case from a log the
netconfig-tests check keeps, prints sorted JSON and nothing else:

    out=$(nix build --no-link --print-out-paths .#checks.x86_64-linux.netconfig-tests)
    nix develop -c python3 experiment/netnative/test/system/save_during_download.py \
        "$out/logs/wifi_network.log"

No timings, run request IDs, first-chunk lengths or flash counts (boolean
only); no raw log on failure; no SSID or key appears in such a log."""
import json
import sys

CASE = "save_during_download"
BODY = 65536


def trace(text):
    lines = text.splitlines()
    assert "wifi_network: ok" in lines, "the fixture did not finish ok"
    assert not any(l.startswith("FAIL") for l in lines), "the log contains a FAIL line"
    tl = [(i, l.split(" ", 3)[3]) for i, l in enumerate(lines) if l.startswith("S06 TL ")]
    old = [(i, l.split()[2:5]) for i, l in enumerate(lines)
           if l.startswith("S06 REQUEST ") and l.split()[2].endswith("-old")]
    assert len(old) == 1, "expected exactly one -old request"
    i_req, (rid, net, expect) = old[0]
    assert (net, expect) == ("A", "ok"), "the -old request runs on network A"

    def after(prefix, idx):
        hits = [x for x in tl if x[0] > idx and x[1].startswith(prefix)]
        assert len(hits) == 1, "expected one %r line after %d" % (prefix, idx)
        return hits[0]

    i_link, link = next(x for x in tl if x[1].startswith("link up "))
    assert link.split()[2] == "network=A" and i_link < i_req, "network A is up before the request"
    i_first, first = after("first-bytes %s " % rid, i_req)
    i_save, save = after("save from guest ", i_first)
    i_end, end = after("end %s " % rid, i_save)
    assert not any(i_link < i < i_end and event.startswith("link up ") for i, event in tl), \
        "unexpected association during the transfer"
    assert any(line.startswith("ok   the association stayed on A throughout: no join, no loss")
               for line in lines[i_end + 1:]), "missing S06 association check"

    def val(t, key):
        v = t.split(key + "=")[1].split()[0]
        return int(v) if v.isdigit() else v

    gens = {val(first, "gen"), val(save, "gen"), val(end, "gen")}
    assert len(gens) == 1, "one worker generation across first bytes, save and end"
    assert 0 < val(first, "bytes") < BODY, "the save follows a partial response"
    flash = val(save, "flash_ops")
    assert flash > 0 and save.split("selected-on-flash=")[1] == "B", "the save reached flash and selected B"
    assert val(end, "code") == "ok" and val(end, "detail") == val(end, "bytes") == BODY, \
        "the transfer completes after all 65536 bytes"
    srv = [l.split() for l in lines if l.startswith("ok   server ") and l.split()[3] == rid]
    assert len(srv) == 1 and srv[0][2:5] == ["A:", rid, "ok"], "one successful server record on A"
    count = {k: int(v) for k, v in (w.split("=", 1) for w in srv[0][5:])}
    assert (count["requests"], count["other"], count["complete"]) == (1, 0, 1), \
        "server A completed the request once, none on the other network"
    return {
        "case": CASE,
        "events": [
            {"kind": "link_up", "network": "A"},
            {"kind": "request", "network": net, "expect": expect},
            {"kind": "first_bytes", "gen": val(first, "gen")},
            {"kind": "save", "gen": val(save, "gen"), "network": "B", "flash_ops": flash > 0},
            {"kind": "end", "gen": val(end, "gen"), "code": "ok", "detail": BODY},
            {"kind": "server", "network": "A", **count},
        ],
        "result": {
            "fixture_ok": True, "link_before_request": True, "save_between_first_and_end": True,
            "generations_match": True, "network_a_throughout": True, "save_selected_b": True,
            "transfer_ok": True, "server_a_single_complete": True},
        "counters": {"flash_ops": flash > 0, **count},
    }


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: save_during_download.py <wifi_network.log>")
    with open(sys.argv[1]) as f:
        print(json.dumps(trace(f.read()), sort_keys=True))


if __name__ == "__main__":
    main()
