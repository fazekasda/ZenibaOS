#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Tests for the N06 budget and N46 final audit checks of audit.py.

Builds small ELF32 files and header trees in a temporary directory and
runs the audit's pure functions on them: the ELF reader, the memp
descriptor reader, mp_frozen_names, the header preprocessor, every
budget check and the N46 frozen-module, native-builtin, dependency input
set and pin extraction, all-attribute diff exact allow-list, layout and
V1-digest checks, each on a passing case and on a case one step past its
limit, including the real ELF + input-manifest pin extraction path, the
content-pinned source and exact-reference derivation allow-list, the
every-attribute exact multiset diff with store-path hash normalization, and
the N81 full-image checks: the 320 KiB reserve boundary, map-based static SRAM,
undefined and linked feature symbols, replacement glue, and the pinned values.

  python3 -I test_audit.py --audit PATH

Prints one line per check. Any failed check exits 1.
"""

import argparse
import copy
import importlib.util
import json
import pathlib
import struct
import sys
import tempfile

failures = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


def load(path):
    spec = importlib.util.spec_from_file_location("netnative_audit", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---- a minimal ELF32 writer ----

def elf32(sections, symbols):
    """sections: [(name, type, addr, data or size)]; symbols:
    [(name, value, size)]. Returns the file bytes."""
    shstr = b"\0"
    names = {}
    for n in [s[0] for s in sections] + [".symtab", ".strtab", ".shstrtab"]:
        names[n] = len(shstr)
        shstr += n.encode() + b"\0"
    strtab, syms = b"\0", b"\0" * 16
    for item in symbols:
        # (name, value, size) defines a global object in section 1; a fourth
        # and fifth item give the section index and the st_info byte.
        n, v, size = item[:3]
        shndx = item[3] if len(item) > 3 else 1
        info = item[4] if len(item) > 4 else 0x11
        syms += struct.pack("<IIIBBH", len(strtab), v, size, info, 0, shndx)
        strtab += n.encode() + b"\0"
    body, headers = b"", []
    off0 = 52
    for name, typ, addr, data in sections:
        off = off0 + len(body)
        if typ == 8:  # NOBITS
            headers.append((names[name], typ, 0, addr, off, data, 0, 0, 4, 0))
        else:
            headers.append((names[name], typ, 0, addr, off, len(data), 0, 0, 4, 0))
            body += data
    nsec = len(sections) + 1
    for name, typ, data, link, ent in ((".symtab", 2, syms, nsec + 1, 16), (".strtab", 3, strtab, 0, 0),
                                       (".shstrtab", 3, shstr, 0, 0)):
        headers.append((names[name], typ, 0, 0, off0 + len(body), len(data), link, 0, 1, ent))
        body += data
    shoff = off0 + len(body)
    head = b"\x7fELF\x01\x01\x01" + b"\0" * 9
    head += struct.pack("<HHIIIIIHHHHHH", 2, 40, 1, 0, 0, shoff, 0, 52, 0, 0, 40,
                        len(headers) + 1, len(headers))
    table = b"\0" * 40 + b"".join(struct.pack("<10I", *h) for h in headers)
    return head + body + table


RODATA, BSS = 0x10001000, 0x20001000


def sample_elf(base_ok=True, native=True):
    """An image with two memp pools, ram_heap, frozen names, the native
    module symbols and strings, and the linker boundary symbols."""
    tcp = struct.pack("<HHII", 16, 32, BSS + 0x100 if base_ok else BSS + 0x104, 0)
    udp = struct.pack("<HHII", 80, 5, BSS + 0x400, 0)
    frozen = b"main.py\0zeniba_shell.py\0"
    native_names = (b"zeniba_netsvc\0zeniba_wifi\0zeniba_wifiscan\0zeniba_net\0"
                    if native else b"")
    rodata = tcp + udp + frozen + native_names
    syms = [
        ("memp_TCP_SEG", RODATA, 12), ("memp_UDP_PCB", RODATA + 12, 12),
        ("mp_frozen_names", RODATA + 24, len(frozen)),
        ("memp_memory_TCP_SEG_base", BSS + 0x100, 515), ("memp_memory_UDP_PCB_base", BSS + 0x400, 403),
        ("memp_pools", RODATA, 8),  # not a 12-byte descriptor: ignored
        ("ram_heap", BSS + 0x800, 8019),
        ("__bss_end__", BSS + 0x3000, 0), ("__HeapLimit", BSS + 0x3800, 0),
        ("__GcHeapStart", BSS + 0x4000, 0), ("__GcHeapEnd", 0x2007F000, 0),
        ("__StackLimit", BSS + 0x4000, 0), ("__StackBottom", 0x2007F000, 0),
        ("__StackTop", 0x20082000, 0), ("__psram_end__", 0x11000000, 0),
    ]
    if native:
        off = RODATA + 24 + len(frozen)
        for name, size in (("zeniba_netsvc_module", len(b"zeniba_netsvc\0")),
                           ("zeniba_wifi_module", len(b"zeniba_wifi\0")),
                           ("zeniba_wifiscan_module", len(b"zeniba_wifiscan\0")),
                           ("znlg_facade", len(b"zeniba_net\0")),
                           ("znh_service_started", len(b"zeniba_net\0"))):
            syms.append((name, off, size))
            off += size
    return elf32([(".rodata", 1, RODATA, rodata), (".data", 1, 0x20000100, b"\0" * 64),
                  (".bss", 8, BSS, 0x3000)], syms)


LWIPOPTS = """#ifndef X_H
#define X_H
#define LWIP_IPV6 1
/* a comment
   over lines */
