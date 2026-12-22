#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The access point in a CTF image (CTF12): what the linked image can do.

  lock     Whether this image can start an access point. The normal image
           tufty2350-ctf cannot: neither the driver's setup of one nor the hook
           before it goes on the air is linked, and no command that names a network
           is in it. The bench image can, and its board name says so. An image that
           is half of each fails, and so does one that is not what --expect says.
  port 67  One function starts the DHCP server, the radio runtime's, and no other
           code binds a socket to a port that it knows to be 67. The callers of
           udp_bind() are listed by name, so a new one fails.
  lwIP     The pools, the heap and the limits of ctf/znet_ctf_lwip.h are those of the
           image, and it reassembles no fragments.
  stack    ctf/stack.py: core 0's stack.

usage: ap.py --image <directory> --name <base name> --expect locked|unlocked
             --audit <audit.py> --lwip-options <znet_ctf_lwip.h>
"""
import argparse
import importlib.util
import pathlib
import re
import sys

UNLOCKED_BOARD = b"Pimoroni Tufty 2350 (ZenibaOS CTF BENCH access point)"
REFUSAL = b"this image cannot start an access point"
# Only code that starts an access point has these.
START_SYMBOLS = ("cyw43_ll_wifi_ap_init", "zeniba_ap_before_up")
START_COMMANDS = (b"bsscfg:ssid", b"bsscfg:maxassoc")
# How it goes down, and its DHCP server: in both images, so the same code is tested.
COMMON_SYMBOLS = ("znrc_start", "znrc_step", "znrc_stop", "znr_bind", "zrb_radio_off",
                  "cyw43_ll_wifi_ap_set_up", "dhcp_server_init", "dhcp_server_deinit")
DHCP_START = {"zrb_dhcp_start"}
UDP_BIND = {
    "dhcp_server_init": "the access point's DHCP server, port 67",
    "dhcp_inc_pcb_refcount": "the station's DHCP client, port 68",
    "dns_gethostbyname_addrtype": "a query of lwIP's resolver, a random port",
    "mdns_resp_init": "the mDNS responder, port 5353",
    "udp_connect": "a socket without a port, any free one",
    "udp_sendto_if_src": "a socket without a port, any free one",
    "zn_udp_open": "the network service, any free one",
    "lwip_socket_bind": "MicroPython's socket.bind()",
}
POOLS = {"MEMP_NUM_TCP_PCB": "TCP_PCB", "MEMP_NUM_TCP_SEG": "TCP_SEG", "PBUF_POOL_SIZE": "PBUF_POOL"}
NO_REASSEMBLY = ("ip4_reass", "ip6_reass", "ip_reass_tmr", "ip6_reass_tmr")


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def lock_state(symbols, blob):
    """"locked", "unlocked", or "mixed" with what does not fit."""
    signs = {s: s in symbols for s in START_SYMBOLS}
    signs.update({c.decode(): c + b"\0" in blob for c in START_COMMANDS})
    signs["the bench board name"] = UNLOCKED_BOARD in blob
    signs["no refusal text"] = REFUSAL not in blob
    if not any(signs.values()):
        return "locked", ""
    if all(signs.values()):
        return "unlocked", ""
    return "mixed", ", ".join("%s: %s" % (s, "yes" if v else "no") for s, v in signs.items())


def lock_checks(symbols, blob, expect):
    state, detail = lock_state(symbols, blob)
    out = [(state != "mixed", "the image either can start an access point or has none of its code", detail),
           (state == expect, "the image is %s" % expect, "it is %s" % state)]
    missing = [s for s in COMMON_SYMBOLS if s not in symbols]
    out.append((not missing, "the radio runtime and the way down are linked", "missing %s" % missing))
    return out


def callers(stack, functions, starts, name):
    """The functions that call name directly, and those that keep its address."""
    call, keep = set(), set()
    at = functions[name].start | 1 if name in functions else None
    for f in functions.values():
        for _, _, op, ops in f.code:
            m = stack.TARGET.search(ops) if op.split(".")[0] in ("bl", "b", "blx") else None
            if m and int(m.group(1), 16) in starts and starts[int(m.group(1), 16)] in (name, "__%s_veneer" % name):
                call.add(f.name)
        if at in f.words.values() and f.name != "__%s_veneer" % name:
            keep.add(f.name)
    return call - {name}, keep


def bound_ports(stack, f, starts):
    """The third argument of each call of udp_bind() in f, where it is a constant."""
    ports, r2 = set(), None
    for _, _, op, ops in f.code:
        m = stack.TARGET.search(ops)
        if op == "bl" and m and starts.get(int(m.group(1), 16)) in ("udp_bind", "__udp_bind_veneer"):
            ports.add(r2)
        if re.match(r"r2, #\d+$", ops) and op.startswith("mov"):
            r2 = int(ops.split("#")[1])
        elif ops.startswith("r2,") or op == "bl":
            r2 = None
    return ports


def port_checks(stack, lines, elf):
    sources, _ = stack.symbols(elf) if elf else ({}, {})
    functions, starts = stack.parse(lines, sources)
    init, init_kept = callers(stack, functions, starts, "dhcp_server_init")
    bind, bind_kept = callers(stack, functions, starts, "udp_bind")
    bind = {stack.plain(b) for b in bind}
    to_67 = sorted(stack.plain(f.name) for f in functions.values()
                   if stack.plain(f.name) in bind and 67 in bound_ports(stack, f, starts))
    return [
        ({stack.plain(i) for i in init} == DHCP_START and not init_kept,
         "only the radio runtime starts a DHCP server", "%s, kept by %s" % (sorted(init), sorted(init_kept))),
        (bind == set(UDP_BIND) and not bind_kept, "every function that binds a UDP port is known",
         "new %s, gone %s, kept by %s" % (sorted(bind - set(UDP_BIND)), sorted(set(UDP_BIND) - bind), sorted(bind_kept))),
        (to_67 == ["dhcp_server_init"], "only the DHCP server binds port 67", str(to_67)),
    ]


def lwip_checks(audit, elf, options):
    lwip = audit.preprocess(options.parent, (options.name,), {})
    facts = audit.elf_facts(elf)
    want = {d: audit._eval(lwip.get(d, "none"), lwip) for d in list(POOLS) + ["MEM_SIZE"]}
    out = []
    for define, pool in POOLS.items():
        got = facts["pools"].get(pool, {}).get("num")
        out.append((want[define] is not None and got == want[define],
                    "%s is the size of the image's pool" % define, "%s, the image has %s" % (want[define], got)))
    heap = -(-(want["MEM_SIZE"] or 0) // 4) * 4 + 2 * audit.SIZEOF_STRUCT_MEM + 3
    out.append((facts["ram_heap"]["bytes"] == heap, "MEM_SIZE is the size of the image's heap",
                "%s, the image has %d" % (heap, facts["ram_heap"]["bytes"])))
    present = [s for s in NO_REASSEMBLY if s in elf.symbols]
    out.append((not present, "no fragments are reassembled", str(present)))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--image", type=pathlib.Path, required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--expect", choices=("locked", "unlocked"), required=True)
    p.add_argument("--audit", type=pathlib.Path, required=True)
    p.add_argument("--lwip-options", type=pathlib.Path, required=True)
    args = p.parse_args()
    audit = load(args.audit, "netnative_audit")
    stack = load(pathlib.Path(__file__).with_name("stack.py"), "ctf_stack")
    blob = (args.image / (args.name + ".elf")).read_bytes()
    lines = (args.image / (args.name + ".dis")).read_text().splitlines()
    elf = audit.Elf(blob)
    checks = (lock_checks(elf.symbols, blob, args.expect) + port_checks(stack, lines, blob)
              + lwip_checks(audit, elf, args.lwip_options))
    report, problems = stack.check(lines, blob)
    checks.append((not problems, "core 0's stack is within its limits", "; ".join(problems)))
    for ok, label, detail in checks:
        print("%s  %s: %s%s" % ("ok  " if ok else "FAIL", args.name, label, "" if ok else "  " + detail))
    print("\n".join(report))
    print("%s: this image %s start an access point"
          % (args.name, "CAN" if lock_state(elf.symbols, blob)[0] != "locked" else "cannot"))
    return 0 if all(ok for ok, _, _ in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
