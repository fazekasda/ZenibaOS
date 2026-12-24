#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The access point in a CTF image (CTF12): what the linked image can do.

  code     The hook that sets and checks the radio before the air, the radio runtime
           and the way down are linked. In each --without image none of them is.
  guard    The interrupt that ends an access point nobody looks after runs from SRAM,
           calls nothing and branches to nothing outside of itself.
  fault    Vector 3, the hard fault of both cores, leads to the stack guard's handler
           in SRAM. What is no stack overflow goes on into zsg_other_fault(), here a
           handler that, with the guard armed, sets a stack of its own and goes on
           into that interrupt. A stack overflow ends the access point from
           zsg_before_reset(). Nothing sets the vector again.
  port 67  One function starts the DHCP server, the radio runtime's, and no other
           code binds a socket to a port that it knows to be 67. The callers of
           udp_bind() are listed by name, so a new one fails.
  lwIP     The pools, the heap and the limits of ctf/znet_ctf_lwip.h are those of the
           image, and it reassembles no fragments.
  stack    ctf/stack.py: core 0's stack, its guard and the frame limit.

usage: ap.py --image <directory> --name <base name> --audit <audit.py>
             --lwip-options <znet_ctf_lwip.h> [--without <ELF of another image>]...
"""
import argparse
import importlib.util
import pathlib
import re
import sys

# The game's access point: how it starts and how it goes down.
SYMBOLS = ("zeniba_ap_before_up", "znrc_start", "znrc_step", "znrc_stop", "znrc_guard_arm", "guard_expired",
           "znr_bind", "zrb_radio_off", "zrb_dhcp_start",
           # CTF16: UDP exists only on the game's access point.
           "znu_step", "znu_bind_pcb")
# The driver's part. Images with the stock network.WLAN have it too.
DRIVER = ("cyw43_ll_wifi_ap_init", "cyw43_ll_wifi_ap_set_up", "dhcp_server_init", "dhcp_server_deinit")
SRAM = range(0x20000000, 0x20082000)
# The handler of ctf/znet_ctf_guard.c, instruction by instruction: the flag, today's
# bkpt, the stack limit, a stack of its own, and on into the interrupt's code.
FAULT = (("ldr", "r0, [pc"), ("ldrb", "r0, [r0"), ("cbnz", "r0, "), ("bkpt", "0x0000"), ("movs", "r0, #0"),
         ("msr", "MSPLIM, r0"), ("ldr", "r0, [pc"), ("msr", "MSP, r0"), ("b.w", ""))
FAULT_STACK = 128  # bytes, znrc_fault_stack
DHCP_START = {"zrb_dhcp_start"}
UDP_BIND = {
    "dhcp_server_init": "the access point's DHCP server, port 67",
    "dhcp_inc_pcb_refcount": "the station's DHCP client, port 68",
    "dns_gethostbyname_addrtype": "a query of lwIP's resolver, a random port",
    "mdns_resp_init": "the mDNS responder, port 5353",
    "udp_connect": "a socket without a port, any free one",
    "udp_sendto_if_src": "a socket without a port, any free one",
    "zn_udp_open": "the network service, any free one",
    "znu_bind_pcb": "znet.udp_listen() on the access point, 1024 and up (CTF16)",
    "lwip_socket_bind": "MicroPython's socket.bind()",
}
POOLS = {"MEMP_NUM_TCP_PCB": "TCP_PCB", "MEMP_NUM_TCP_SEG": "TCP_SEG", "PBUF_POOL_SIZE": "PBUF_POOL",
         "MEMP_NUM_UDP_PCB": "UDP_PCB"}
NO_REASSEMBLY = ("ip4_reass", "ip6_reass", "ip_reass_tmr", "ip6_reass_tmr")


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def code_checks(symbols):
    missing = [s for s in SYMBOLS + DRIVER if s not in symbols]
    return [(not missing, "the access point, its hook, its guard and its way down are linked", "missing %s" % missing)]


def without_checks(name, symbols):
    present = [s for s in SYMBOLS if s in symbols]
    return [(not present, "%s has none of the game's access point" % name, "it has %s" % present)]


def guard_checks(stack, lines):
    """guard_expired() may not need the flash or the other core."""
    functions, _ = stack.parse(lines, {})
    label = "the guard's interrupt is in SRAM and calls nothing"
    f = functions.get("guard_expired")
    if f is None or not f.code:
        return [(False, label, "no guard_expired")]
    inside = {at for at, _, _, _ in f.code}
    wrong = [] if inside <= set(SRAM) else ["it is at %x" % f.start]
    for at, _, op, ops in f.code:
        m = stack.TARGET.search(ops)
        if op.split(".")[0] in ("bl", "blx", "bx") or (op.startswith(("b", "cb")) and m and int(m.group(1), 16) not in inside):
            wrong.append("%x: %s %s" % (at, op, ops))
    return [(not wrong, label, "; ".join(wrong))]


def fault_checks(stack, lines, elf):
    label = "a hard fault ends the access point, from SRAM"
    functions, _ = stack.parse(lines, {})
    want = ["__vectors", "znrc_guard_armed", "znrc_fault_stack", "runtime_init_install_ram_vector_table"]
    missing = [s for s in want if s not in elf.symbols]
    if missing:
        return [(False, label, "missing %s" % missing)]
    vector = int.from_bytes(elf.read(elf.symbols["__vectors"][0] + 12, 4), "little")
    entry = next((f for f in functions.values() if f.start == vector & ~1), None)
    if entry is None or entry.start not in SRAM:
        return [(False, label, "vector 3 is %x" % vector)]
    f = functions.get("zsg_other_fault")
    if f is None or f.start not in SRAM:
        return [(False, label, "no zsg_other_fault in SRAM")]
    wrong = []
    if not any(f.start == int(m.group(1), 16) for m in (stack.TARGET.search(ops) for _, _, _, ops in entry.code) if m):
        wrong.append("the handler of vector 3 does not go on into zsg_other_fault")
    end = functions.get("zsg_before_reset")
    expired = functions.get("guard_expired")
    if end is None or end.start not in SRAM or expired is None:
        wrong.append("no zsg_before_reset in SRAM")
    elif not any(op.startswith("b") and stack.TARGET.search(ops)
                 and int(stack.TARGET.search(ops).group(1), 16) == expired.start for _, _, op, ops in end.code):
        wrong.append("zsg_before_reset does not end the access point")
    code = [(op, ops) for _, _, op, ops in f.code]
    if len(code) != len(FAULT) or any(op != o or not ops.startswith(p) for (op, ops), (o, p) in zip(code, FAULT)):
        wrong.append("it is %s" % "; ".join("%s %s" % c for c in code))
    else:
        m = stack.TARGET.search(code[-1][1])
        if expired is None or not m or int(m.group(1), 16) != expired.start:
            wrong.append("it does not go on into guard_expired")
        words = [elf.symbols["znrc_guard_armed"][0], elf.symbols["znrc_fault_stack"][0] + FAULT_STACK]
        if [w for _, w in sorted(f.words.items())] != words or not set(words) <= set(SRAM):
            wrong.append("its flag or its stack is another: %s" % ["%x" % w for w in f.words.values()])
    if "exception_set_exclusive_handler" in elf.symbols:
        wrong.append("something can set the vector again")
    return [(not wrong, label, "; ".join(wrong))]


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
    lwip = audit.preprocess(options.parent, (options.name, "znet_pools.h"), {})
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
    p.add_argument("--audit", type=pathlib.Path, required=True)
    p.add_argument("--lwip-options", type=pathlib.Path, required=True)
    p.add_argument("--without", type=pathlib.Path, action="append", default=[])
    args = p.parse_args()
    audit = load(args.audit, "netnative_audit")
    stack = load(pathlib.Path(__file__).with_name("stack.py"), "ctf_stack")
    blob = (args.image / (args.name + ".elf")).read_bytes()
    lines = (args.image / (args.name + ".dis")).read_text().splitlines()
    elf = audit.Elf(blob)
    checks = (code_checks(elf.symbols) + guard_checks(stack, lines) + fault_checks(stack, lines, elf)
              + port_checks(stack, lines, blob) + lwip_checks(audit, elf, args.lwip_options))
    for other in args.without:
        checks += without_checks("%s/%s" % (other.parent.name[33:], other.name), audit.Elf(other.read_bytes()).symbols)
    linkmap = (args.image / (args.name + ".elf.map")).read_text()
    report, problems = stack.check(lines, blob, linkmap)
    checks.append((not problems, "core 0's stack is within its limits", "; ".join(problems)))
    for ok, label, detail in checks:
        print("%s  %s: %s%s" % ("ok  " if ok else "FAIL", args.name, label, "" if ok else "  " + detail))
    print("\n".join(report))
    return 0 if all(ok for ok, _, _ in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
