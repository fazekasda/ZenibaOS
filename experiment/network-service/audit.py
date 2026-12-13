#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact checks for the ZenibaOS P07 experiment image.

Inspects the built ELF, UF2, link map and disassembly without running them,
compares them with the P04 experiment image they extend, and writes a report
to --out. Any failed expectation exits non-zero. docs/network-service.md
explains each check.
"""

import argparse
import os
import re
import subprocess
import sys

ROMFS_START = 0x10200000
SOFT_FLOAT_FLAGS = 0x5000200

# Functions of the P04 adapter, plus main(), whose instructions must not
# change: P07 adds a module and frozen Python, nothing else.
P04_FUNCTION = re.compile(
    r"^(main|zeniba_\w+|__wrap_\w+|zs_\w+|zr_\w+|park_\w+|release_peer|retire_\w+|core1_\w+|"
    r"finalise_\w+|guest_call|dispatch\w*|heap_walk|mp_thread_gc_others|gc_collect_root)$"
)
P07_SYMBOLS = (
    "zn_dns_start",
    "zn_dns_poll",
    "zn_dns_cancel",
    "zn_dns_reset",
    "zn_scan_start",
    "zn_scan_poll",
    "zn_scan_get",
    "zn_scan_cancel",
    "zn_scan_reset",
    "zeniba_net_user_cmodule",
)
P04_SYMBOLS = (
    "__wrap_gc_collect",
    "__wrap_gc_free",
    "__wrap_gc_realloc",
    "__wrap_mp_thread_create",
    "__wrap_mp_thread_deinit",
    "zeniba_soft_reset_begin",
    "zeniba_vm_ready",
)
FROZEN = (
    "zeniba_net.py",
    "zeniba_net_device.py",
    "zeniba_net_cases.py",
    "zeniba_net_experiment.py",
    "zeniba_wifiscan.py",
    "zeniba_experiment.py",
)

failures = []
report = []


def run(*cmd):
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def expect(cond, msg):
    line = ("ok   " if cond else "FAIL ") + msg
    print(line)
    report.append(line)
    if not cond:
        failures.append(msg)


def symbols(elf):
    table = {}
    for line in run("arm-none-eabi-nm", elf).splitlines():
        parts = line.split()
        if len(parts) == 3:
            table[parts[2]] = (int(parts[0], 16), parts[1])
    return table


def elf_flags(path):
    m = re.search(r"Flags:\s+(0x[0-9a-f]+)", run("arm-none-eabi-readelf", "-h", path))
    return int(m.group(1), 16) if m else None


def section_sizes(elf):
    sizes = {}
    for line in run("arm-none-eabi-readelf", "-SW", elf).splitlines():
        m = re.match(r"\s*\[\s*\d+\]\s+(\S+)\s+\S+\s+([0-9a-f]+)\s+[0-9a-f]+\s+([0-9a-f]+)", line)
        if m:
            sizes[m.group(1)] = (int(m.group(2), 16), int(m.group(3), 16))
    return sizes


def sections(elf):
    """(address, file offset, size) of every section that occupies the file."""
    out = []
    for line in run("arm-none-eabi-readelf", "-SW", elf).splitlines():
        m = re.match(r"\s*\[\s*\d+\]\s+(\S+)\s+(\S+)\s+([0-9a-f]+)\s+([0-9a-f]+)\s+([0-9a-f]+)", line)
        if m and m.group(2) == "PROGBITS":
            out.append((int(m.group(3), 16), int(m.group(4), 16), int(m.group(5), 16)))
    return out


def qstr_numbers(elf, wanted):
    """Numbers of the `wanted` qstrs, read from the image's qstr pools.

    Walks mp_qstr_const_pool and its prev chain as py/qstr.h lays them out:
    prev, total_prev_len (31 bits) with is_sorted, alloc, len, the hashes
    pointer if qstrs carry hashes, the lengths pointer and the string
    pointers. The layout is the one under which every length entry matches
    its NUL-terminated string. A qstr's number is total_prev_len plus its
    index. Returns {name: number} for the names found exactly once.
    """
    with open(elf, "rb") as f:
        blob = f.read()
    secs = sections(elf)

    def at(addr, n):
        for base, off, size in secs:
            if base <= addr and addr + n <= base + size:
                return blob[off + addr - base : off + addr - base + n]
        return None

    def u32(addr):
        b = at(addr, 4)
        return None if b is None else int.from_bytes(b, "little")

    def cstr(addr):
        for base, off, size in secs:
            if base <= addr < base + size:
                end = blob.find(b"\0", off + addr - base, off + size)
                return None if end < 0 else blob[off + addr - base : end]
        return None

    def strings(pool, has_hash, len_bytes):
        count = u32(pool + 12)
        lengths = u32(pool + (20 if has_hash else 16))
        first = pool + (24 if has_hash else 20)
        if count is None or lengths is None or count > 100000:
            return None
        out = []
        for i in range(count):
            ptr = u32(first + 4 * i)
            raw = at(lengths + len_bytes * i, len_bytes)
            text = None if ptr is None else cstr(ptr)
            if raw is None or text is None or int.from_bytes(raw, "little") != len(text):
                return None
            out.append(text)
        return out

    found = {}
    pool = symbols(elf).get("mp_qstr_const_pool", (None,))[0]
    while pool:
        layouts = [strings(pool, h, n) for h in (True, False) for n in (1, 2)]
        layouts = [x for x in layouts if x is not None]
        if len(layouts) != 1:
            return {}
        first = u32(pool + 4) & 0x7FFFFFFF
        for i, text in enumerate(layouts[0]):
            name = text.decode("latin-1")
            if name in wanted:
                found.setdefault(name, []).append(first + i)
        pool = u32(pool)
    return {k: v[0] for k, v in found.items() if len(v) == 1}


def xrefs(map_path):
    """Cross reference table: symbol -> [defining file, referencing files...]."""
    table = {}
    current = None
    with open(map_path) as f:
        for line in f:
            if line.startswith("Cross Reference Table"):
                break
        for line in f:
            line = line.rstrip("\n")
            if not line.strip() or line.startswith("Symbol "):
                continue
            if line[0] != " ":
                parts = line.split()
                current = parts[0]
                table[current] = [parts[-1]] if len(parts) > 1 else []
            elif current is not None:
                table[current].append(line.strip())
    return table


# The one qstr load whose encoding P07's extra qstrs change: zeniba_import
# passes MP_QSTR___path__ to mp_load_method_maybe(). The number is 879 in
# the P04 image, which the assembler encodes as movw, and 880 in the P07
# image, which fits a Thumb-2 modified immediate and becomes mov.w.
QSTR_LOADS = {"zeniba_import": ("__path__", "mp_load_method_maybe")}
QSTR_LOAD = re.compile(r"^(movw|mov\.w) (r1), #(\d+)$")


def qstr_load(body, name, qstr, callee):
    """Rewrites each verified load of `qstr` into r1 for `callee` in `body`.

    A load is verified when its immediate is the image's number for `qstr`
    and the next branch with link calls `callee`, with no instruction in
    between that names r1. Returns how many loads it rewrote.
    """
    done = 0
    for i, insn in enumerate(body):
        m = QSTR_LOAD.match(insn)
        if not m or int(m.group(3)) != qstr:
            continue
        j = next((k for k in range(i + 1, min(i + 4, len(body))) if body[k].startswith("bl ")), None)
        if j is None or not body[j].endswith("<%s>" % callee):
            continue
        if any(re.search(r"\br1\b", body[k]) for k in range(i + 1, j)):
            continue
        body[i] = "mov r1, #QSTR(%s)" % name
        done += 1
    return done


def functions(dis_path, wanted, qstrs=None, loads=None):
    """Normalized instruction lists of the functions whose names match.

    With `qstrs` ({name: number} of this image), each function in QSTR_LOADS
    has its verified qstr loads rewritten by name before immediates are
    normalized, and `loads` gets {function: loads rewritten}.
    """
    out = {}
    name = None
    body = None
    head = re.compile(r"^[0-9a-f]+ <([^>]+)>:$")
    with open(dis_path) as f:
        for line in f:
            m = head.match(line.rstrip("\n"))
            if m:
                name = m.group(1)
                body = [] if wanted.match(name) else None
                if body is not None:
                    out[name] = body
                continue
            if body is None:
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 3 or not parts[0].strip().endswith(":"):
                continue
            insn = " ".join(p.strip() for p in parts[2:])
            insn = insn.split("@")[0].strip()  # literal pool comments carry addresses
            insn = re.sub(r"<([^>+]+)(\+0x[0-9a-f]+)?>", r"<\1>", insn)
            insn = re.sub(r"\b[0-9a-f]{8}\b", "ADDR", insn)
            body.append(insn)
    for fn, body in out.items():
        if fn in QSTR_LOADS and qstrs is not None:
            name, callee = QSTR_LOADS[fn]
            n = qstr_load(body, name, qstrs[name], callee) if name in qstrs else 0
            if loads is not None:
                loads[fn] = n
        for i, insn in enumerate(body):
            # Literal loads, address arithmetic and movw/movt carry addresses
            # and qstr numbers, which shift when P07 adds code and qstrs.
            # Other immediates, mov.w included, must match.
            if insn.startswith((".word", "ldr", "adr", "add", "movw", "movt")):
                insn = re.sub(r"#-?\d+", "#N", insn)
            body[i] = re.sub(r"0x[0-9a-f]+", "HEX", insn) if insn.startswith(".word") else insn
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True)
    p.add_argument("--p04", required=True)
    p.add_argument("--out", required=True)
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)

    base = os.path.join(a.image, "zenibaos-p07-experiment")
    p04 = os.path.join(a.p04, "zenibaos-p04-experiment")
    for ext in (".uf2", ".elf", ".elf.map", ".dis"):
        expect(os.path.isfile(base + ext), "image has %s" % ext)
    elf = base + ".elf"

    info = run("picotool", "info", "-a", base + ".uf2")
    with open(os.path.join(a.out, "picotool.txt"), "w") as f:
        f.write(info)
    expect("zenibaos-p07" in info, "UF2 version string names the P07 experiment")
    m = re.search(r"^ binary end:\s+(0x[0-9a-f]+)", info, re.M)
    expect(m is not None and int(m.group(1), 16) < ROMFS_START,
           "binary ends below the ROMFS partition (%s)" % (m and m.group(1)))

    expect(elf_flags(elf) == SOFT_FLOAT_FLAGS == elf_flags(p04 + ".elf"),
           "soft-float ELF flags 0x%x, as in P04" % (elf_flags(elf) or 0))

    syms = symbols(elf)
    for s in P07_SYMBOLS + P04_SYMBOLS:
        expect(s in syms, "symbol %s is linked" % s)

    with open(elf, "rb") as f:
        blob = f.read()
    for name in FROZEN:
        expect(name.encode() + b"\0" in blob, "frozen module %s" % name)
    expect(b"ZenibaOS P07 experiment" in blob, "board name identifies the P07 experiment")
    expect(b"ZenibaOS P04 experiment" not in blob, "no leftover P04 board name")
    expect(b"_zeniba_net\0" in blob, "module name _zeniba_net is in the image")

    # The DNS table reaches lwIP only through the API it wraps, and nothing
    # else in the image calls it.
    xr = xrefs(base + ".elf.map")
    for sym in ("dns_gethostbyname", "lwip_lock_acquire", "lwip_lock_release", "ipaddr_ntoa_r"):
        users = xr.get(sym, [])[1:]
        expect(any(u.endswith("zeniba_dns.c.o") for u in users), "zeniba_dns.c calls %s" % sym)
    for sym in ("zn_dns_start", "zn_dns_poll", "zn_dns_cancel", "zn_dns_reset"):
        users = xr.get(sym, [])[1:]
        expect(users and all(u.endswith("modzeniba_net.c.o") for u in users),
               "only modzeniba_net.c calls %s (%s)" % (sym, ", ".join(os.path.basename(u) for u in users)))
    # SET05: the scan reaches the driver only through cyw43_wifi_scan(), its
    # state and the lwIP lock, and only the module binding calls the table.
    # The vendor's blocking WLAN.scan() stays the only other caller.
    for sym in ("cyw43_wifi_scan", "cyw43_state", "lwip_lock_acquire", "lwip_lock_release"):
        users = xr.get(sym, [])[1:]
        expect(any(u.endswith("zeniba_scan.c.o") for u in users), "zeniba_scan.c uses %s" % sym)
    # Everything the object references. No gc_*, m_* or mp_obj_*: the CYW43
    # callback, which runs from PendSV, has no way to allocate or raise.
    allowed = {"cyw43_wifi_scan", "cyw43_state", "lwip_lock_acquire", "lwip_lock_release",
               "memcmp", "memcpy", "memset"}
    refs = {sym for sym, files in xr.items() if any(u.endswith("zeniba_scan.c.o") for u in files[1:])}
    expect(refs and refs <= allowed, "zeniba_scan.c references only the driver, the lock and mem* (%s)"
           % ", ".join(sorted(refs)))
    users = sorted(os.path.basename(u) for u in xr.get("cyw43_wifi_scan", [])[1:])
    expect(users == ["network_cyw43.c.o", "zeniba_scan.c.o"],
           "cyw43_wifi_scan is called by the vendor WLAN and zeniba_scan.c only (%s)" % ", ".join(users))
    for sym in ("zn_scan_start", "zn_scan_poll", "zn_scan_count", "zn_scan_get", "zn_scan_hidden",
                "zn_scan_cancel", "zn_scan_reset", "zn_scan_active", "zn_scan_get_stats"):
        users = xr.get(sym, [])[1:]
        expect(users and all(u.endswith("modzeniba_net.c.o") for u in users),
               "only modzeniba_net.c calls %s (%s)" % (sym, ", ".join(os.path.basename(u) for u in users)))
    for sym in ("__wrap_gc_collect",):
        users = [os.path.basename(u) for u in xr.get(sym, [])[1:]]
        expect("gc.c.o" in users and "modgc.c.o" in users, "gc.c and modgc.c still reach %s" % sym)
    expect(not xr.get("gc_collect", [None])[1:], "nothing references the port's gc_collect")

    # P04's adapter is unchanged instruction for instruction.
    names = {n for n, _ in QSTR_LOADS.values()}
    my_qstrs, their_qstrs = qstr_numbers(elf, names), qstr_numbers(p04 + ".elf", names)
    for n in sorted(names):
        expect(n in my_qstrs and n in their_qstrs,
               "qstr %s found once in both images' qstr pools (P04 %s, P07 %s)" % (
                   n, their_qstrs.get(n), my_qstrs.get(n)))
    my_loads, their_loads = {}, {}
    mine = functions(base + ".dis", P04_FUNCTION, my_qstrs, my_loads)
    theirs = functions(p04 + ".dis", P04_FUNCTION, their_qstrs, their_loads)
    for fn, (n, callee) in sorted(QSTR_LOADS.items()):
        expect(my_loads.get(fn, 0) >= 1 and my_loads.get(fn) == their_loads.get(fn),
               "%s loads qstr %s for %s in both images, compared by name (P04 %s, P07 %s)" % (
                   fn, n, callee, their_loads.get(fn), my_loads.get(fn)))
    expect(len(theirs) >= 40, "found %d P04 adapter functions to compare" % len(theirs))
    expect("heap_walk" in theirs and "heap_walk" in mine, "the heap walk (HF14) is among the compared functions")
    expect(sorted(mine) == sorted(theirs),
           "same adapter functions in both images (missing %s, extra %s)" % (
               sorted(set(theirs) - set(mine)), sorted(set(mine) - set(theirs))))
    differ = [n for n in theirs if n in mine and mine[n] != theirs[n]]
    expect(not differ, "adapter functions and main() have identical normalized instructions (differ: %s)" % differ)

    # lwip_tcp_send() is the patched one. In the vendor code the ERR_MEM
    # retry goes straight from a successful tcp_output() to the 50 ms wait.
    # The patch tests the socket timeout in between and leaves a
    # non-blocking socket through the EAGAIN exit. Blocking sockets keep the
    # same tcp_write, tcp_output and mp_hal_delay_ms calls as P04.
    send_re = re.compile(r"^lwip_tcp_send$")
    mine_send = functions(base + ".dis", send_re).get("lwip_tcp_send")
    theirs_send = functions(p04 + ".dis", send_re).get("lwip_tcp_send")
    expect(mine_send is not None and theirs_send is not None, "lwip_tcp_send is linked in both images")
    if mine_send is not None and theirs_send is not None:
        def calls(body, fn):
            return sum(1 for i in body if i.startswith("bl ") and i.endswith("<%s>" % fn))

        def retry_gap(body):
            """Instructions between the first tcp_output() call and the wait."""
            i = next((k for k, x in enumerate(body) if x.startswith("bl ") and x.endswith("<tcp_output>")), None)
            if i is None:
                return None
            j = next((k for k in range(i + 1, len(body))
                      if body[k].startswith("bl ") and body[k].endswith("<mp_hal_delay_ms>")), None)
            return None if j is None else body[i + 1 : j]

        expect(mine_send != theirs_send, "lwip_tcp_send differs from P04 (patched)")
        for fn in ("tcp_write", "tcp_output", "mp_hal_delay_ms"):
            expect(calls(mine_send, fn) == calls(theirs_send, fn) >= 1,
                   "lwip_tcp_send calls %s as in P04 (%d)" % (fn, calls(mine_send, fn)))
        gm, gt = retry_gap(mine_send), retry_gap(theirs_send)
        expect(gm is not None and gt is not None, "found the ERR_MEM retry in both images")
        if gm is not None and gt is not None:
            def zero_tests(gap):
                return sum(1 for x in gap if x.startswith("cmp") and x.endswith("#0"))

            def exits(gap):
                return sum(1 for x in gap if x.startswith(("beq", "cbz")))

            expect(zero_tests(gm) == zero_tests(gt) + 1 and exits(gm) == exits(gt) + 1,
                   "ERR_MEM retry tests the timeout and branches out before the wait "
                   "(P04: %s | P07: %s)" % ("; ".join(gt), "; ".join(gm)))

    # Memory: what P07 adds to SRAM and flash.
    mine_s, theirs_s = section_sizes(elf), section_sizes(p04 + ".elf")
    lines = []
    for sec in (".text", ".rodata", ".data", ".bss", ".ram_vector_table", ".uninitialized_data"):
        if sec in mine_s or sec in theirs_s:
            a_ = mine_s.get(sec, (0, 0))[1]
            b_ = theirs_s.get(sec, (0, 0))[1]
            lines.append("%-22s p04=%8d p07=%8d delta=%+d" % (sec, b_, a_, a_ - b_))
    sram_delta = sum(mine_s.get(s, (0, 0))[1] - theirs_s.get(s, (0, 0))[1] for s in (".data", ".bss"))
    lines.append("static SRAM delta (.data + .bss): %+d bytes" % sram_delta)
    with open(os.path.join(a.out, "memory.txt"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    # Was 512, with 288 used by DNS and the service. SET05 adds 696: 16 rows
    # of 38 bytes, 40 bytes of state and 48 of counters, measured at 984 in
    # all. The table is static so that the callback never allocates.
    expect(0 <= sram_delta <= 1024, "P07 adds at most 1024 bytes of static SRAM (%+d)" % sram_delta)

    with open(os.path.join(a.out, "report.txt"), "w") as f:
        f.write("\n".join(report) + "\n")
    if failures:
        print("%d check(s) failed" % len(failures), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