#include "extmod/lwip-include/lwipopts_common.h"
#include "pico/rand.h"
#endif
"""
COMMON = """#include "py/mpconfig.h"
#define MEM_ALIGNMENT 4 // trailing
#if MICROPY_PY_NETWORK_PPP_LWIP
#define PPP_SUPPORT 1
#endif
#define MEMP_NUM_UDP_PCB (4 + LWIP_MDNS_RESPONDER)
#define LWIP_MDNS_RESPONDER 1
#ifndef MEM_SIZE
#if 0
#define MEM_SIZE (5000)
#endif
#if 1
#define MEM_SIZE (8000)
#define TCP_MSS (800)
#define TCP_WND (8 * TCP_MSS)
#define MEMP_NUM_TCP_SEG (32)
#elif 1
#define MEM_SIZE (1)
#else
#define MEM_SIZE (2)
#endif
#endif
#define LWIP_RAND() get_rand_32()
"""
TLS = """#define MICROPY_MBEDTLS_CONFIG_BARE_METAL (1)
#include "extmod/mbedtls/mbedtls_config_common.h"
"""
TLS_COMMON = """#define MBEDTLS_SSL_MAX_CONTENT_LEN (16384)
#define MBEDTLS_SSL_IN_CONTENT_LEN  (MBEDTLS_SSL_MAX_CONTENT_LEN)
#define MBEDTLS_SSL_OUT_CONTENT_LEN (4096)
#if !MICROPY_MBEDTLS_CONFIG_BARE_METAL
#define MBEDTLS_SSL_OUT_CONTENT_LEN (1)
#endif
"""


def source_tree(root, common=COMMON, tls_common=TLS_COMMON):
    mp = root / "micropython"
    for rel, text in (("ports/rp2/lwip_inc/lwipopts.h", LWIPOPTS),
                      ("extmod/lwip-include/lwipopts_common.h", common),
                      ("ports/rp2/mbedtls/mbedtls_config_port.h", TLS),
                      ("extmod/mbedtls/mbedtls_config_common.h", tls_common)):
        (mp / rel).parent.mkdir(parents=True, exist_ok=True)
        (mp / rel).write_text(text)
    for dep in ("lwip", "mbedtls", "pico-sdk", "cyw43-driver"):
        (mp / "lib" / dep).mkdir(parents=True, exist_ok=True)
    return root


def input_manifest(root, missing=(), extra_drvs=(), extra_srcs=(), extra_refs=()):
    """A Nix-derived input manifest for the unit tests: reference pin
    lines plus a full sorted set of input .drv and source paths. missing
    names omit their pinned drv from the input set; extra_drvs and
    extra_srcs add netnative-only inputs; extra_refs add ref name drvPath
    lines."""
    root.mkdir(parents=True, exist_ok=True)
    lines = ["# image drvAttrs context + buildRoot drvAttrs context",
             "# image-src-drv /nix/store/" + "0" * 32 + "-test-buildroot.drv"]
    drvs, sources = set(), set()
    for idx, n in enumerate(("micropython", "pico-sdk", "lwip", "mbedtls", "cyw43-driver")):
        h = f"{idx + 1:032x}"
        drv = f"/nix/store/{h}-{n}.drv"
        out = f"/nix/store/{h[:-1]}f-{n}-source"
        lines.append(f"pin {n} rev-{n} {drv} {out}")
        if n not in missing:
            drvs.add(drv)
    for name, path in extra_refs:
        lines.append(f"ref {name} {path}")
    for path in extra_drvs:
        drvs.add(path)
    for path in extra_srcs:
        sources.add(path)
    for path in sorted(drvs):
        lines.append(f"drv {path}")
    for path in sorted(sources):
        lines.append(f"src {path}")
    p = root / "input-manifest.txt"
    p.write_text("\n".join(lines) + "\n")
    return p


def pin_elf(root, mbed="3.6.6", sdk="2.3.0",
            mp_tag="bw-1.29.0-gc-zenibaos-netnative", fw="JCYW_TEST_FW"):
    root.mkdir(parents=True, exist_ok=True)
    ro = bytearray()

    def put(data):
        off = len(ro)
        ro.extend(data + b"\0")
        return RODATA + off

    put(f"3.4.0; MicroPython {mp_tag} on 2026-09-23".encode())
    put(b"MicroPython-1.29.0-arm--with-newlib4.4.0")
    put(f"Mbed TLS {mbed}".encode())
    put(fw.encode())
    sdk_addr = put(sdk.encode())
    entry_addr = RODATA + len(ro)
    ro.extend(struct.pack("<HHII", 6, 0x5052, 0x5360B3AB, sdk_addr))
    binary_info_addr = 0x10002000
    p = root / "pin.elf"
    p.write_bytes(elf32([
        (".rodata", 1, RODATA, bytes(ro)),
        (".binary_info", 1, binary_info_addr, struct.pack("<I", entry_addr)),
        (".data", 1, 0x20000100, b"\0" * 64),
        (".bss", 8, BSS, 0x3000),
    ], []))
    return p


def full_tests(m, tmp):
    """N81: the full-image checks on their pure inputs, each on a passing
    case and on a mutant that must fail. The real images are audited by the
    tufty2350-netnative-full check."""
    import types

    # Reserve boundary: one byte below, exactly at, and one byte above.
    fl = m.FREE_MIN_NETNATIVE
    check(m.reserve_verdict(fl - 1, fl) == "below" and m.reserve_verdict(fl, fl) == "at"
          and m.reserve_verdict(fl + 1, fl) == "above",
          "reserve_verdict puts 320 KiB - 1, 320 KiB and 320 KiB + 1 below, at and above")
    check(m.reserve_verdict(338316, fl) == "above" and m.reserve_verdict(186500, fl) == "below",
          "the N45 image (338316) is above the reserve and the full image (186500) below it")

    # Map parsing: inline and name-on-its-own-line entries, other sections ignored.
    map_text = (
        " .text          0x10000000      0x40 a.c.o\n"
        " .bss           0x20000100      0x100 build/znet_ws.c.o\n"
        " .data\n"
        "                0x20000400       0x40 build/znet_discovery.c.o\n"
        " .bss\n"
        "                0x20000500        0x8 build/mdns_browse.c.o\n"
        " .rodata        0x10000100       0x99 z.c.o\n")
    rows = m.map_input_sections(map_text)
    check(rows == [(".bss", 0x100, "build/znet_ws.c.o"), (".data", 0x40, "build/znet_discovery.c.o"),
                   (".bss", 8, "build/mdns_browse.c.o")],
          "map_input_sections reads inline and wrapped .bss/.data rows and skips other sections (%r)" % rows)
    check(m.object_static(rows, ("znet_ws.c.o",)) == 0x100
          and m.object_static(rows, m.FULL_DISCOVERY_OBJECTS) == 0x48,
          "object_static sums the named objects by file name")

    # Feature symbols read from the ELF: data by address, code not counted.
    base = sample_elf()
    # A .text section with a FUNC symbol of the same prefix (info 0x12, GLOBAL
    # FUNC, section 1) and a data symbol in .bss: only the data counts.
    lenient = m.Elf(elf32([(".text", 1, 0x10001000, b"\0" * 0x100),
                           (".data", 1, 0x20000100, b"\0" * 64), (".bss", 8, BSS, 0x3000)],
                          [("_ZN8zenibaos3net3ffi2ws2WSxx", BSS + 0x20, 100),
                           ("_ZN8zenibaos3net3ffi2ws4codeE", 0x10001000, 50, 1, 0x12)]))
    check(m.symbol_static(lenient, "_ZN8zenibaos3net3ffi2ws") == 100,
          "symbol_static counts the .bss data symbol (100) and not the .text function (50)")
    check(m.symbol_static(m.Elf(base), "memp_memory_TCP") == 515 and m.symbol_static(m.Elf(base), "nothere_") == 0,
          "symbol_static counts a pool array in .bss (515 bytes) and is 0 for an absent prefix")

    # Undefined symbols: a strong undefined name fails, a weak one does not.
    undef = m.Elf(elf32([(".rodata", 1, RODATA, b"\0" * 8)],
                        [("zn_missing", 0, 0, 0, 0x12), ("zn_weak", 0, 0, 0, 0x22)]))
    check(undef.undefined == {"zn_missing"}, "Elf names strong undefined symbols and skips weak ones (%r)"
          % undef.undefined)
    check(not m.Elf(base).undefined, "a linked sample ELF has no undefined symbol")

    # Feature symbols, absent entry points, undefined names, glue and frozen set.
    def fake(names, undefined=()):
        return types.SimpleNamespace(symbols={n: (0x20000000, 0) for n in names}, undefined=set(undefined))

    feats = [s for _, s in m.FULL_FEATURE_SYMBOLS]
    frozen = ["main.py", "zeniba_shell.py", "zeniba_netsvc.py"]
    good = m.full_feature_checks(fake(feats), frozen, list(frozen))
    check(not failing(good), "full_feature_checks passes the linked features (%r)" % failing(good))
    check(failing(m.full_feature_checks(fake(feats[1:]), frozen, list(frozen))) == [
          "full: HTTP server reply is linked"],
          "full_feature_checks fails when a feature symbol is not linked")
    check(failing(m.full_feature_checks(fake(feats + ["znr_bind"]), frozen, list(frozen))) == [
          "full: no radio, AP or portal DNS entry point is linked"],
          "full_feature_checks fails when the radio binding entry point is linked")
    check(failing(m.full_feature_checks(fake(feats + ["zn_portal_dns_init"]), frozen, list(frozen))) == [
          "full: no radio, AP or portal DNS entry point is linked"],
          "full_feature_checks fails when the portal DNS responder is linked")
    check(failing(m.full_feature_checks(fake(feats, ["zn_missing"]), frozen, list(frozen))) == [
          "full: no strong undefined symbol in the ELF"],
          "full_feature_checks fails on a strong undefined symbol")
    glue = frozen + ["zeniba_ws.py"]
    check(failing(m.full_feature_checks(fake(feats), glue, list(frozen))) == [
          "full: no replacement Python glue is frozen for these features",
          "full: the frozen modules are the N45 set, unchanged"],
          "full_feature_checks fails on a frozen WebSocket glue module (mutant)")
    check(failing(m.full_feature_checks(fake(feats), frozen + ["zeniba_mdns_shim.py"], list(frozen))) == [
          "full: no replacement Python glue is frozen for these features",
          "full: the frozen modules are the N45 set, unchanged"],
          "full_feature_checks fails on a frozen mDNS glue module (mutant)")
    check(not any(m.FULL_GLUE_RE.search(x) for x in ["zeniba_shell.py", "zeniba_netsvc.py", "zeniba_wifi_page.py"]),
          "a frozen module outside the feature names does not count as glue (negative control)")

    # Pinned measurements and the reserve verdict.
    pins = dict(m.FULL_PINS)
    check(not failing(m.full_pin_checks(pins)), "full_pin_checks passes the pinned measurements")
    for name in m.FULL_PINS:
        bad = dict(pins, **{name: pins[name] + 1})
        check(failing(m.full_pin_checks(bad)) and failing(m.full_pin_checks(bad))[0].startswith(
              "full: %s is the pinned" % name),
              "full_pin_checks fails when %s grows by one byte (mutant)" % name)
    at_floor = dict(pins, free=fl)
    check("full: the free space against the 320 KiB reserve is the pinned verdict "
          "(a known gap: the image is not promotable at this reserve)" in failing(m.full_pin_checks(at_floor)),
          "full_pin_checks fails when the free space sits exactly at the reserve (mutant)")
    above = dict(pins, free=fl + 1)
    check(len(failing(m.full_pin_checks(above))) >= 2,
          "full_pin_checks fails one byte above the reserve, with the pin and the verdict (mutant)")

    # Free space is not checked by budget_checks when the floor is None (full image).
    lw, tls = {"MEM_SIZE": 8000, "MEM_ALIGNMENT": 4, "MEMP_NUM_TCP_SEG": 32, "MEMP_NUM_UDP_PCB": 5}, \
        {"MBEDTLS_SSL_IN_CONTENT_LEN": 16384, "MBEDTLS_SSL_OUT_CONTENT_LEN": 4096}
    labels = [l for _, l, _ in m.budget_checks("t", m.elf_facts(m.Elf(base)), lw, tls, 1, None)]
    check(not any("keeps at least" in l for l in labels),
          "budget_checks skips the floor check when given no floor (full image)")


def parse_arena_tests(m):
    """CTF30: the check on mp_parse_set_arena(), with mutants of a lost fix."""
    def elf(body, name="mp_parse_set_arena"):
        return m.Elf(elf32([(".text", 1, RODATA, body)], [(name, RODATA | 1, len(body))]))

    empty = b"\x70\x47"                # bx lr
    stores = b"\x18\x60\x70\x47"       # str r0, [r3]; bx lr

    def passed(image, cand):
        return [ok for ok, _, _ in m.parse_arena_checks("t", image, cand)]

    check(passed(elf(empty), elf(stores)) == [True, True], "an empty setter passes")
    check(passed(elf(stores), elf(stores))[0] is False, "a setter that stores the buffer fails")
    check(passed(elf(empty, "other"), elf(stores))[0] is False, "a missing setter fails")
    check(passed(elf(empty), elf(empty))[1] is False, "a V1 control that cannot fail fails")
    check(passed(elf(empty), elf(stores, "other"))[1] is False, "a V1 control without the setter fails")


def ctf_tests(m):
    """All CTF tests with the pins of the audit, then with a reserve that is
    met to the byte and with one that is missed by a stated number. A change
    that states a shortfall must not have to touch these tests."""
    pins, stated = m.CTF_PINS, m.CTF_SHORT
    ctf_tests_once(m)
    for short in (0, 1, 9912):
        free = m.CTF_FREE_MIN - short
        m.CTF_PINS = dict(pins, free=free, firmware_use=2048 * 1024 - free)
        m.CTF_SHORT = short
        ctf_tests_once(m)
    m.CTF_PINS, m.CTF_SHORT = pins, stated


def ctf_tests_once(m):
    """CTF11: the CTF image checks on their pure inputs. The real image is
    audited by the tufty2350-ctf check."""
    import types

    def fake(names, undefined=()):
        return types.SimpleNamespace(symbols={n: (0x10000000, 0) for n in names}, undefined=set(undefined))

    feats = [s for _, s in m.CTF_FEATURE_SYMBOLS]
    frozen = ["main.py", "zeniba_shell.py"]
    n45 = frozen + list(m.CTF_UNFROZEN)
    frozen = frozen + list(m.CTF_FROZEN)
    # The stock responder of lwIP is in every image and is not the discovery feature.
    good = m.ctf_feature_checks(fake(feats + ["mdns_resp_init", "zn_scan_start"]), frozen, n45[::-1])
    check(not failing(good), "ctf_feature_checks passes the HTTP subset (%r)" % failing(good))
    for label, sym in m.CTF_FEATURE_SYMBOLS:
        names = [s for s in feats if s != sym]
        check(failing(m.ctf_feature_checks(fake(names), frozen, n45)) == ["ctf: %s is linked" % label],
              "ctf_feature_checks fails without %s (mutant)" % sym)
    for label, sym in (("WebSocket", "znws_request_upgrade"), ("WebSocket", "znx_ws_open"),
                       ("mDNS", "zn_mdns_advertise"), ("mDNS", "zn_mdns_browse_start"),
                       ("portal", "znx_portal_configure"), ("portal", "zn_portal_dns_init"),
                       ("discovery", "znd_link_published"), ("WLAN alias", "znw_bind")):
        check(failing(m.ctf_feature_checks(fake(feats + [sym]), frozen, n45))
              == ["ctf: no %s symbol is linked" % label],
              "ctf_feature_checks fails when %s is linked (mutant)" % sym)
    check(failing(m.ctf_feature_checks(fake(feats, ["zn_missing"]), frozen, n45))
          == ["ctf: no strong undefined symbol in the ELF"],
          "ctf_feature_checks fails on a strong undefined symbol (mutant)")
    others = ["ctf: the other frozen modules are those of the N45 image, the store and the mailbox"]
    for what, ctf, base in (("an added frozen module", frozen + ["zeniba_http.py"], n45),
                            ("a missing frozen module", frozen[1:], n45),
                            ("a missing store", frozen[:-2], n45),
                            ("a left out module that N45 never had", frozen, n45[:-1])):
        check(failing(m.ctf_feature_checks(fake(feats), ctf, base)) == others,
              "ctf_feature_checks fails on %s (mutant)" % what)
    for back in m.CTF_UNFROZEN:
        check(failing(m.ctf_feature_checks(fake(feats), frozen + [back], n45))
              == ["ctf: no frozen module that was left out is back"],
              "ctf_feature_checks fails when %s is back (mutant)" % back)

    def table(*at):
        return types.SimpleNamespace(symbols={m.CTF_SESSION_TABLE + "17h%d" % i: (a, 8) for i, a in enumerate(at)},
                                     section=lambda name: {".bss": (0x20000100, 0x100)}[name])

    check(not failing(m.ctf_table_checks(table(0x20000100))), "ctf_table_checks passes the table in .bss")
    for what, at in (("in .data", (0x200000F0,)), ("after .bss", (0x20000200,)), ("absent", ()),
                     ("there twice", (0x20000100, 0x20000110))):
        check(failing(m.ctf_table_checks(table(*at))) == ["ctf: the HTTP session table is in .bss"],
              "ctf_table_checks fails when the table is %s (mutant)" % what)

    # The header of the image's own pools changes what its lwipopts.h says.
    with tempfile.TemporaryDirectory() as d:
        own = pathlib.Path(d, "own.h")
        own.write_text("#undef MEM_SIZE\n#define MEM_SIZE (3 * COUNT)\n#define COUNT 500\n")
        got = m.preprocess(own.parent, (own.name,), {"MEM_SIZE": "8000", "TCP_MSS": "800"})
        check(m.values(got, ("MEM_SIZE", "TCP_MSS")) == {"MEM_SIZE": 1500, "TCP_MSS": 800},
              "the image's own lwIP options replace those of the tree and keep the rest")

    check(m.CTF_FREE_MIN == 384 * 1024 == 393216, "the CTF image keeps 384 KiB free")
    pins = dict(m.CTF_PINS)
    check(not failing(m.ctf_pin_checks(pins)),
          "ctf_pin_checks passes the pinned measurements with %d bytes stated short" % m.CTF_SHORT)
    for name in pins:
        for step in (1, -1):
            moved = dict(pins, **{name: pins[name] + step})
            want = ["ctf: %s is the pinned measurement" % name]
            # At the reserve or below it, other free bytes are another shortfall.
            if max(0, m.CTF_FREE_MIN - moved["free"]) != m.CTF_SHORT:
                want.append(m.CTF_RESERVE_LABEL)
            check(failing(m.ctf_pin_checks(moved)) == want,
                  "ctf_pin_checks fails when %s moves by %+d, with %d stated short (mutant)"
                  % (name, step, m.CTF_SHORT))
    check(pins["firmware_use"] + pins["free"] == 2048 * 1024,
          "the pinned CTF figures agree with the partition")
    # The verdict comes from the free bytes. Only an exact shortfall that is
    # stated in CTF_SHORT passes below the reserve.
    stated = m.CTF_SHORT
    pinned = "ctf: free is the pinned measurement"
    for short, free, passes in ((0, 1, True), (0, 0, True), (0, -1, False), (7, -7, True),
                                (7, -8, False), (7, -6, False), (7, 0, False)):
        m.CTF_SHORT = short
        got = [l for l in failing(m.ctf_pin_checks(dict(pins, free=m.CTF_FREE_MIN + free)))
               if l != pinned]
        check(got == ([] if passes else [m.CTF_RESERVE_LABEL]),
              "ctf_pin_checks with %+d bytes to the reserve and %d stated: %s"
              % (free, short, "passes" if passes else "fails (mutant)"))
    m.CTF_SHORT = stated
    text = m.ctf_verdict({"free": m.CTF_FREE_MIN - 3})
    check("below" in text and "distance -3 bytes" in text, "ctf_verdict names the shortfall")


def failing(results):
    return [label for ok, label, _ in results if not ok]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--audit", required=True)
    a = p.parse_args()
    m = load(a.audit)
    tmp = pathlib.Path(tempfile.mkdtemp())

    # ELF reader, memp descriptors and frozen names.
    elf = m.Elf(sample_elf())
    pools = m.memp_pools(elf)
    check(pools == {"TCP_SEG": (16, 32, BSS + 0x100), "UDP_PCB": (80, 5, BSS + 0x400)},
          "memp_pools reads size, count and base, and skips memp_pools (%r)" % pools)
    check(m.frozen_modules(elf) == ["main.py", "zeniba_shell.py"], "frozen_modules splits mp_frozen_names")
    try:
        m.Elf(b"\x7fELF\x02\x01" + b"\0" * 60)
        check(False, "Elf refuses an ELF64 file")
    except ValueError:
        check(True, "Elf refuses an ELF64 file")
    try:
        elf.read(BSS, 4)
        check(False, "Elf.read refuses .bss, which has no file contents")
    except ValueError:
        check(True, "Elf.read refuses .bss, which has no file contents")
    facts = m.elf_facts(elf)
    check(facts["sections"][".data"] == 64 and facts["sections"][".bss"] == 0x3000
          and m.static_sram(facts) == 64 + 0x3000, "elf_facts sums static SRAM per section")

    # Header preprocessor.
    src = source_tree(tmp / "src")
    cfg = m.config(src)
    lw, tls = cfg["lwip"], cfg["tls"]
    check((lw["MEM_SIZE"], lw["TCP_MSS"], lw["TCP_WND"], lw["MEMP_NUM_TCP_SEG"], lw["MEM_ALIGNMENT"])
          == (8000, 800, 6400, 32, 4), "preprocess takes the #if 1 branch and expands macros (%r)" % lw)
    check(lw["MEMP_NUM_UDP_PCB"] == 5, "a macro defined after its use expands when read")
    check(lw["LWIP_IPV6"] == 1 and lw["LWIP_STATS"] is None, "an undefined name reports None")
    defs = m.preprocess(src / "micropython", m.LWIP_HEADERS, {"MICROPY_PY_NETWORK_PPP_LWIP": "1"})
    check(defs.get("PPP_SUPPORT") == "1", "a target macro from TARGET_MACROS resolves a live #if")

    def pp(body, predefined=None):
        """The defines of one header, or the Unresolved message."""
        d = tmp / "pp"
        d.mkdir(exist_ok=True)
        (d / "h.h").write_text(body)
        try:
            return m.preprocess(d, ("h.h",), predefined)
        except m.Unresolved as e:
            return "Unresolved: %s" % e

    r = pp("#if MICROPY_X\n#define A 1\n#endif\n")
    check(isinstance(r, str) and "#if MICROPY_X" in r, "a live #if on an undefined macro is refused (%r)" % r)
    r = pp("#if 0\n#define A 1\n#elif MICROPY_X\n#define A 2\n#else\n#define A 3\n#endif\n")
    check(isinstance(r, str) and "#elif MICROPY_X" in r,
          "#if 0 / #elif MICROPY_X / #else is refused, not sent to #else (%r)" % r)
    r = pp("#if 0\n#define A 1\n#elif MICROPY_X\n#define A 2\n#else\n#define A 3\n#endif\n",
           {"MICROPY_X": "1"})
    check(not isinstance(r, str) and r.get("A") == "2", "#elif MICROPY_X with MICROPY_X 1 takes #elif (%r)" % r)
    r = pp("#if 0\n#define A 1\n#elif MICROPY_X\n#define A 2\n#else\n#define A 3\n#endif\n",
           {"MICROPY_X": "0"})
    check(not isinstance(r, str) and r.get("A") == "3", "#elif MICROPY_X with MICROPY_X 0 takes #else (%r)" % r)
    r = pp("#if 1\n#define A 1\n#elif MICROPY_X\n#define A 2\n#else\n#define A 3\n#endif\n")
    check(not isinstance(r, str) and r.get("A") == "1", "#elif after a taken branch is not evaluated (%r)" % r)
    r = pp("#if 0\n#if MICROPY_X\n#define A 1\n#elif MICROPY_Y\n#define A 2\n#else\n#define A 3\n#endif\n"
           "#endif\n#define B 1\n")
    check(not isinstance(r, str) and "A" not in r and r.get("B") == "1",
          "conditions inside an inactive group are not evaluated (%r)" % r)
    r = pp("#ifdef MICROPY_X\n#define A 1\n#else\n#define A 2\n#endif\n")
    check(not isinstance(r, str) and r.get("A") == "2", "#ifdef on an undefined macro takes #else (%r)" % r)

    # Target macros against source rules and ELF evidence.
    tgt = tmp / "tgt"
    for name, (_, rules, _) in m.TARGET_MACROS.items():
        for rel, _ in rules:
            (tgt / rel).parent.mkdir(parents=True, exist_ok=True)
    texts = {
        "micropython/ports/rp2/mpconfigport.h":
            "#define MICROPY_PY_NETWORK_PPP_LWIP     (MICROPY_PY_LWIP)\n"
            "#define MICROPY_SSL_MBEDTLS                     (1)\n"
            "#define MICROPY_CONFIG_ROM_LEVEL                (MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES)\n",
        "tufty2350/board/mpconfigboard.cmake": "set(MICROPY_PY_LWIP ON)\n",
        "micropython/py/mpconfig.h": "#define MICROPY_PY_SSL_DTLS (MICROPY_SSL_MBEDTLS && "
                                     "MICROPY_CONFIG_ROM_LEVEL_AT_LEAST_EXTRA_FEATURES)\n",
    }
    for rel, text in texts.items():
        (tgt / rel).write_text(text)
    syms = {"memp_PPP_PCB": (0, 12), "mbedtls_ssl_cookie_check": (0, 4)}
    check(not failing(m.target_checks("t", tgt, syms)), "target macros pass with their source rules and ELF symbols")
    bad = failing(m.target_checks("t", tgt, {"mbedtls_ssl_cookie_check": (0, 4)}))
    check(bad == ["t: MICROPY_PY_NETWORK_PPP_LWIP = 1 agrees with the ELF"], "an ELF without PPP pools fails (%r)" % bad)
    bad = failing(m.target_checks("t", tgt, {"memp_PPP_PCB": (0, 12)}))
    check(bad == ["t: MICROPY_PY_SSL_DTLS = 1 agrees with the ELF"], "an ELF without DTLS symbols fails (%r)" % bad)
    (tgt / "tufty2350/board/mpconfigboard.cmake").write_text("set(MICROPY_PY_LWIP OFF)\n")
    bad = failing(m.target_checks("t", tgt, syms))
    check(len(bad) == 1 and "source rule" in bad[0], "a changed source rule fails (%r)" % bad)
    check((tls["MBEDTLS_SSL_IN_CONTENT_LEN"], tls["MBEDTLS_SSL_OUT_CONTENT_LEN"]) == (16384, 4096),
          "TLS content sizes follow the include and skip the #if ! branch")
    check(m._eval("defined(A) && !B", {"A": "1", "B": "0"}) == 1, "_eval handles defined, && and !")
    check(m._eval("A + 1", {}) is None and m._eval("__import__('os')", {}) is None,
          "_eval refuses undefined names and code")

    # Budget checks: the sample passes, each mutant fails its own check.
    def facts_of(blob):
        return m.elf_facts(m.Elf(blob))
    base = facts_of(sample_elf())
    ok = m.budget_checks("t", base, lw, tls, m.FREE_MIN)
    check(not failing(ok), "the sample image passes every budget check (%r)" % failing(ok))

    def mutant(name, edit, lwip=None, tls_v=None, free=m.FREE_MIN, expect=""):
        f = copy.deepcopy(base)
        edit(f)
        bad = failing(m.budget_checks("t", f, lwip or lw, tls_v or tls, free))
        check(len(bad) == 1 and expect in bad[0], "mutant %s fails only '%s' (%r)" % (name, expect, bad))

    S = "symbols"
    mutant("bss past the C heap", lambda f: f[S].update(__bss_end__=f[S]["__HeapLimit"] + 1),
           expect="static SRAM and the C heap")
    mutant("C heap into the GC heap", lambda f: f[S].update(__HeapLimit=f[S]["__GcHeapStart"] + 1),
           expect="static SRAM and the C heap")
    mutant("empty GC heap", lambda f: f[S].update(__GcHeapEnd=f[S]["__GcHeapStart"]),
           tls_v=dict(tls, MBEDTLS_SSL_IN_CONTENT_LEN=0, MBEDTLS_SSL_OUT_CONTENT_LEN=0),
           expect="GC heap is not empty")
    mutant("GC heap into the stack", lambda f: f[S].update(__GcHeapEnd=f[S]["__StackBottom"] + 1),
           expect="GC heap is not empty")
    mutant("stack past SRAM", lambda f: f[S].update(__StackTop=m.SRAM_END + 1), expect="stacks end inside")
    mutant("missing symbol", lambda f: f[S].pop("__StackTop"), expect="boundary symbols exist")
    mutant("pool past .bss", lambda f: f["pools"]["UDP_PCB"].update(bytes=0x3000), expect="memp_memory array")
    mutant("short pool", lambda f: f["pools"]["UDP_PCB"].update(bytes=399), expect="holds its count")
    mutant("ram_heap outside .bss", lambda f: f["ram_heap"].update(addr=BSS - 1), expect="lwIP heap is in .bss")
    mutant("ram_heap one byte off", lambda f: f["ram_heap"].update(bytes=8020), expect="MEM_SIZE matches")
    mutant("TCP_SEG count", lambda f: f["pools"]["TCP_SEG"].update(num=31, bytes=999),
           expect="MEMP_NUM_TCP_SEG")
    mutant("lwipopts UDP count", lambda f: None, lwip=dict(lw, MEMP_NUM_UDP_PCB=6), expect="MEMP_NUM_UDP_PCB")
    mutant("lwipopts MEM_SIZE", lambda f: None, lwip=dict(lw, MEM_SIZE=8004), expect="MEM_SIZE matches")
    mutant("free one byte short", lambda f: None, free=m.FREE_MIN - 1, expect="keeps at least")
    # The V1 floor and the netnative-only reserve, exactly at the boundary.
    check(m.FREE_MIN == 384 * 1024 == 393216, "the V1 384 KiB floor is unchanged")
    check(m.FREE_MIN_NETNATIVE == 320 * 1024 == 327680, "the native-only reserve is 320 KiB")
    check(m.FREE_MIN_NETNATIVE < m.FREE_MIN, "the netnative reserve is below the V1 floor")
    check(not failing(m.budget_checks("t", base, lw, tls, m.FREE_MIN, m.FREE_MIN)),
          "the V1 floor passes at exactly 384 KiB")
    check(failing(m.budget_checks("t", base, lw, tls, m.FREE_MIN - 1, m.FREE_MIN)),
          "one byte under the V1 floor fails")
    check(not failing(m.budget_checks("t", base, lw, tls, m.FREE_MIN_NETNATIVE, m.FREE_MIN_NETNATIVE)),
          "the netnative reserve passes at exactly 320 KiB")
    check(failing(m.budget_checks("t", base, lw, tls, m.FREE_MIN_NETNATIVE - 1, m.FREE_MIN_NETNATIVE)),
          "one byte under the netnative reserve fails")
    check(failing(m.budget_checks("t", base, lw, tls, m.FREE_MIN_NETNATIVE)),
          "the V1 floor still binds an image that does not ask for the reserve")
    gc = base[S]["__GcHeapEnd"] - base[S]["__GcHeapStart"]
    edge = gc // 2 - 4096
    good = m.budget_checks("t", base, lw, dict(tls, MBEDTLS_SSL_IN_CONTENT_LEN=edge), m.FREE_MIN)
    check(not failing(good), "TLS content exactly filling the GC heap passes")
    mutant("TLS one byte past the GC heap", lambda f: None,
           tls_v=dict(tls, MBEDTLS_SSL_IN_CONTENT_LEN=edge + 1), expect="TLS clients")
    mutant("TLS undefined", lambda f: None, tls_v=dict(tls, MBEDTLS_SSL_OUT_CONTENT_LEN=None),
           expect="record content sizes are defined")
    bad = failing(m.budget_checks("t", facts_of(sample_elf(base_ok=False)), lw, tls, m.FREE_MIN))
    check(any("memp_memory array" in b for b in bad), "a descriptor base off its array fails (%r)" % bad)

    # V1 layout and frozen modules.
    header = pathlib.Path(a.audit).resolve().parents[2] / "firmware/storage/zeniba_layout.h"
    if header.is_file():
        check(not failing(m.layout_checks(m.layout_table(header.read_text()))),
              "the repository's zeniba_layout.h holds the V1 table")
    check(m.V1_LAYOUT["FIRMWARE"] == (0, 2 * 1024 * 1024),
          "the V1 firmware partition is still 2 MiB")
    table = dict(m.V1_LAYOUT)
    check(not failing(m.layout_checks(table)), "the V1 table passes")
    table["PUBLIC"] = (0x300000, 0xC01000)
    check(failing(m.layout_checks(table)), "a public partition one sector larger fails")
    moved = dict(m.V1_LAYOUT)
    moved["PUBLIC"] = (0x301000, 0xC00000)
    check(failing(m.layout_checks(moved)), "a moved volume offset fails")
    short = dict(m.V1_LAYOUT)
    short["FIRMWARE"] = (0, 0x1FF000)
    check(failing(m.layout_checks(short)), "a firmware partition smaller than 2 MiB fails")
    check(failing(m.layout_checks({k: v for k, v in m.V1_LAYOUT.items() if k != "RESERVED"})),
          "a missing partition fails")
    text = "".join("#define ZF_%s_OFFSET 0x%06Xu\n#define ZF_%s_BYTES 0x%06Xu\n" % (n, o, n, s)
                   for n, (o, s) in m.V1_LAYOUT.items())
    check(m.layout_table(text) == m.V1_LAYOUT, "layout_table reads the header defines")
    lines = "\n".join(m.layout_lines(m.V1_LAYOUT))
    check("FIRMWARE" in lines and "0x200000" in lines and "PUBLIC" in lines and "0x300000" in lines,
          "layout_lines reports the 2 MiB firmware partition and the volume offsets")
    # The lists of the real image are N45's; these cases run on empty ones.
    real_lists = (m.FROZEN_ADDED, m.FROZEN_REMOVED)
    m.FROZEN_ADDED = m.FROZEN_REMOVED = ()
    check(not failing(m.frozen_checks(["a.py", "b.py"], ["b.py", "a.py"])), "the same frozen modules pass")
    check(failing(m.frozen_checks(["a.py", "b.py", "c.py"], ["a.py", "b.py"])), "an added frozen module fails")
    check(failing(m.frozen_checks(["a.py"], ["a.py", "b.py"])), "a removed frozen module fails")
    m.FROZEN_ADDED, m.FROZEN_REMOVED = real_lists
    # N45: exactly the modules the native service replaces may be gone.
    gone = list(real_lists[1])
    check(len(gone) >= 5, "the replaced modules are listed")
    check(not failing(m.frozen_checks(["a.py"], ["a.py"] + gone)), "the listed removals pass")
    check(failing(m.frozen_checks(["a.py"], ["a.py"] + gone[:-1] + ["other.py"])), "an unlisted removal fails")
    check(failing(m.frozen_checks(["a.py"], ["a.py"])), "a listed module still frozen fails")

    # N46: each rule's helper passes and a mutant fails its own check.
    nn_names = ["main.py", "zeniba_shell.py"]
    cand_names = nn_names + list(m.FROZEN_REMOVED)
    nn_elf = m.Elf(sample_elf())
    check(not failing(m.module_checks("t", nn_elf, nn_names, cand_names)),
          "the frozen replacement and native builtin checks pass on the sample ELF")
    bad = failing(m.module_checks("t", nn_elf, nn_names + ["zeniba_netapi.py"], cand_names))
    check(len(bad) == 1 and "replaced V1 Python module" in bad[0],
          "a fake frozen table that still contains zeniba_netapi fails (%r)" % bad)
    bad = failing(m.module_checks("t", nn_elf, nn_names, nn_names + list(m.FROZEN_REMOVED[:-1])))
    check(len(bad) == 1 and "candidate freezes every module" in bad[0],
          "a candidate missing a replaced module fails (%r)" % bad)
    e = m.Elf(sample_elf())
    e.symbols.pop("zeniba_wifi_module")
    bad = failing(m.module_checks("t", e, nn_names, cand_names))
    check(len(bad) == 1 and "native module zeniba_wifi" in bad[0],
          "a missing native builtin symbol fails (%r)" % bad)
    e = m.Elf(sample_elf())
    e.symbols.pop("znlg_facade")
    bad = failing(m.module_checks("t", e, nn_names, cand_names))
    check(len(bad) == 1 and "native module zeniba_net" in bad[0],
          "a missing zeniba_net facade symbol fails (%r)" % bad)
    bad = failing(m.module_checks("t", m.Elf(sample_elf(native=False)), nn_names, cand_names))
    check(len(bad) == 4 and all("native module" in b for b in bad),
          "missing native module symbols and strings fail (%r)" % bad)
    suffix = m.Elf(elf32([(".rodata", 1, RODATA, b"xzeniba_net\0")], []))
    check(not m.elf_has_string(suffix, "zeniba_net"),
          "elf_has_string rejects a module name that is only a string suffix")
    check(m.elf_has_string(nn_elf, "zeniba_net"),
          "elf_has_string accepts an exact NUL-terminated module name")

    check(not failing(m.digest_checks(m.V1_UF2_SHA256, "0" * 64)),
          "the V1 digest matches and the native digest differs")
    bad = failing(m.digest_checks("0" * 64, "1" * 64))
    check(len(bad) == 1 and "candidate UF2 digest" in bad[0],
          "a V1 candidate UF2 digest mismatch fails (%r)" % bad)
    bad = failing(m.digest_checks(m.V1_UF2_SHA256, m.V1_UF2_SHA256))
    check(len(bad) == 1 and "netnative UF2 digest" in bad[0],
          "equal candidate and netnative UF2 digests fail (%r)" % bad)

    # N46: input sets and pins come from the image derivation's whole
    # input manifest plus the built ELF evidence; rule B diffs every
    # drvAttrs attribute and checks exact attr-line allow-list entries.
    pin_elf_path = pin_elf(tmp / "pin-elf")
    pin_file = input_manifest(tmp / "pin-inputs")
    extracted = m.extract_pins(pin_elf_path, pin_file)
    check(set(extracted) == set(m.PIN_NAMES)
          and extracted["micropython"][0] == "rev-micropython"
          and extracted["micropython"][1].endswith("-micropython.drv")
          and extracted["micropython"][2].endswith("-micropython-source")
          and extracted["pico-sdk"][3] == "binary_info=2.3.0"
          and extracted["lwip"][3] == "no-embedded-version"
          and extracted["mbedtls"][3] == "banner=3.6.6"
          and extracted["cyw43-driver"][3] == "firmware=JCYW_TEST_FW",
          "extract_pins reads derivation input paths and ELF evidence (%r)" % extracted)
    text = m.format_pins(extracted)
    check(m.parse_pins(text) == extracted,
          "extract_pins -> format_pins -> parse_pins round-trips")
    cand_pin_elf = pin_elf(tmp / "pin-cand",
                           mp_tag="bw-1.29.0-gc-zenibaos-v1-candidate")
    check(m.extract_pins(cand_pin_elf, pin_file) == extracted,
          "the image-specific banner suffix is normalized out of the MicroPython pin")
    mutant = m.extract_pins(pin_elf(tmp / "pin-mut-elf", mbed="3.6.7"), pin_file)
    bad = failing(m.pin_checks(extracted, mutant))
    check(bad == ["pin mbedtls: native and V1 match"],
          "a changed ELF version string changes the extracted manifest and fails that pin (%r)" % bad)
    missing_pins = input_manifest(tmp / "pin-inputs-missing", missing=("lwip",))
    mutant = m.extract_pins(pin_elf_path, missing_pins)
    bad = failing(m.pin_checks(extracted, mutant))
    check(bad == ["pin lwip: native and V1 match"],
          "a netnative input set missing a pinned input fails only that pin (%r)" % bad)

    good_manifest = m.parse_input_manifest(pin_file.read_text())
    check(good_manifest["pins"]["lwip"][0] == "rev-lwip"
          and good_manifest["pins"]["lwip"][1].endswith("-lwip.drv")
          and good_manifest["pins"]["lwip"][2].endswith("-lwip-source")
          and any(p.endswith("-lwip.drv") for p in good_manifest["drvs"]),
          "parse_input_manifest reads reference pins and the full drv set")
    try:
        m.parse_input_manifest("pin lwip rev drv out\n")
        check(False, "parse_input_manifest refuses a manifest without every pin")
    except ValueError:
        check(True, "parse_input_manifest refuses a manifest without every pin")
    try:
        m.parse_input_manifest(pin_file.read_text() + "bogus line\n")
        check(False, "parse_input_manifest refuses an unknown line")
    except ValueError:
        check(True, "parse_input_manifest refuses an unknown line")

    check(not failing(m.input_checks(good_manifest, good_manifest, {})),
          "equal input sets and reference pins pass rule A")
    h32 = "a" * 32
    allowed_drv = f"/nix/store/{h32}-netnative-n45-runtime.drv"
    allowed_dir = tmp / "pin-inputs-allow"
    allowed_dir.mkdir(parents=True, exist_ok=True)
    allowed_src = allowed_dir / ("a" * 32 + "-lwip-dns-flush.patch")
    allowed_src.write_bytes(b"diff --git a/x b/x\n")
    allowed_src_sha = m.hash_file_sha256(allowed_src)
    input_allow_text = json.dumps({"inputs": [
        {"kind": "derivation", "name": "netnative-n45-runtime.drv",
         "ref": "runtime",
         "reason": "N45: native runtime source directory (production service and net leaves)"},
        {"kind": "source", "name": "lwip-dns-flush.patch",
         "sha256": allowed_src_sha,
         "repo_file": "experiment/netnative/patches/lwip-dns-flush.patch",
         "reason": "N23: byte-identical copy of experiment/netnative/patches/lwip-dns-flush.patch"},
    ]})
    input_allow = m.parse_input_allow(input_allow_text)
    allow_file = input_manifest(tmp / "pin-inputs-allow",
                                extra_drvs=(allowed_drv,), extra_srcs=(allowed_src,),
                                extra_refs=(("runtime", allowed_drv),))
    allow_manifest = m.parse_input_manifest(allow_file.read_text())
    check(not failing(m.input_checks(allow_manifest, good_manifest, input_allow)),
          "content-pinned source and exact-reference derivation pass rule A")
    bad_src_dir = tmp / "pin-inputs-bad-content"
    bad_src_dir.mkdir(parents=True, exist_ok=True)
    bad_src = bad_src_dir / ("b" * 32 + "-lwip-dns-flush.patch")
    bad_src.write_bytes(b"different patch bytes\n")
    bad_src_manifest = m.parse_input_manifest(
        input_manifest(tmp / "pin-inputs-bad-content", extra_srcs=(bad_src,)).read_text())
    bad = failing(m.input_checks(bad_src_manifest, good_manifest, input_allow))
    check(bad == ["input lwip-dns-flush.patch: allow-listed source content SHA-256 matches"],
          "a same-named source with different content fails only the content-hash rule (%r)" % bad)
    bad_ref = f"/nix/store/{'e' * 32}-netnative-n45-runtime.drv"
    bad_ref_manifest = m.parse_input_manifest(
        input_manifest(tmp / "pin-inputs-bad-ref", extra_drvs=(bad_ref,),
                       extra_refs=(("runtime", allowed_drv),)).read_text())
    bad = failing(m.input_checks(bad_ref_manifest, good_manifest, input_allow))
    check(bad == ["input netnative-n45-runtime.drv: allow-listed derivation is the repo-built reference drvPath"],
          "a same-named derivation not at the reference drvPath fails only the derived-ref rule (%r)" % bad)
    check(all(k in input_allow_text for k in
              ("repo_file", "sha256", "experiment/netnative/patches/lwip-dns-flush.patch")),
          "source allow entries record the repo file and SHA-256")
    other_drv = f"/nix/store/{'b' * 32}-lwip-alt-source.drv"
    extra_file = input_manifest(tmp / "pin-inputs-extra", extra_drvs=(other_drv,))
    extra_manifest = m.parse_input_manifest(extra_file.read_text())
    bad = failing(m.input_checks(extra_manifest, good_manifest, input_allow))
    check(bad == ["input lwip-alt-source.drv: netnative-only input is allow-listed"],
          "a netnative-only different lwIP input fails only the input allow-list (%r)" % bad)
    patch_path = f"/nix/store/{'c' * 32}-evil-extra.patch"
    extra_patch = m.parse_input_manifest(
        input_manifest(tmp / "pin-inputs-extra-patch", extra_srcs=(patch_path,)).read_text())
    bad = failing(m.input_checks(extra_patch, good_manifest, input_allow))
    check(bad == ["input evil-extra.patch: netnative-only input is allow-listed"],
          "a netnative-only patch input fails only the input allow-list (%r)" % bad)
    missing_file = input_manifest(tmp / "pin-inputs-net-missing", missing=("lwip",))
    missing_manifest = m.parse_input_manifest(missing_file.read_text())
    bad = failing(m.input_checks(missing_manifest, good_manifest, input_allow))
    check(bad == ["input pin lwip: exact reference drvPath/outPath is present in both images",
                  "inputs present only in V1 are not pinned dependencies"],
          "a reference pin missing from netnative fails its input pin and V1-only rules (%r)" % bad)
    lwip_drv = good_manifest["pins"]["lwip"][1]
    cand_only = m.parse_input_manifest(
        input_manifest(tmp / "pin-inputs-cand-only", missing=("lwip",)).read_text())
    # Swap sides: cand_only lacks the lwip pin input, so its input is
    # V1-only and must fail the candidate-only pinned-dependency rule.
    bad = failing(m.input_checks(cand_only, good_manifest, input_allow))
    check(len(bad) == 2 and "input pin lwip" in bad[0]
          and bad[1] == "inputs present only in V1 are not pinned dependencies",
          "a pinned dependency missing from netnative also fails the V1-only input rule (%r)" % bad)
    benign_cand_only = f"/nix/store/{'d' * 32}-benign-launcher.drv"
    cand_extra = m.parse_input_manifest(
        input_manifest(tmp / "pin-inputs-cand-extra", extra_drvs=(benign_cand_only,)).read_text())
    check(not failing(m.input_checks(good_manifest, cand_extra, input_allow)),
          "a V1-only non-pinned input is reported but does not fail")
    ilines = "\n".join(m.input_lines(allow_manifest, good_manifest, input_allow))
    check("derivation input sets" in ilines and "drv " in ilines and "src " in ilines
          and allowed_drv in ilines and "netnative-only inputs" in ilines
          and "N45: native runtime source directory" in ilines
          and allowed_src_sha in ilines,
          "input_lines records full sorted input sets, content hashes and allow-list reasons")
    check("NOT ALLOW-LISTED" in "\n".join(m.input_lines(extra_manifest, good_manifest, input_allow)),
          "input_lines marks a netnative-only input without an allow-list reason")
    for label, bad_input_allow in (
        ("source without sha256", {"inputs": [{"kind": "source", "name": "p.patch",
         "repo_file": "r.patch", "reason": "copy of r.patch"}]}),
        ("source reason without repo file", {"inputs": [{"kind": "source", "name": "p.patch",
         "sha256": "0" * 64, "repo_file": "r.patch", "reason": "no path here"}]}),
        ("derivation without ref", {"inputs": [{"kind": "derivation", "name": "x.drv",
         "reason": "r"}]}),
        ("duplicate input allow name", {"inputs": [
            {"kind": "derivation", "name": "x.drv", "ref": "a", "reason": "r"},
            {"kind": "derivation", "name": "x.drv", "ref": "b", "reason": "r"}]}),
    ):
        try:
            m.parse_input_allow(json.dumps(bad_input_allow))
            check(False, "parse_input_allow refuses %s" % label)
        except ValueError:
            check(True, "parse_input_allow refuses %s" % label)
    try:
        m.parse_input_manifest(pin_file.read_text() + "ref onlytwo\n")
        check(False, "parse_input_manifest refuses a malformed ref line")
    except ValueError:
        check(True, "parse_input_manifest refuses a malformed ref line")

    pins = {n: ("rev-" + n, "/nix/store/" + n + ".drv", "/nix/store/" + n, "elf-" + n)
            for n in m.PIN_NAMES}
    check(not failing(m.pin_checks(pins, dict(pins))),
          "the SDK and dependency pins pass when both images match")
    badpins = dict(pins)
    badpins["lwip"] = ("other-rev", pins["lwip"][1], pins["lwip"][2], pins["lwip"][3])
    bad = failing(m.pin_checks(pins, badpins))
    check(len(bad) == 1 and "pin lwip" in bad[0], "a changed lwIP pin fails (%r)" % bad)
    badpins = dict(pins)
    badpins.pop("cyw43-driver")
    bad = failing(m.pin_checks(pins, badpins))
    check(len(bad) == 1 and "pin cyw43-driver" in bad[0], "a missing pin fails (%r)" % bad)
    badpins = dict(pins)
    badpins["lwip"] = (pins["lwip"][0], "missing", "-", pins["lwip"][3])
    bad = failing(m.pin_checks(pins, badpins))
    check(len(bad) == 1 and "pin lwip" in bad[0], "a missing input derivation fails that pin (%r)" % bad)
    text = "".join("%s %s %s %s %s\n" % ((n,) + pins[n]) for n in m.PIN_NAMES)
    check(m.parse_pins(text) == pins, "parse_pins reads the pin manifest")
    check("input-pins" not in m.pin_lines(pins)[0],
          "the pin report names derivation inputs, not the shared source tree")
    try:
        m.parse_pins("lwip onlytwo\n")
        check(False, "parse_pins refuses a malformed line")
    except ValueError:
        check(True, "parse_pins refuses a malformed line")
    try:
        m.parse_pins(text + text)
        check(False, "parse_pins refuses a duplicate pin")
    except ValueError:
        check(True, "parse_pins refuses a duplicate pin")
    lines = "\n".join(m.pin_lines(pins))
    check(all(n in lines and all(v in lines for v in pins[n]) for n in m.PIN_NAMES),
          "pin_lines reports every pin revision, input derivation, input path and ELF evidence")

    # Rule B: every drvAttrs attribute (strings, lists, numbers, booleans,
    # nested sets) is diffed in both directions; every added or removed
    # line must match an exact (attr, line) allow-list entry. Store-path
    # hashes are normalized narrowly before diffing and lookup.
    check(m.normalize_store_hashes(
        "x /nix/store/" + "a" * 32 + "-foo/y z") == "x /nix/store/HASH-foo/y z",
        "normalize_store_hashes replaces only the 32-character hash segment")
    check(m.attr_lines("a\nb\n") == ["a", "b"],
          "attr_lines splits string attributes into lines")
    check(m.attr_lines(["x", {"b": 1, "a": True}, 3])
          == ['"x"', '{"a":true,"b":1}', "3"],
          "attr_lines serializes list elements one per line and nested values as JSON")
    check(m.attr_lines(False) == ["false"] and m.attr_lines(None) == ["null"],
          "attr_lines serializes booleans and null as JSON lines")
    all_types = ('{"s":"a","l":["x",2],"i":3,"b":true,"n":null,'
                 '"d":{"k":"v"}}')
    check(m.parse_drv_attrs(all_types)["d"] == {"k": "v"}
          and m.parse_drv_attrs(all_types)["l"] == ["x", 2],
          "parse_drv_attrs reads strings, lists, numbers, booleans, null and sets")
    try:
        m.parse_drv_attrs('["not", "an", "object"]')
        check(False, "parse_drv_attrs refuses a non-object")
    except ValueError:
        check(True, "parse_drv_attrs refuses a non-object")

    allow_text = ('{"entries":[{"attr":"postUnpack","reason":"test block",'
                  '"lines":["one",{"line":"two","count":2}]}]}')
    parsed_allow = m.parse_allow_list(allow_text)
    check(parsed_allow == {("postUnpack", "one"): ("test block", 1),
                           ("postUnpack", "two"): ("test block", 2)},
          "parse_allow_list reads exact grouped attr-line entries with reasons and counts")
    for label, bad_json in (
        ("no entries list", '{"other":[]}'),
        ("empty reason", '{"entries":[{"attr":"a","reason":" ","lines":["x"]}]}'),
        ("multiline reason", '{"entries":[{"attr":"a","reason":"x\ny","lines":["x"]}]}'),
        ("no lines", '{"entries":[{"attr":"a","reason":"r","lines":[]}]}'),
        ("multiline line", '{"entries":[{"attr":"a","reason":"r","lines":["x\ny"]}]}'),
        ("zero count", '{"entries":[{"attr":"a","reason":"r",'
                       '"lines":[{"line":"x","count":0}]}]}'),
        ("boolean count", '{"entries":[{"attr":"a","reason":"r",'
                           '"lines":[{"line":"x","count":true}]}]}'),
        ("duplicate key", '{"entries":[{"attr":"a","reason":"r","lines":["x"]},'
                          '{"attr":"a","reason":"r2","lines":["x"]}]}'),
    ):
        try:
            m.parse_allow_list(bad_json)
            check(False, "parse_allow_list refuses %s" % label)
        except ValueError:
            check(True, "parse_allow_list refuses %s" % label)

    # A passing all-attribute diff: added and removed lines, a list-valued
    # attribute change, booleans, a missing attribute and a path difference
    # that normalization makes equal.
    cand_attrs = {
        "name": "cand",
        "disable": True,
        "cmakeFlags": ["-DONE=1"],
        "postUnpack": "mp=micropython\necho base\npatch modlwip\n",
        "installPhase": "install /nix/store/" + "a" * 32 + "-runtime/lib.a $out/lib.a\n",
    }
    good_nn = {
        "name": "nn",
        "disable": False,
        "cmakeFlags": ["-DONE=1", "-DTWO=2"],
        "postUnpack": "mp=micropython\necho base\nadded line\n",
        "installPhase": "install /nix/store/" + "b" * 32 + "-runtime/lib.a $out/lib.a\n",
        "postPatch": ["echo list added"],
    }
    allowed_lines = {
        ("name", "cand"), ("name", "nn"),
        ("disable", "true"), ("disable", "false"),
        ("cmakeFlags", '"-DTWO=2"'),
        ("postUnpack", "added line"), ("postUnpack", "patch modlwip"),
        ("postPatch", '"echo list added"'),
    }
    allow = {(attr, line): "reviewed:%s" % attr for attr, line in allowed_lines}
    entries, summaries = m.attr_diff_entries(good_nn, cand_attrs, allow)
    check(not failing(m.attr_checks(entries)),
          "all allow-listed added/removed lines pass rule B")
    check(any(e["attr"] == "postUnpack" and e["side"] == "added"
              and e["line"] == "added line" and e["allowed"] for e in entries)
          and any(e["attr"] == "postUnpack" and e["side"] == "removed"
                  and e["line"] == "patch modlwip" and e["allowed"] for e in entries)
          and any(e["attr"] == "cmakeFlags" and e["side"] == "added"
                  and e["line"] == '"-DTWO=2"' and e["allowed"] for e in entries)
          and any(e["attr"] == "postPatch" and e["side"] == "added"
                  and e["line"] == '"echo list added"' and e["allowed"] for e in entries),
          "attr_diff_entries sees added and removed lines in string and list attrs")
    check(any(s["attr"] == "installPhase" and s["added"] == 0 and s["removed"] == 0
              for s in summaries),
          "store-path hash normalization makes a hash-only path difference equal")
    diff_text = "\n".join(m.attr_diff_lines(entries, summaries))
    check("every drvAttrs attribute" in diff_text
          and "/nix/store/HASH- only" in diff_text
          and "attr postUnpack: added 1 (allowed 1), removed 1 (allowed 1)" in diff_text
          and "attr cmakeFlags: added 1 (allowed 1), removed 0 (allowed 0)" in diff_text
          and "+ added line  [allowed: reviewed:postUnpack]" in diff_text
          and "- patch modlwip  [allowed: reviewed:postUnpack]" in diff_text,
          "attr_diff_lines reports normalization, per-attribute allowed counts and lines")

    # Exact matching, not regex or substring, and attribute name is part of
    # the key.
    regex_allow = m.parse_allow_list(
        '{"entries":[{"attr":"postPatch","reason":"literal only","lines":[".*"]}]}')
    regex_entries, _ = m.attr_diff_entries(
        {"postPatch": "sed -i 's|a|b|' $mp/ports/rp2/main.c"}, {}, regex_allow)
    bad = failing(m.attr_checks(regex_entries))
    check(bad == ["netnative: added line in postPatch is allow-listed"],
          "the allow-list is exact, not regex or substring (%r)" % bad)
    same_attr_entries, _ = m.attr_diff_entries(
        {"postPatch": "added line"}, {},
        {("postPatch", "added line"): "reason"})
    check(not failing(m.attr_checks(same_attr_entries)),
          "an allow-list entry matches its exact attribute and line")
    wrong_attr_entries, _ = m.attr_diff_entries(
        {"postUnpack": "added line"}, {},
        {("postPatch", "added line"): "reason"})
    check(failing(m.attr_checks(wrong_attr_entries))
          == ["netnative: added line in postUnpack is allow-listed"],
          "an allow-list entry does not match the same line in another attribute")

    # List-valued flags attr adds one line and fails only the added-line rule.
    list_entries, _ = m.attr_diff_entries(
        {"cmakeFlags": ["-DONE=1", "-DZENIBA_N46_UNLISTED=ON"]},
        {"cmakeFlags": ["-DONE=1"]}, {})
    check([e["line"] for e in list_entries] == ['"-DZENIBA_N46_UNLISTED=ON"']
          and failing(m.attr_checks(list_entries))
          == ["netnative: added line in cmakeFlags is allow-listed"],
          "a list-valued flags attr added line fails only rule B (%r)"
          % failing(m.attr_checks(list_entries)))

    # An added $mp/... alias line is not resolved or excused; it must be on
    # the exact allow-list like every other added line.
    alias_entries, _ = m.attr_diff_entries(
        {"postPatch": "sed -i 's|foo|bar|' $mp/ports/rp2/main.c"}, {}, {})
    check(failing(m.attr_checks(alias_entries))
          == ["netnative: added line in postPatch is allow-listed"],
          "an added $mp/... edit line fails the exact added-line rule")
    check(any(e["line"] == "sed -i 's|foo|bar|' $mp/ports/rp2/main.c"
              and not e["allowed"] for e in alias_entries),
          "the alias line is present in the diff entries")

    # Removed lines (including an inherited patch block) are diffed and
    # reported; multiple unlisted removed lines in one attr/side aggregate
    # to one failure while the report lists every removed line.
    rem_cand = {
        "postUnpack": "keep\n# block\npatch -d $mp -p1 modlwip-nonblocking-send.patch\nfi\nkeep2\n"}
    rem_nn = {"postUnpack": "keep\nkeep2\n"}
    rem_entries, rem_summaries = m.attr_diff_entries(rem_nn, rem_cand, {})
    check([e["line"] for e in rem_entries]
          == ["# block", "patch -d $mp -p1 modlwip-nonblocking-send.patch", "fi"]
          and all(e["side"] == "removed" for e in rem_entries),
          "attr_diff_entries sees removed V1 lines")
    bad = failing(m.attr_checks(rem_entries))
    check(bad == ["netnative: removed V1 line in postUnpack is allow-listed"],
          "unlisted removed lines fail one removed-line rule (%r)" % bad)
    rem_text = "\n".join(m.attr_diff_lines(rem_entries, rem_summaries))
    check("- # block  [NOT ALLOW-LISTED]" in rem_text
          and "attr postUnpack: added 0 (allowed 0), removed 3 (allowed 0)" in rem_text,
          "attr_diff_lines emits every removed line and allowed-removed count")
    allowed_rem = {("postUnpack", line): "reviewed removal" for line in
                   ("# block", "patch -d $mp -p1 modlwip-nonblocking-send.patch", "fi")}
    rem_ok_entries, _ = m.attr_diff_entries(rem_nn, rem_cand, allowed_rem)
    check(not failing(m.attr_checks(rem_ok_entries)),
          "a reviewed removed-line allow-list entry passes rule B")
    modified_allow = {("postUnpack", "added line"): "reason"}
    mod_entries, _ = m.attr_diff_entries(
        {"postUnpack": "added line --extra"}, {}, modified_allow)
    check(failing(m.attr_checks(mod_entries))
          == ["netnative: added line in postUnpack is allow-listed"],
          "a changed allow-listed line is no longer exact (%r)"
          % failing(m.attr_checks(mod_entries)))

    # Rule B is count-aware (multiset): one allowed occurrence accepts one
    # copy, a second copy fails, and an explicit count of two accepts two.
    dup_entries, _ = m.attr_diff_entries(
        {"postUnpack": "one\none\n"}, {}, {("postUnpack", "one"): ("reason", 1)})
    check([e["allowed"] for e in dup_entries] == [True, False]
          and dup_entries[1]["over_count"]
          and failing(m.attr_checks(dup_entries))
          == ["netnative: added line in postUnpack is allow-listed"],
          "a duplicated allowed line fails rule B as a multiset")
    dup_text = "\n".join(m.attr_diff_lines(dup_entries, []))
    check("NOT ALLOW-LISTED: exceeds allow-list count" in dup_text,
          "attr_diff_lines marks a duplicated allowed line as over count")
    two_entries, _ = m.attr_diff_entries(
        {"postUnpack": "one\none\n"}, {}, {("postUnpack", "one"): ("reason", 2)})
    check(not failing(m.attr_checks(two_entries)),
          "an explicit allow-list count of two accepts two occurrences")
    _, _, empty_results = m.drv_attr_checks({}, {"postUnpack": "x"}, {})
    check(failing(empty_results)
          == ["the image drvAttrs manifests are non-empty"],
          "an empty drvAttrs manifest fails instead of skipping rule B")

    # The report lines carry the deltas, native floor margin and net summary.
    lines = m.budget_lines(base, base, cfg, cfg, m.FREE_MIN, m.FREE_MIN + 8, 1000, 992)
    text = "\n".join(lines)
    check("firmware use" in text and "delta +8" in text and "delta -8" in text,
          "budget_lines reports the partition deltas")
    check(any(l.startswith("TCP_SEG") and "16 x 32 = 515" in l for l in lines), "budget_lines lists pools")
    check("native floor margin" in text and str(m.FREE_MIN - m.FREE_MIN_NETNATIVE) in text,
          "budget_lines reports the margin above the native floor")
    check(text.count("native floor margin") == 1,
          "budget_lines reports the native floor margin once")
    check("net flash cost: 8 bytes more used (+8)" in text,
          "budget_lines states the net flash cost versus V1")
    check("SRAM GC heap delta: +0 bytes" in text and "frozen module delta: +0 modules" in text,
          "budget_lines states the GC heap and frozen module deltas")

    full_tests(m, tmp)
    ctf_tests(m)
    parse_arena_tests(m)

    if failures:
        print("%d check(s) failed" % len(failures), file=sys.stderr)
        return 1
    print("netnative audit tests: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
