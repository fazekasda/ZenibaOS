#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact audit for the netnative experiment image (tasks N03, N06, N46).

The netnative image is the V1 candidate with its board and version
identity strings renamed to "netnative". The audit proves the rename
against the candidate it derives from, without rewriting either image
(N03):

  * identity: picotool names the netnative version string in the UF2
    and no V1 string; the netnative ELF carries the netnative board
    name and not the candidate's, and the candidate keeps its own;
  * layout: experiment/storage/layout.py accepts both images' ELF and
    UF2 pairs against the V1 flash layout;
  * V1 digest stability: the candidate UF2 digests to the value the
    current-build table of docs/v1-qualification.md records, and the
    netnative UF2 digest differs from it.

It also reports the budget of both images and the netnative deltas
(N06):

  * lwIP: every memp pool's element size and count, read from the pool
    descriptors in the ELF, and the lwIP heap (ram_heap); the lwipopts
    values from the image's source tree, cross-checked against the ELF
    where the ELF holds them (MEM_SIZE, MEMP_NUM_TCP_SEG,
    MEMP_NUM_UDP_PCB);
    the macros the headers take from the MicroPython configuration
    (TARGET_MACROS) are pinned with the source lines that set them and
    checked against ELF symbols, and a live #if or #elif that names an
    undefined macro fails the audit instead of choosing a branch;
  * TLS: the mbedTLS record content sizes from the source tree and the
    record content two TLS clients need;
  * static SRAM per section, the SRAM GC heap and stack boundaries from
    the linker symbols, and where the PSRAM GC heap starts;
  * firmware partition use and free space, from layout.py;
  * frozen modules, from mp_frozen_names.

The final module audit (N46) adds:

  * frozen modules read from the built ELF: every replaced V1 Python
    module is absent, the candidate still freezes each of them, and the
    native built-ins zeniba_netsvc, zeniba_wifi, zeniba_wifiscan and the
    zeniba_net facade the worker imports are present as ELF symbols and
    strings;
  * the full sorted input set of each image, from the Nix string context
    of all its derivation attributes (`drvAttrs`: every phase, postUnpack,
    patches, flags, env vars, build inputs, ...) plus the buildRoot
    derivation attributes: each of the five pins must be present in both
    images by the exact reference drvPath/outPath; an allow-listed
    netnative-only source is pinned by the plain SHA-256 of its regular
    file bytes and names its repo file, and an allow-listed input
    derivation must equal its repo-built reference drvPath; any other
    netnative-only input fails, and V1-only inputs are reported (failing
    if one is a pinned dependency);
  * SDK and dependency pins (MicroPython, pico-sdk, lwIP, Mbed TLS and
    cyw43-driver) matched to the reference pins, recording each revision,
    input derivation and source store path; the version identifiers each
    built ELF embeds (MicroPython banner/upstream version, Pico SDK
    binary info, Mbed TLS version, cyw43 firmware ID) are kept as
    additional evidence, compared and reported;
  * every attribute of the two images' `drvAttrs` (all strings, lists,
    numbers, booleans and nested sets) is serialized and diffed per
    attribute, reporting the lines added in netnative and removed from V1;
    every added or removed line must match an exact (attribute, line)
    allow-list entry in `audit_allow.json` with a reason and a count; the
    lookup is a multiset, so a line may appear only as many times as the
    allow-list says. Store-path hashes are normalized only by replacing
    `/nix/store/<hash>-` with `/nix/store/HASH-`; any unlisted change fails
    whatever it touches, so list-valued hooks/flags, `$mp`-style aliases,
    removals and any other edit are caught regardless of shell form;
  * the V1 384 KiB floor and the netnative-only 320 KiB reserve at their
    exact boundaries, the flash layout and volume offsets unchanged, and
    the margin above the netnative reserve;
  * the V1 candidate UF2 digest pinned to docs/v1-qualification.md;
  * the net flash cost or savings, GC heap delta and frozen module delta
    against V1.

The budget checks fail when static SRAM runs into the GC heap, the GC
heap into the stacks or the stacks out of SRAM; when an lwIP pool or
the lwIP heap is not in .bss; when two TLS clients' record content does
not fit the SRAM GC heap; when the firmware partition keeps less
than FREE_MIN (or FREE_MIN_NETNATIVE for the netnative image) bytes;
when a header value disagrees with the ELF; when zeniba_layout.h holds
another partition table than V1_LAYOUT; when the netnative frozen
modules differ from the candidate's other than by FROZEN_ADDED and
FROZEN_REMOVED; when a native built-in or facade is missing; when an
SDK or dependency input pin differs from V1; when a netnative-only input
is not allow-listed, or an allow-listed source content hash or reference
derivation drvPath mismatches; when an empty drvAttrs manifest is given;
when an added or removed drvAttrs line is not on the exact attribute-line
allow-list or exceeds its allowed count.

The full-image audit (N81) runs with `--full`, against the N45 image, the
V1 candidate and the full-feature image (`tufty2350-netnative-full`, which
links the HTTP server, WebSocket server, mDNS publish and browse, and the
portal binding). It checks the flash layout and the V1 digest, the identity
strings, that each feature's entry symbol is linked, that no radio, AP or
portal DNS entry point is linked, that no strong symbol is undefined, that the
frozen set is the N45 set (so no replacement Python glue is frozen), and the
static SRAM per feature from the link map. Its measurements are pinned in
FULL_PINS, each feature's static SRAM included. Any change
fails until the table is updated. The reserve verdict of the full image
against FREE_MIN_NETNATIVE is pinned too: the full image is below it, a known
gap that a separate budget change must settle. The 320 KiB reserve itself is
not changed by N81.

The CTF image audit (CTF11) runs with `--ctf`, against the N45 image, the V1
candidate and the HTTP subset image (`tufty2350-ctf`, which links the HTTP
server and its lwIP transport). It keeps CTF_FREE_MIN, 384 KiB, free. It checks the flash layout, the V1 digest and
the image's own version string and board name, that the server, the
transport that feeds it and the radio binding are linked, and that no
WebSocket, mDNS, portal, discovery or WLAN alias symbol is. lwIP's pools must
be those of ctf/znet_ctf_lwip.h (`--lwip-options`). The access point is the
subject of ctf/ap.py.
The frozen set must be the N45 set without CTF_UNFROZEN, and the HTTP session
table must be in .bss (CTF20). Firmware use, free space, static SRAM, the GC heap
and the static SRAM of the server and the transport are pinned in CTF_PINS. The
distance to FREE_MIN_NETNATIVE is worked out from the image: a shortfall fails
unless CTF_SHORT states exactly that many bytes.

Writes report.txt, budget.txt and picotool.txt to --out. Exits 1 on
any failed check. The runtime library and the Arm/soft-float ABI belong
to the abiCheck target, not this audit.
"""

import argparse
import difflib
import hashlib
import json
import pathlib
import re
import struct
import subprocess
import sys

# The current-build table of docs/v1-qualification.md records this UF2
# digest for the V1 candidate. The frozen sources must keep building it.
V1_UF2_SHA256 = "1c0fd4b2cbb9dfd0fb51629967dad94fb3934c5be762c392d9f31cbcc6061695"
# The current CTF image, of 31 December 2026: the first one with the file system
# lock, the change to the two formats and the scan refusal of the native image. The
# build for 40C3 was 42460fca61a1ab1d380f10dc8f20f4ac0b2a1c26a3f3615bae1abca5ba119cdc.
# A change of the image needs its new digest here and in docs/ctf-network.md.
CTF_UF2_SHA256 = "94d08e39c190deeef61cae424056ca42d62335cf90cd91e5ef894ecd6da556ec"
V1_BOARD = b"Pimoroni Tufty 2350 (ZenibaOS V1 candidate)"
NN_BOARD = b"Pimoroni Tufty 2350 (ZenibaOS netnative)"
V1_VERSION = "bw-1.29.0-gc-zenibaos-v1-candidate"
NN_VERSION = "bw-1.29.0-gc-zenibaos-netnative"
# The rename shrinks the board and version strings. The image may be at
# most that much smaller, and never larger.
SIZE_DELTA_MAX = 24

# The V1 partition table (docs/storage-layout.md), as offset and size in
# bytes. A change to firmware/storage/zeniba_layout.h fails the audit.
V1_LAYOUT = {
    "FIRMWARE": (0x000000, 0x200000),
    "RECOVERY": (0x200000, 0x100000),
    "PUBLIC": (0x300000, 0xC00000),
    "PRIVATE": (0xF00000, 0x0FE000),
    "RESERVED": (0xFFE000, 0x002000),
}
# The free floor of the firmware partition (docs/size-budget.md and the
# Flash row of docs/network-design.md).
FREE_MIN = 384 * 1024
# The reserve of the netnative image alone (N45). The Flash row of
# docs/network-design.md asks to try the 384 KiB floor first and, if the
# measured image cannot keep it, to set a separately justified reserve for
# this image only. The wired image keeps 338,244 bytes free after the V1
# Python service, its lab drivers and its C module are gone, 77,532 bytes less
# than the candidate (free 415,776). 320 KiB is 64 KiB under the V1 floor. It
# is not the tightest round figure: 330 KiB would still pass but leave 324
# bytes, no room for any later row. 320 KiB leaves 10,564 bytes (3.2%), so
# each later row that adds code must free what it adds or ask for a new
# decision. The partition table and volume offsets stay the V1 ones (the
# layout check) and the V1 candidate and every other image keep FREE_MIN.
FREE_MIN_NETNATIVE = 320 * 1024
# RP2350 SRAM: 512 KiB striped plus the two 4 KiB scratch banks.
SRAM_START = 0x20000000
SRAM_END = 0x20082000
# Sections that hold static SRAM.
RAM_SECTIONS = (".ram_vector_table", ".uninitialized_data", ".data", ".bss")
# Frozen modules the netnative image may add to or remove from the
# candidate's. Rows that freeze or drop a module update these.
FROZEN_ADDED = ()
FROZEN_REMOVED = (
    "zeniba_net.py", "zeniba_net_device.py", "zeniba_netapi.py", "zeniba_wifi.py", "zeniba_wifiscan.py",
    "zeniba_p08.py", "zeniba_s02.py", "zeniba_net_cases.py", "zeniba_net_experiment.py",
    # K02: bench modules that no shipped path imports.
    "zeniba_experiment.py", "zeniba_p05.py", "zeniba_p08_apps.py", "zeniba_p08_trace.py",
)
# Native replacements the built ELF must carry. Each name is a module the
# image's frozen Python imports or injects: the module object symbols and
# the NUL-terminated name in .rodata must be present. zeniba_net is the
# facade the worker imports; the handover installs znlg_facade() under it.
NATIVE_MODULES = {
    "zeniba_netsvc": ("zeniba_netsvc_module",),
    "zeniba_wifi": ("zeniba_wifi_module",),
    "zeniba_wifiscan": ("zeniba_wifiscan_module",),
    "zeniba_net": ("znlg_facade", "znh_service_started"),
}
# SDK and dependency pins reported and compared between the native image
# and V1. The pin values come from each image derivation's own input
# graph (the Nix manifest written at eval time), never from a shared
# passthru or from the shared image source tree. The built ELF identifiers
# are kept as additional evidence.
PIN_NAMES = ("micropython", "pico-sdk", "lwip", "mbedtls", "cyw43-driver")

# The input allow-list lives in audit_allow.json under "inputs": sources
# that may appear only in the netnative input set are pinned by their
# regular-file SHA-256 and record their repo file; allow-listed input
# derivations are matched by store name and must equal the repo-built
# reference drvPath recorded in the image input manifest. Any other new
# input fails: a second lwIP or mbedTLS source, a fetcher, or a patch file.

# Two existing TLS clients must still fit (docs/network-design.md, TLS
# and VM row).
TLS_CLIENTS = 2

# The configuration headers below the micropython directory of the image
# source, in include order. The preprocessor follows only includes among
# these.
LWIP_HEADERS = ("ports/rp2/lwip_inc/lwipopts.h", "extmod/lwip-include/lwipopts_common.h")
TLS_HEADERS = ("ports/rp2/mbedtls/mbedtls_config_port.h", "extmod/mbedtls/mbedtls_config_common.h")
# Macros the lwIP and mbedTLS headers test but take from the MicroPython
# configuration, which needs the generated build headers to preprocess.
# Each value is pinned here with the source lines that set it, which must
# still hold, and a symbol pattern the ELF must contain exactly when the
# value is 1.
TARGET_MACROS = {
    # mpconfigport.h sets it to MICROPY_PY_LWIP; the board turns lwIP on.
    "MICROPY_PY_NETWORK_PPP_LWIP": (1, (
        ("micropython/ports/rp2/mpconfigport.h",
         r"^#define MICROPY_PY_NETWORK_PPP_LWIP\s+\(MICROPY_PY_LWIP\)"),
        ("tufty2350/board/mpconfigboard.cmake", r"^set\(MICROPY_PY_LWIP ON\)"),
    ), r"memp_PPP_PCB$"),
    # mpconfig.h: MICROPY_SSL_MBEDTLS and the extra-features ROM level,
    # both set by the rp2 port.
    "MICROPY_PY_SSL_DTLS": (1, (
        ("micropython/py/mpconfig.h", r"^#define MICROPY_PY_SSL_DTLS \(MICROPY_SSL_MBEDTLS && "
         r"MICROPY_CONFIG_ROM_LEVEL_AT_LEAST_EXTRA_FEATURES\)"),
        ("micropython/ports/rp2/mpconfigport.h", r"^#define MICROPY_SSL_MBEDTLS\s+\(1\)"),
        ("micropython/ports/rp2/mpconfigport.h",
         r"^#define MICROPY_CONFIG_ROM_LEVEL\s+\(MICROPY_CONFIG_ROM_LEVEL_EXTRA_FEATURES\)"),
    ), r"mbedtls_ssl_(cookie|dtls_replay)_"),
}
LWIP_REPORT = ("MEM_SIZE", "MEM_ALIGNMENT", "TCP_MSS", "TCP_WND", "TCP_SND_BUF",
               "MEMP_NUM_TCP_SEG", "MEMP_NUM_UDP_PCB", "TCP_LISTEN_BACKLOG", "LWIP_IPV4",
               "LWIP_IPV6", "LWIP_DHCP", "LWIP_DNS", "LWIP_MDNS_RESPONDER", "LWIP_IGMP",
               "LWIP_RAW", "LWIP_STATS", "NO_SYS", "SO_REUSE")
TLS_REPORT = ("MBEDTLS_SSL_MAX_CONTENT_LEN", "MBEDTLS_SSL_IN_CONTENT_LEN",
              "MBEDTLS_SSL_OUT_CONTENT_LEN")
# The header values the ELF holds: MEMP_NUM_* is the pool's count.
POOL_DEFINES = {"MEMP_NUM_TCP_SEG": "TCP_SEG", "MEMP_NUM_UDP_PCB": "UDP_PCB"}
# lwIP mem.c: ram_heap is MEM_SIZE_ALIGNED + 2 * SIZEOF_STRUCT_MEM +
# MEM_ALIGNMENT - 1 bytes. struct mem is two u16 links and a u8 flag,
# 8 bytes after alignment, while MEM_SIZE stays below 64 KiB.
SIZEOF_STRUCT_MEM = 8

report = []
failures = []
picotool_text = []


def check(ok, label, detail=""):
    line = f"{'ok  ' if ok else 'FAIL'}  {label}"
    if detail:
        line += f"  {detail}"
    print(line)
    report.append(line)
    if not ok:
        failures.append(label)
    return ok


def run(cmd):
    proc = subprocess.run(cmd, capture_output=True, text=True)
    return proc.returncode, proc.stdout + proc.stderr


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---- ELF reading ----

class Elf:
    """The sections and symbols of a little-endian ELF32 file."""

    def __init__(self, blob):
        if blob[:4] != b"\x7fELF" or blob[4] != 1 or blob[5] != 1:
            raise ValueError("not a little-endian ELF32 file")
        self.blob = blob
        shoff, = struct.unpack_from("<I", blob, 0x20)
        shentsize, shnum, shstrndx = struct.unpack_from("<HHH", blob, 0x2E)
        raw = [struct.unpack_from("<10I", blob, shoff + i * shentsize) for i in range(shnum)]
        names = raw[shstrndx]
        self.sections = {}
        for sh in raw:
            name = self._cstr(names[4] + sh[0])
            # name -> (type, addr, offset, size, link)
            self.sections[name] = (sh[1], sh[3], sh[4], sh[5], sh[6])
        self.symbols = {}
        # Strong symbols the file names but does not define (N81). A linked
        # image has none; a weak undefined reference is allowed.
        self.undefined = set()
        for sh in raw:
            if sh[1] != 2:  # SHT_SYMTAB
                continue
            strtab = raw[sh[6]][4]
            for off in range(sh[4], sh[4] + sh[5], 16):
                st_name, value, size, info, _, shndx = struct.unpack_from("<IIIBBH", blob, off)
                if st_name:
                    name = self._cstr(strtab + st_name)
                    self.symbols.setdefault(name, (value, size))
                    if shndx == 0 and (info >> 4) != 2 and name:  # STB_WEAK is 2
                        self.undefined.add(name)

    def _cstr(self, off):
        return self.blob[off:self.blob.index(b"\0", off)].decode()

    def cstring(self, addr, max_len=256):
        """The NUL-terminated string at addr, limited to max_len bytes."""
        out = bytearray()
        for i in range(max_len):
            b = self.read(addr + i, 1)
            if b == b"\0":
                return out.decode()
            out += b
        raise ValueError(f"unterminated string at 0x{addr:08x}")

    def section(self, name):
        """(addr, size) of a section, (0, 0) when absent."""
        s = self.sections.get(name)
        return (s[1], s[3]) if s else (0, 0)

    def read(self, addr, size):
        """size bytes at addr from a section with file contents."""
        for typ, saddr, off, ssize, _ in self.sections.values():
            if typ == 1 and saddr <= addr and addr + size <= saddr + ssize:
                return self.blob[off + addr - saddr:off + addr - saddr + size]
        raise ValueError(f"no file contents at 0x{addr:08x}")


# Thumb "bx lr": the body of an empty function.
RETURN_ONLY = b"\x70\x47"


def returns_at_once(elf, name):
    """True when the named function of the ELF is a bare return."""
    addr, size = elf.symbols.get(name, (0, 0))
    return size == len(RETURN_ONLY) and elf.read(addr & ~1, size) == RETURN_ONLY


def parse_arena_checks(tag, elf):
    """CTF30: core 1 compiles too, so the parser may take no shared arena.
    mp_parse_set_arena() is the arena's only writer. The empty function comes
    with the V1 candidate (HF16), which this image is built on."""
    name = "mp_parse_set_arena"
    return [(returns_at_once(elf, name), f"{tag}: the parser takes no shared arena",
             f"{name} is a bare return")]


def memp_pools(elf):
    """{pool: (element size, count, base)} from the lwIP memp descriptors.

    With LWIP_STATS and MEMP_OVERFLOW_CHECK off, struct memp_desc is
    u16 size, u16 num, u8 *base, struct memp **tab: 12 bytes. The base
    must be the pool's memp_memory_<pool>_base array, which checks the
    struct layout.
    """
    pools = {}
    for name, (addr, size) in elf.symbols.items():
        m = re.fullmatch(r"memp_([A-Z0-9_]+)", name)
        if not m or size != 12:
            continue
        esize, num, base, _ = struct.unpack("<HHII", elf.read(addr, 12))
        pools[m.group(1)] = (esize, num, base)
    return pools


def frozen_modules(elf):
    """The frozen module paths, from mp_frozen_names."""
    addr, size = elf.symbols["mp_frozen_names"]
    return [n.decode() for n in elf.read(addr, size).split(b"\0") if n]


def elf_facts(elf):
    """The budget facts of one image as a plain dict."""
    sym = {n: v for n, v in elf.symbols.items()}
    bss = elf.section(".bss")
    pools = {}
    for name, (esize, num, base) in memp_pools(elf).items():
        arr = sym.get(f"memp_memory_{name}_base", (None, 0))
        pools[name] = {"size": esize, "num": num, "base": base, "array": arr[0],
                       "bytes": arr[1]}
    heap = sym.get("ram_heap", (0, 0))
    return {
        "sections": {s: elf.section(s)[1] for s in RAM_SECTIONS},
        "bss": bss,
        "symbols": {n: sym[n][0] for n in ("__bss_end__", "__HeapLimit", "__GcHeapStart",
                                           "__GcHeapEnd", "__StackLimit", "__StackBottom",
                                           "__StackTop", "__psram_end__") if n in sym},
        "pools": pools,
        "ram_heap": {"addr": heap[0], "bytes": heap[1]},
        "frozen": frozen_modules(elf),
    }


# ---- configuration headers ----

def _strip(text):
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return text.replace("\\\n", " ")


def _eval(expr, defines):
    """The integer value of a preprocessor expression, or None when it
    names a macro that is not defined to a number."""
    expr = re.sub(r"defined\s*\(?\s*(\w+)\s*\)?",
                  lambda m: "1" if m.group(1) in defines else "0", expr)
    for _ in range(16):
        new = re.sub(r"\b([A-Za-z_]\w*)\b",
                     lambda m: f"({defines[m.group(1)]})" if m.group(1) in defines else m.group(1),
                     expr)
        if new == expr:
            break
        expr = new
    expr = re.sub(r"\b(0[xX][0-9a-fA-F]+|\d+)[uUlL]*\b", r"\1", expr)
    if re.search(r"[A-Za-z_]", re.sub(r"0[xX][0-9a-fA-F]+", "", expr)):
        return None
    expr = expr.replace("&&", " and ").replace("||", " or ").replace("/", "//")
    expr = re.sub(r"!(?!=)", " not ", expr)
    if not re.fullmatch(r"[\s0-9a-fA-FxX()+\-*/%<>=!&|^~andortn]*", expr):
        return None
    try:
        return int(eval(expr, {"__builtins__": {}}))  # digits and operators only
    except Exception:
        return None


class Unresolved(ValueError):
    """A live #if or #elif names a macro the headers do not define."""


def preprocess(root, headers, predefined=None):
    """Object-like #define values of headers below root, in order.

    Follows #include only to the headers listed. predefined gives the
    target macros the headers test but do not define (TARGET_MACROS).
    A live #if or a live, not yet taken #elif whose expression still
    names an undefined macro raises Unresolved: the audit never guesses
    a branch. Conditions inside an inactive group, and #elif after a
    taken branch, are not evaluated, as in C.
    """
    defines = dict(predefined or {})
    wanted = {h: root / h for h in headers}

    def cond(path, d, rest):
        v = _eval(rest, defines)
        if v is None:
            raise Unresolved(f"{path.name}: #{d} {rest} names an undefined macro")
        return bool(v)

    def walk(path):
        stack = []  # (outer live, this branch active, a branch taken)
        for line in _strip(path.read_text()).splitlines():
            m = re.match(r"\s*#\s*(\w+)\s*(.*?)\s*$", line)
            if not m:
                continue
            d, rest = m.groups()
            live = all(a for _, a, _ in stack)
            if d in ("if", "ifdef", "ifndef"):
                if not live:
                    v = False
                elif d == "ifdef":
                    v = rest in defines
                elif d == "ifndef":
                    v = rest not in defines
                else:
                    v = cond(path, d, rest)
                stack.append((live, v, v))
            elif d == "elif":
                outer, _, taken = stack.pop()
                v = False if (taken or not outer) else cond(path, d, rest)
                stack.append((outer, v, taken or v))
            elif d == "else":
                outer, _, taken = stack.pop()
                stack.append((outer, outer and not taken, True))
            elif d == "endif":
                stack.pop()
            elif not live:
                continue
            elif d == "define":
                dm = re.match(r"(\w+)(\(?)\s*(.*)$", rest)
                if dm and not dm.group(2):
                    defines[dm.group(1)] = dm.group(3).strip() or "1"
            elif d == "undef":
                defines.pop(rest, None)
            elif d == "include":
                im = re.match(r'"([^"]+)"', rest)
                if im:
                    for h, p in wanted.items():
                        if h.endswith(im.group(1)):
                            walk(p)
        if stack:
            raise ValueError(f"{path}: unterminated conditional")

    walk(wanted[headers[0]])
    return defines


def target_checks(tag, source, elf_symbols):
    """Each TARGET_MACROS value against its source definition and the
    ELF, as (ok, label, detail) triples."""
    out = []
    for name, (value, rules, evidence) in TARGET_MACROS.items():
        for rel, pattern in rules:
            path = source / rel
            text = path.read_text() if path.is_file() else ""
            out.append((re.search(pattern, text, re.M) is not None,
                        f"{tag}: {name} source rule holds in {rel}", pattern))
        hits = sorted(n for n in elf_symbols if re.match(evidence, n))
        out.append((bool(hits) == bool(value),
                    f"{tag}: {name} = {value} agrees with the ELF",
                    f"{len(hits)} symbols match {evidence} ({', '.join(hits[:3])})"))
    return out


def values(defines, names):
    """{name: integer value or None} for the names given."""
    return {n: (_eval(defines[n], defines) if n in defines else None) for n in names}


def layout_table(text):
    """{partition: (offset, bytes)} from zeniba_layout.h."""
    parts = {}
    for name in V1_LAYOUT:
        off = re.search(rf"#define ZF_{name}_OFFSET (0x[0-9A-Fa-f]+)u", text)
        size = re.search(rf"#define ZF_{name}_BYTES (0x[0-9A-Fa-f]+)u", text)
        if off and size:
            parts[name] = (int(off.group(1), 16), int(size.group(1), 16))
    return parts


# ---- final module audit (N46) ----

def frozen_contains(frozen, module):
    """Whether a frozen module table contains module (basename or path)."""
    return any(n == module or n.endswith("/" + module) for n in frozen)


def elf_has_string(elf, value):
    """Whether the exact NUL-terminated value is a string in the ELF's
    .rodata (not a suffix of a longer string)."""
    addr, size = elf.section(".rodata")
    if not size:
        return False
    needle = value.encode() + b"\0"
    data = elf.read(addr, size)
    start = 0
    while True:
        i = data.find(needle, start)
        if i < 0:
            return False
        if i == 0 or data[i - 1] == 0:
            return True
        start = i + 1


def module_checks(tag, elf, nn_frozen, cand_frozen):
    """The frozen replacement and native module checks as (ok, label,
    detail) triples. The frozen names and the native module evidence are
    read from the built ELF."""
    out = []
    still = [m for m in FROZEN_REMOVED if frozen_contains(nn_frozen, m)]
    out.append((not still,
                f"{tag}: every replaced V1 Python module is absent from mp_frozen_names",
                f"still frozen {still}"))
    missing_v1 = [m for m in FROZEN_REMOVED if not frozen_contains(cand_frozen, m)]
    out.append((not missing_v1,
                f"{tag}: the V1 candidate freezes every module the native image replaces",
                f"candidate lacks {missing_v1}"))
    for name, symbols in NATIVE_MODULES.items():
        missing = [s for s in symbols if s not in elf.symbols]
        named = elf_has_string(elf, name)
        out.append((not missing and named,
                    f"{tag}: native module {name} is present in the ELF",
                    f"missing symbols {missing}, name string {'present' if named else 'absent'}"))
    return out


def digest_checks(cand_sha, nn_sha):
    """The V1 rollback digest and distinct native digest as triples."""
    return [
        (cand_sha == V1_UF2_SHA256,
         "candidate UF2 digest matches docs/v1-qualification.md", cand_sha),
        (nn_sha != cand_sha,
         "netnative UF2 digest differs from the V1 digest", nn_sha),
    ]


def ctf_digest_checks(ctf_sha):
    """The recorded digest of the CTF image."""
    return [(ctf_sha == CTF_UF2_SHA256,
             "ctf: the UF2 is the recorded build", ctf_sha)]


def binary_info_string(elf, wanted_id):
    """The binary_info ID_AND_STRING value for wanted_id in the ELF."""
    addr, size = elf.section(".binary_info")
    if not size:
        raise ValueError("ELF has no .binary_info")
    data = elf.read(addr, size)
    found = []
    for off in range(0, size, 4):
        ptr, = struct.unpack_from("<I", data, off)
        try:
            core = elf.read(ptr, 4)
        except ValueError:
            continue
        typ, tag = struct.unpack("<HH", core)
        if typ != 6 or tag != 0x5052:
            continue
        id_, val = struct.unpack("<II", elf.read(ptr + 4, 8))
        if id_ == wanted_id:
            found.append(elf.cstring(val))
    if len(found) != 1:
        raise ValueError(f"binary info id 0x{wanted_id:08x}: found {found}")
    return found[0]


def pin_elf_evidence(elf):
    """The pin identifiers each built ELF actually embeds."""
    blob = elf.blob
    mp = re.search(rb"\d+\.\d+\.\d+; MicroPython ([^\x00 ]+) on [^\x00]+", blob)
    up = re.search(rb"MicroPython-([0-9]+\.[0-9]+\.[0-9]+)-arm", blob)
    if not mp or not up:
        raise ValueError("MicroPython version strings not found in ELF")
    tag = re.sub(r"-zenibaos-(?:v1-candidate|netnative)$", "", mp.group(1).decode())
    mp_ev = f"banner={tag}/upstream={up.group(1).decode()}"
    pico_ev = f"binary_info={binary_info_string(elf, 0x5360b3ab)}"
    mbed = sorted(set(x.decode() for x in
                      re.findall(rb"Mbed TLS ([0-9]+\.[0-9]+\.[0-9]+)\x00", blob)))
    if len(mbed) != 1:
        raise ValueError(f"Mbed TLS version strings in ELF: {mbed}")
    fw = sorted(set(x.decode() for x in re.findall(rb"JCYW[0-9A-Za-z_.-]+", blob)))
    if len(fw) != 1:
        raise ValueError(f"cyw43 firmware identifiers in ELF: {fw}")
    return {"micropython": mp_ev, "pico-sdk": pico_ev,
            "lwip": "no-embedded-version", "mbedtls": f"banner={mbed[0]}",
            "cyw43-driver": f"firmware={fw[0]}"}


def parse_input_manifest(text):
    """Parse the Nix input manifest for one image: the reference pin lines
    (name rev reference drvPath outPath), the repo-built reference drvPath
    lines (ref name drvPath) and the full sorted set of input derivations
    and source paths from all drvAttrs and the buildRoot."""
    pins, drvs, sources, refs = {}, set(), set(), {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        kind = parts[0]
        if kind == "pin":
            if len(parts) != 5 or not all(parts):
                raise ValueError(f"malformed input pin line: {line!r}")
            name, rev, drv, out = parts[1:]
            if name in pins:
                raise ValueError(f"duplicate input pin line: {line!r}")
            pins[name] = (rev, drv, out)
        elif kind == "ref":
            if len(parts) != 3 or not all(parts):
                raise ValueError(f"malformed input reference line: {line!r}")
            name, path = parts[1:]
            if name in refs:
                raise ValueError(f"duplicate input reference line: {line!r}")
            refs[name] = path
        elif kind in ("drv", "src"):
            if len(parts) != 2 or not parts[1]:
                raise ValueError(f"malformed input set line: {line!r}")
            (drvs if kind == "drv" else sources).add(parts[1])
        else:
            raise ValueError(f"unknown input manifest line: {line!r}")
    missing = [n for n in PIN_NAMES if n not in pins]
    if missing:
        raise ValueError(f"input manifest lacks pins {missing}")
    return {"pins": pins, "drvs": drvs, "sources": sources, "refs": refs}


def store_name(path):
    """The Nix store name without the 32-character hash prefix."""
    base = path.rstrip("/").rsplit("/", 1)[-1]
    return re.sub(r"^[0-9a-z]{32}-", "", base)


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def hash_file_sha256(path):
    """The plain SHA-256 of a regular file's bytes, in lowercase hex."""
    p = pathlib.Path(path)
    if not p.is_file():
        raise OSError(f"not a regular file: {path}")
    digest = hashlib.sha256()
    with p.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_input_allow(text):
    """Load the input allow-list from audit_allow.json's `inputs` list.

    A source entry is exact-name matched and pinned by the plain SHA-256
    of the regular file's bytes; its reason must name the repo file it
    comes from. A derivation entry is exact-name matched and carries the
    reference name whose repo-built drvPath must equal the input path.
    """
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("inputs"), list):
        raise ValueError("allow-list is not a JSON object with an inputs list")
    allow = {}
    for item in data["inputs"]:
        if not isinstance(item, dict):
            raise ValueError("input allow-list entry is not an object")
        kind = item.get("kind")
        name = item.get("name")
        reason = item.get("reason")
        if kind not in ("source", "derivation"):
            raise ValueError(f"input allow-list entry has unknown kind {kind!r}")
        if not isinstance(name, str) or not name or "/" in name or "\n" in name:
            raise ValueError("input allow-list entry has no exact store name")
        if not isinstance(reason, str) or not reason.strip() or "\n" in reason:
            raise ValueError(f"input allow-list entry for {name!r} has no one-line reason")
        if name in allow:
            raise ValueError(f"duplicate input allow-list entry: {name!r}")
        if kind == "source":
            sha = item.get("sha256")
            repo_file = item.get("repo_file")
            if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
                raise ValueError(f"source allow-list entry {name!r} has no lowercase SHA-256")
            if (not isinstance(repo_file, str) or not repo_file
                    or "\n" in repo_file):
                raise ValueError(f"source allow-list entry {name!r} has no repo file")
            if repo_file not in reason:
                raise ValueError(
                    f"source allow-list reason for {name!r} must name repo file {repo_file!r}")
            allow[name] = {"kind": "source", "sha256": sha,
                           "repo_file": repo_file, "reason": reason}
        else:
            ref = item.get("ref")
            if not isinstance(ref, str) or not ref or "\n" in ref:
                raise ValueError(f"derivation allow-list entry {name!r} has no reference name")
            allow[name] = {"kind": "derivation", "ref": ref, "reason": reason}
    return allow


def input_allow_note(path, kind, input_allow):
    """The report note for an allow-listed netnative-only input, or None."""
    entry = input_allow.get(store_name(path))
    if entry is None or entry["kind"] != kind:
        return None
    if kind == "source":
        return (f"allow-listed source sha256 {entry['sha256']} from "
                f"{entry['repo_file']}; {entry['reason']}")
    return f"allow-listed derivation ref {entry['ref']}; {entry['reason']}"


def extract_pins(elf_path, inputs):
    """The actual pin manifest of one built image: {name: (rev, input drv,
    input store path, embedded ELF identifier)}. The input fields come
    from the image derivation's whole input manifest; the ELF evidence is
    read from the built image."""
    elf = Elf(pathlib.Path(elf_path).read_bytes())
    evidence = pin_elf_evidence(elf)
    manifest = parse_input_manifest(pathlib.Path(inputs).read_text())
    out = {}
    for name in PIN_NAMES:
        rev, drv, store_path = manifest["pins"][name]
        if drv in manifest["drvs"]:
            out[name] = (rev, drv, store_path, evidence[name])
        else:
            out[name] = (rev, "missing", "-", evidence[name])
    return out


def input_checks(nn_inputs, cand_inputs, input_allow):
    """Rule A: dependency pins present in both input sets, netnative-only
    inputs allow-listed (sources content-pinned, derivations matched to
    their repo-built reference drvPath), and V1-only inputs reported
    (failing only for a pinned dependency)."""
    out = []
    nn_all = nn_inputs["drvs"] | nn_inputs["sources"]
    cand_all = cand_inputs["drvs"] | cand_inputs["sources"]
    for name in PIN_NAMES:
        a = nn_inputs["pins"].get(name)
        b = cand_inputs["pins"].get(name)
        same_ref = a is not None and b is not None and a == b and bool(a[1]) and bool(a[2])
        in_nn = a is not None and a[1] in nn_inputs["drvs"] and bool(a[2]) and a[2] != "-"
        in_cand = b is not None and b[1] in cand_inputs["drvs"] and bool(b[2]) and b[2] != "-"
        out.append((same_ref and in_nn and in_cand,
                    f"input pin {name}: exact reference drvPath/outPath is present in both images",
                    f"netnative {a} present {in_nn}, candidate {b} present {in_cand}"))
    for path in sorted(nn_all - cand_all):
        name = store_name(path)
        manifest_kind = "drv" if path in nn_inputs["drvs"] else "src"
        kind = "derivation" if manifest_kind == "drv" else "source"
        entry = input_allow.get(name)
        if entry is None or entry["kind"] != kind:
            out.append((False,
                        f"input {name}: netnative-only input is allow-listed",
                        f"{path} ({manifest_kind})"))
            continue
        if kind == "source":
            try:
                actual = hash_file_sha256(path)
            except OSError as e:
                out.append((False,
                            f"input {name}: allow-listed source content SHA-256 matches",
                            f"cannot hash {path}: {e}; expected {entry['sha256']} "
                            f"from {entry['repo_file']}"))
                continue
            out.append((actual == entry["sha256"],
                        f"input {name}: allow-listed source content SHA-256 matches",
                        f"actual {actual}, expected {entry['sha256']} "
                        f"from {entry['repo_file']}"))
        else:
            expected = nn_inputs["refs"].get(entry["ref"])
            ok = expected is not None and path == expected
            out.append((ok,
                        f"input {name}: allow-listed derivation is the repo-built reference drvPath",
                        f"{path}, expected {expected} (ref {entry['ref']})"))
    pinned = set()
    for manifest in (nn_inputs, cand_inputs):
        for _, drv, store_path in manifest["pins"].values():
            if drv and drv != "missing":
                pinned.add(drv)
            if store_path and store_path != "-":
                pinned.add(store_path)
    bad_cand = sorted((cand_all - nn_all) & pinned)
    out.append((not bad_cand,
                "inputs present only in V1 are not pinned dependencies",
                f"candidate-only pinned dependencies {bad_cand}"))
    return out


def input_lines(nn_inputs, cand_inputs, input_allow):
    """Record the full sorted input sets, the netnative-only inputs with
    allow-list status, and the V1-only inputs."""
    rows = ["== derivation input sets (all drvAttrs context + buildRoot drvAttrs context, sorted)"]
    for tag, manifest in (("netnative", nn_inputs), ("candidate", cand_inputs)):
        paths = sorted(manifest["drvs"] | manifest["sources"])
        rows.append(f"{tag}: {len(paths)} inputs "
                    f"({len(manifest['drvs'])} drv, {len(manifest['sources'])} source)")
        for path in paths:
            kind = "drv" if path in manifest["drvs"] else "src"
            rows.append(f"  {kind} {path}")
    nn_all = nn_inputs["drvs"] | nn_inputs["sources"]
    cand_all = cand_inputs["drvs"] | cand_inputs["sources"]
    rows.append("== netnative-only inputs (not in V1 input set)")
    only_nn = sorted(nn_all - cand_all)
    if not only_nn:
        rows.append("  none")
    for path in only_nn:
        manifest_kind = "drv" if path in nn_inputs["drvs"] else "src"
        kind = "derivation" if manifest_kind == "drv" else "source"
        note = input_allow_note(path, kind, input_allow)
        rows.append(f"  {path}  [{note if note else 'NOT ALLOW-LISTED'}]")
    rows.append("== V1-only inputs (missing from netnative input set)")
    only_cand = sorted(cand_all - nn_all)
    if not only_cand:
        rows.append("  none")
    pinned = set()
    for manifest in (nn_inputs, cand_inputs):
        for _, drv, store_path in manifest["pins"].values():
            pinned.add(drv)
            pinned.add(store_path)
    for path in only_cand:
        note = "  [pinned dependency]" if path in pinned else ""
        rows.append(f"  {path}{note}")
    return rows


def format_pins(pins):
    """A 'name rev input-drv input-out elf-evidence' pin manifest."""
    return "".join(
        f"{name} {pins[name][0]} {pins[name][1]} {pins[name][2]} {pins[name][3]}\n"
        for name in PIN_NAMES)


def parse_pins(text):
    """{name: (rev, input drv, input store path, elf evidence)} from a
    combined pin manifest."""
    pins = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 5 or not all(parts):
            raise ValueError(f"malformed pin line: {line!r}")
        if parts[0] in pins:
            raise ValueError(f"duplicate pin line: {line!r}")
        pins[parts[0]] = (parts[1], parts[2], parts[3], parts[4])
    return pins


def pin_checks(nn_pins, cand_pins):
    """SDK and dependency pin equality between the native and V1 images."""
    out = []
    for name in PIN_NAMES:
        a, b = nn_pins.get(name), cand_pins.get(name)
        present_a = a is not None and all(a) and a[1] != "missing" and a[2] != "-"
        present_b = b is not None and all(b) and b[1] != "missing" and b[2] != "-"
        same = present_a and present_b and a == b
        out.append((same, f"pin {name}: native and V1 match",
                    f"native {a}, candidate {b}"))
    return out


def pin_lines(pins):
    """The actual built SDK and dependency pins as report rows."""
    rows = ["== SDK and dependency pins (image derivation inputs matched to reference pins, plus built ELF)"]
    for name in PIN_NAMES:
        rev, drv, out, elf = pins.get(name, ("missing", "missing", "-", "no-elf"))
        if drv == "missing":
            rows.append(f"{name:<16} rev {rev}  input missing (pinned input not in image derivation)  elf {elf}")
        else:
            rows.append(f"{name:<16} rev {rev}  drv {drv}  out {out}  elf {elf}")
    return rows


def parse_drv_attrs(text):
    """Parse the Nix JSON object of every drvAttrs attribute for one image."""
    data = json.loads(text)
    if not isinstance(data, dict) or not all(isinstance(k, str) for k in data):
        raise ValueError("drvAttrs manifest is not a JSON object")
    return data


# Rule B: every differing attribute line is reviewed against an exact
# (attribute name, normalized line text) allow-list. The only normalization
# applied is the documented store-path hash replacement, so generated paths
# from the two derivations share stable lines without hiding path names.
STORE_HASH_RE = re.compile(r"/nix/store/[0-9a-z]{32}-")


def normalize_store_hashes(line):
    """Replace only the 32-character store-path hash segment with HASH."""
    return STORE_HASH_RE.sub("/nix/store/HASH-", line)


def attr_lines(value):
    """Serialize one drvAttrs value into the lines diffed by rule B.

    Strings are split into lines; list items are one compact JSON line each;
    numbers, booleans, null and nested sets are one compact JSON line. Both
    images use the same serializer, so exact line comparison is stable.
    """
    if isinstance(value, str):
        return value.splitlines()
    if isinstance(value, list):
        return [json.dumps(item, sort_keys=True, separators=(",", ":"))
                for item in value]
    return [json.dumps(value, sort_keys=True, separators=(",", ":"))]


def _allow_line_spec(item, attr):
    """One `lines` item: an exact string (count 1) or {line, count}."""
    if isinstance(item, str):
        if "\n" in item:
            raise ValueError(f"allow-list entry for {attr!r} has a multiline line")
        return item, 1
    if isinstance(item, dict) and set(item) <= {"line", "count"}:
        line = item.get("line")
        count = item.get("count", 1)
        if not isinstance(line, str) or "\n" in line:
            raise ValueError(f"allow-list entry for {attr!r} has no exact line")
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise ValueError(f"allow-list entry for {attr!r} has invalid count")
        return line, count
    raise ValueError(f"allow-list entry for {attr!r} has no exact lines")


def parse_allow_list(text):
    """Load the reviewed exact (attr, line) -> (reason, count) entries.

    The file is a JSON object with an `entries` list. Each entry has an
    exact attribute name, a non-empty one-line reason and a non-empty list
    of exact normalized line texts. A line item is a string (one allowed
    occurrence) or {"line": text, "count": N} (N allowed occurrences).
    No regex or substring matching is used; replicate occurrences beyond
    the allowed count fail rule B.
    """
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValueError("allow-list is not a JSON object with an entries list")
    allowed = {}
    for entry in data["entries"]:
        if not isinstance(entry, dict):
            raise ValueError("allow-list entry is not an object")
        attr = entry.get("attr")
        reason = entry.get("reason")
        lines = entry.get("lines")
        if not isinstance(attr, str) or not attr:
            raise ValueError("allow-list entry has no attribute name")
        if not isinstance(reason, str) or not reason.strip() or "\n" in reason:
            raise ValueError(f"allow-list entry for {attr!r} has no one-line reason")
        if not isinstance(lines, list) or not lines:
            raise ValueError(f"allow-list entry for {attr!r} has no exact lines")
        for item in lines:
            line, count = _allow_line_spec(item, attr)
            key = (attr, line)
            if key in allowed:
                raise ValueError(
                    f"duplicate allow-list entry for {attr!r}: {line!r}")
            allowed[key] = (reason, count)
    return allowed


def _allow_spec(value):
    """Normalize an allow entry value to (reason, count)."""
    if isinstance(value, str):
        return value, 1
    if (isinstance(value, tuple) and len(value) == 2
            and isinstance(value[0], str) and isinstance(value[1], int)
            and not isinstance(value[1], bool) and value[1] >= 1):
        return value
    raise ValueError(f"invalid allow-list value: {value!r}")


_MISSING = object()


def attr_diff_entries(nn_attrs, cand_attrs, allow):
    """Every line added in netnative and every line removed from V1, across
    every drvAttrs attribute, with exact count-aware allow-list lookup.
    Returns (entries, summaries); each differing attr gets a summary
    count. A line allowed N times is accepted at most N times across the
    diff, so a duplicated allowed line fails."""
    entries = []
    summaries = []
    used = {}
    for attr in sorted(set(nn_attrs) | set(cand_attrs)):
        old_raw = cand_attrs.get(attr, _MISSING)
        new_raw = nn_attrs.get(attr, _MISSING)
        if old_raw == new_raw:
            continue
        old_lines = ([] if old_raw is _MISSING else
                     [normalize_store_hashes(line) for line in attr_lines(old_raw)])
        new_lines = ([] if new_raw is _MISSING else
                     [normalize_store_hashes(line) for line in attr_lines(new_raw)])
        matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
        added, removed = [], []
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag in ("insert", "replace"):
                added.extend(new_lines[j1:j2])
            if tag in ("delete", "replace"):
                removed.extend(old_lines[i1:i2])
        allowed_added = allowed_removed = 0
        for side, lines in (("added", added), ("removed", removed)):
            for line in lines:
                key = (attr, line)
                spec = allow.get(key)
                reason = None
                allowed = False
                over_count = False
                if spec is not None:
                    reason, count = _allow_spec(spec)
                    if used.get(key, 0) < count:
                        used[key] = used.get(key, 0) + 1
                        allowed = True
                    else:
                        over_count = True
                if allowed:
                    if side == "added":
                        allowed_added += 1
                    else:
                        allowed_removed += 1
                entries.append({
                    "attr": attr, "side": side, "line": line,
                    "allowed": allowed, "reason": reason,
                    "over_count": over_count,
                })
        summaries.append({
            "attr": attr,
            "added": len(added), "removed": len(removed),
            "allowed_added": allowed_added,
            "allowed_removed": allowed_removed,
        })
    return entries, summaries


def attr_checks(entries):
    """Fail every attribute/side that has any line not on the exact
    allow-list. One failure per attr and side keeps wiring mutants at one
    intended FAIL line while the report lists every offending line."""
    bad = {}
    for entry in entries:
        if not entry["allowed"]:
            bad.setdefault((entry["attr"], entry["side"]), []).append(entry["line"])
    out = []
    for (attr, side), lines in sorted(bad.items()):
        where = "added line" if side == "added" else "removed V1 line"
        detail = lines[0] if len(lines) == 1 else f"{len(lines)} lines, first: {lines[0]}"
        out.append((False,
                    f"netnative: {where} in {attr} is allow-listed",
                    detail))
    return out


def drv_attr_checks(nn_attrs, cand_attrs, allow):
    """Rule B for one pair of attribute manifests. An empty manifest is
    a failure, never a skipped diff."""
    if not nn_attrs or not cand_attrs:
        return [], [], [(False,
                         "the image drvAttrs manifests are non-empty",
                         f"netnative {len(nn_attrs)} attrs, candidate {len(cand_attrs)} attrs")]
    entries, summaries = attr_diff_entries(nn_attrs, cand_attrs, allow)
    return entries, summaries, attr_checks(entries)


def attr_diff_lines(entries, summaries):
    """Report every differing drvAttrs attribute, its allowed added/removed
    counts, and every added/removed line with its exact allow-list reason."""
    rows = ["== derivation attribute differences (every drvAttrs attribute; V1 candidate -> netnative)",
            "store paths normalized: /nix/store/<32-char hash>- replaced by /nix/store/HASH- only"]
    if not entries and not summaries:
        rows.append("  none")
        return rows
    by_attr = {}
    for entry in entries:
        by_attr.setdefault(entry["attr"], []).append(entry)
    summary_by_attr = {summary["attr"]: summary for summary in summaries}
    for attr in sorted(set(summary_by_attr) | set(by_attr)):
        summary = summary_by_attr.get(attr, {
            "added": 0, "removed": 0,
            "allowed_added": 0, "allowed_removed": 0,
        })
        rows.append(
            f"attr {attr}: added {summary['added']} "
            f"(allowed {summary['allowed_added']}), removed {summary['removed']} "
            f"(allowed {summary['allowed_removed']})")
        for entry in by_attr.get(attr, []):
            sign = "+" if entry["side"] == "added" else "-"
            if entry["allowed"]:
                note = f"  [allowed: {entry['reason']}]"
            elif entry.get("over_count"):
                note = "  [NOT ALLOW-LISTED: exceeds allow-list count]"
            else:
                note = "  [NOT ALLOW-LISTED]"
            rows.append(f"  {sign} {entry['line']}{note}")
    return rows


def layout_lines(table):
    """The V1 flash layout and volume offsets as report rows."""
    rows = ["== flash layout and volume offsets (zeniba_layout.h, V1 unchanged)"]
    for name in V1_LAYOUT:
        v = table.get(name)
        if v is None:
            rows.append(f"{name:<10} missing")
        else:
            rows.append(f"{name:<10} offset 0x{v[0]:06x}  bytes 0x{v[1]:06x} ({v[1]})")
    return rows


# ---- budget checks ----

def budget_checks(tag, facts, lwip, tls, free, free_min=FREE_MIN):
    """The overflow and consistency checks of one image as (ok, label,
    detail) triples. facts comes from elf_facts(), lwip and tls from
    values(), free is the firmware partition's free bytes."""
    out = []
    s = facts["symbols"]
    need = ("__bss_end__", "__HeapLimit", "__GcHeapStart", "__GcHeapEnd", "__StackLimit",
            "__StackBottom", "__StackTop")
    missing = [n for n in need if n not in s]
    out.append((not missing, f"{tag}: the linker boundary symbols exist", f"missing {missing}"))
    if not missing:
        out.append((SRAM_START <= s["__bss_end__"] <= s["__HeapLimit"] <= s["__GcHeapStart"],
                    f"{tag}: static SRAM and the C heap end before the GC heap",
                    f"bss end 0x{s['__bss_end__']:08x}, heap limit 0x{s['__HeapLimit']:08x}, "
                    f"GC start 0x{s['__GcHeapStart']:08x}"))
        out.append((s["__GcHeapStart"] < s["__GcHeapEnd"] <= s["__StackBottom"],
                    f"{tag}: the SRAM GC heap is not empty and ends before the stack",
                    f"GC 0x{s['__GcHeapStart']:08x}..0x{s['__GcHeapEnd']:08x}, "
                    f"stack bottom 0x{s['__StackBottom']:08x}"))
        out.append((s["__StackTop"] <= SRAM_END,
                    f"{tag}: the stacks end inside SRAM",
                    f"0x{s['__StackTop']:08x} <= 0x{SRAM_END:08x}"))
    bss_lo, bss_size = facts["bss"]
    bss_hi = bss_lo + bss_size
    pools = facts["pools"]
    bad = [n for n, p in pools.items()
           if p["base"] != p["array"] or not (bss_lo <= p["base"] and p["base"] + p["bytes"] <= bss_hi)]
    out.append((pools and not bad, f"{tag}: every lwIP pool's memory is its memp_memory array in .bss",
                f"{len(pools)} pools, bad {bad}"))
    short = [n for n, p in pools.items() if p["bytes"] < p["size"] * p["num"]]
    out.append((not short, f"{tag}: every lwIP pool array holds its count of elements",
                f"short {short}"))
    h = facts["ram_heap"]
    out.append((h["bytes"] > 0 and bss_lo <= h["addr"] and h["addr"] + h["bytes"] <= bss_hi,
                f"{tag}: the lwIP heap is in .bss", f"{h['bytes']} bytes at 0x{h['addr']:08x}"))
    mem, align = lwip.get("MEM_SIZE"), lwip.get("MEM_ALIGNMENT")
    if mem is not None and align:
        want = -(-mem // align) * align + 2 * SIZEOF_STRUCT_MEM + align - 1
    else:
        want = None
    out.append((want == h["bytes"], f"{tag}: lwipopts MEM_SIZE matches ram_heap",
                f"MEM_SIZE {mem} gives {want} bytes, ELF has {h['bytes']}"))
    for define, pool in POOL_DEFINES.items():
        got = pools.get(pool, {}).get("num")
        out.append((lwip.get(define) is not None and lwip.get(define) == got,
                    f"{tag}: lwipopts {define} matches the {pool} pool",
                    f"{lwip.get(define)} vs {got}"))
    inl, outl = tls.get("MBEDTLS_SSL_IN_CONTENT_LEN"), tls.get("MBEDTLS_SSL_OUT_CONTENT_LEN")
    gc = s.get("__GcHeapEnd", 0) - s.get("__GcHeapStart", 0)
    if inl is not None and outl is not None:
        two = TLS_CLIENTS * (inl + outl)
        out.append((two <= gc, f"{tag}: {TLS_CLIENTS} TLS clients' record content fits the SRAM GC heap",
                    f"{TLS_CLIENTS} x ({inl} + {outl}) = {two} <= {gc} bytes"))
    else:
        out.append((False, f"{tag}: the mbedTLS record content sizes are defined", f"in {inl}, out {outl}"))
    if free_min is not None:
        # The full image (N81) passes None: its free space is pinned and
        # classified by reserve_verdict() instead of failing here.
        out.append((free is not None and free >= free_min,
                    f"{tag}: the firmware partition keeps at least {free_min} bytes free", f"{free} bytes"))
    return out


def layout_checks(table):
    """The V1 partition table check as (ok, label, detail) triples."""
    diff = {n: table.get(n) for n in V1_LAYOUT if table.get(n) != V1_LAYOUT[n]}
    return [(not diff, "zeniba_layout.h holds the V1 partition table", f"differs {diff}")]


def frozen_checks(nn, cand):
    """The frozen module delta check as (ok, label, detail) triples."""
    added = sorted(set(nn) - set(cand))
    removed = sorted(set(cand) - set(nn))
    return [(added == sorted(FROZEN_ADDED) and removed == sorted(FROZEN_REMOVED),
             "netnative frozen modules differ from the candidate's only as FROZEN_ADDED and FROZEN_REMOVED",
             f"added {added}, removed {removed}")]


def static_sram(facts):
    return sum(facts["sections"].values())


def pool_bytes(facts):
    return sum(p["bytes"] for p in facts["pools"].values()) + facts["ram_heap"]["bytes"]


def budget_lines(nn, cand, nn_cfg, cand_cfg, nn_free, cand_free, nn_use, cand_use):
    """The budget table: netnative, candidate and delta per figure."""
    rows = []

    def row(label, a, b):
        if a is None or b is None:
            rows.append(f"{label:<34} netnative {a}  candidate {b}")
        else:
            rows.append(f"{label:<34} netnative {a:>8}  candidate {b:>8}  delta {a - b:+d}")

    rows.append("== lwIP defines (lwipopts headers)")
    for n in LWIP_REPORT:
        row(n, nn_cfg["lwip"][n], cand_cfg["lwip"][n])
    rows.append("== lwIP pools (ELF memp descriptors: element bytes x count = array bytes)")
    for name in sorted(set(nn["pools"]) | set(cand["pools"])):
        a, b = nn["pools"].get(name), cand["pools"].get(name)
        fmt = lambda p: f"{p['size']} x {p['num']} = {p['bytes']}" if p else "absent"
        rows.append(f"{name:<34} netnative {fmt(a)}  candidate {fmt(b)}"
                    + (f"  delta {a['bytes'] - b['bytes']:+d}" if a and b else ""))
    row("lwIP heap ram_heap", nn["ram_heap"]["bytes"], cand["ram_heap"]["bytes"])
    row("lwIP static total", pool_bytes(nn), pool_bytes(cand))
    rows.append("== TLS (mbedTLS config headers)")
    for n in TLS_REPORT:
        row(n, nn_cfg["tls"][n], cand_cfg["tls"][n])

    def two(cfg):
        i, o = cfg["tls"]["MBEDTLS_SSL_IN_CONTENT_LEN"], cfg["tls"]["MBEDTLS_SSL_OUT_CONTENT_LEN"]
        return None if i is None or o is None else TLS_CLIENTS * (i + o)
    row(f"record content, {TLS_CLIENTS} clients", two(nn_cfg), two(cand_cfg))
    rows.append("== static SRAM (ELF sections)")
    for sec in RAM_SECTIONS:
        row(sec, nn["sections"][sec], cand["sections"][sec])
    row("static SRAM total", static_sram(nn), static_sram(cand))
    rows.append("== GC and stack boundaries (linker symbols)")
    for n in ("__bss_end__", "__HeapLimit", "__GcHeapStart", "__GcHeapEnd", "__StackLimit",
              "__StackBottom", "__StackTop", "__psram_end__"):
        a, b = nn["symbols"].get(n), cand["symbols"].get(n)
        rows.append(f"{n:<34} netnative {a and f'0x{a:08x}'}  candidate {b and f'0x{b:08x}'}"
                    + (f"  delta {a - b:+d}" if a is not None and b is not None else ""))
    gc = lambda f: f["symbols"]["__GcHeapEnd"] - f["symbols"]["__GcHeapStart"]
    row("SRAM GC heap bytes", gc(nn), gc(cand))
    rows.append("== firmware partition (layout.py)")
    row("firmware use", nn_use, cand_use)
    row("firmware free", nn_free, cand_free)
    if nn_free is not None:
        rows.append(f"{'native floor margin':<34} {nn_free - FREE_MIN_NETNATIVE:>8} bytes above "
                    f"{FREE_MIN_NETNATIVE} (320 KiB)")
    rows.append("== frozen modules (mp_frozen_names)")
    row("frozen module count", len(nn["frozen"]), len(cand["frozen"]))
    rows.append("netnative added: " + (", ".join(sorted(set(nn["frozen"]) - set(cand["frozen"]))) or "none"))
    rows.append("netnative removed: " + (", ".join(sorted(set(cand["frozen"]) - set(nn["frozen"]))) or "none"))
    rows.append("netnative frozen: " + ", ".join(sorted(nn["frozen"])))
    rows.append("== netnative versus V1")
    if nn_use is not None and cand_use is not None:
        d = nn_use - cand_use
        words = "cost" if d > 0 else "savings" if d < 0 else "change"
        rows.append(f"net flash {words}: {abs(d)} bytes {'more' if d > 0 else 'less' if d < 0 else 'equal'}"
                    f" used ({d:+d})")
    gc_delta = gc(nn) - gc(cand)
    frozen_delta = len(nn["frozen"]) - len(cand["frozen"])
    rows.append(f"SRAM GC heap delta: {gc_delta:+d} bytes")
    rows.append(f"frozen module delta: {frozen_delta:+d} modules")
    return rows


def config(source, options=None):
    """The lwIP and TLS values from one image source tree. options is a header that
    an image includes at the end of its lwipopts.h (CTF12)."""
    root = source / "micropython"
    target = {n: str(v) for n, (v, _, _) in TARGET_MACROS.items()}
    lwip_defs = preprocess(root, LWIP_HEADERS, target)
    if options is not None:
        lwip_defs = preprocess(options.parent, (options.name, "znet_pools.h"), lwip_defs)
    tls_defs = preprocess(root, TLS_HEADERS, target)
    return {"lwip": values(lwip_defs, LWIP_REPORT), "tls": values(tls_defs, TLS_REPORT)}


# ---- N81: the full image (every linkable feature in one image) ----

# The features the full image links, each with one symbol the linker keeps
# only when the feature is reachable from the image.
FULL_FEATURE_SYMBOLS = (
    ("HTTP server reply", "znx_http_server_reply"),
    ("WebSocket server open", "znx_ws_open"),
    ("WebSocket upgrade", "znws_request_upgrade"),
    ("mDNS publish", "zn_mdns_advertise"),
    ("mDNS browse", "zn_mdns_browse_start"),
    ("portal binding", "znx_portal_configure"),
)
# Entry points that exist only with the radio binding or the access point
# path. The full image has no radio service table (znr_service lives in the
# test bridge only), so none may be linked: the portal DNS responder is
# compiled but garbage-collected here.
FULL_ABSENT_SYMBOLS = ("znr_bind", "znw_bind", "zn_ap_start", "zn_portal_dns_init")
# Module names that a replacement Python layer for these features would
# freeze. None may be frozen: the features are native.
FULL_GLUE_RE = re.compile(
    r"(^|/)zeniba_(http|ws|websocket|mdns|discovery|portal|walkup|radio|wlan|socket|poll)[a-z_]*\.py$")
# Object files and symbol prefixes that make up each feature's static SRAM.
# The WebSocket and HTTP server state is Rust (.data) plus C (.bss/.data);
# discovery is C only.
FULL_WS_OBJECTS = ("znet_ws.c.o",)
FULL_WS_RUST = "_ZN8zenibaos3net3ffi2ws"
FULL_HTTP_OBJECTS = ("znet_http_server.c.o",)
FULL_HTTP_RUST = "_ZN8zenibaos3net3ffi11http_server"
FULL_DISCOVERY_OBJECTS = ("znet_discovery.c.o", "mdns_publish.c.o", "mdns_browse.c.o")
# Measured on the full image of this change (N81). A different value fails
# the audit until this table is updated with the new measurement and reason.
# Remeasured for the network shutdown watchdog cover and the cyw43 wait hook
# (firmware/runtime/zeniba_net_cover.c, zeniba_cyw43_hook.c), which both
# images link: firmware use +1,328 bytes, static SRAM +40 bytes (the cover's
# state, with the two guest scratch words it saves), GC heap -40 bytes.
# Remeasured for the launcher icon grid (GH03: the bounce and the icon cache
# added 920 bytes after its pins were taken) and for K02, which removed the
# four bench modules: firmware use -44,792 bytes.
# Remeasured for K03 (the stack of core 0): firmware use -14,512 bytes, since the
# HTTP session table of 22,264 bytes is now in .bss and no longer loads from
# flash; static SRAM +2,840 bytes (Wi-Fi records and HTTP peers out of the stack
# frames); GC heap -17,176 bytes (those and 14,336 bytes more stack).
# Remeasured for K10 (HTTP clients wait for a session): 1 byte of HTTP static.
# Remeasured for K04, K05 and K07 on top (transfer ownership, the caller checks of
# the network service, zeniba_wifi and the volume owner, the radio reading cache
# and the files lock): firmware use +1,152 bytes, static SRAM +16 bytes, GC heap
# -16 bytes. The scheduler lock around the files lock: firmware use +48 bytes.
# Remeasured for K06, K08, K09, K11 and the independent launches together:
# firmware use +2,152 bytes, static SRAM +18,056 bytes, GC heap -18,056 bytes. The
# SRAM is mostly the larger pool of receive buffers of K06.
# K16 (a stuck app and HOME): firmware use +2,408 bytes, static SRAM +156 bytes,
# GC heap -156 bytes.
# The refusal of a scan while the network service does not run, and of a
# shutdown beside a worker: firmware use +136
# bytes, static SRAM +4 bytes, GC heap -4 bytes.
# The lock around FatFs and littlefs: firmware use +1,896
# bytes, static SRAM +8 bytes, GC heap -8 bytes.
# The change to the two formats of recovery: firmware use +328 bytes.
FULL_PINS = {
    "firmware_use": 1868776,
    "free": 228376,
    "static_sram": 440716,
    "gc_heap": 56944,
    "ws_static": 35370,
    "http_static": 45409,
    "discovery_static": 46324,
}
# No per-feature static SRAM verdict is drawn here. The 16 KiB figure in
# docs/network-design.md ("Capacity and release criteria") and in
# runtime/znet_ws.h is the application-byte budget for four peers (1 KiB
# receive, 1 KiB transmit, 2 KiB scratch each, before descriptors), not a
# static SRAM budget per feature. The static figures above are pinned as
# measured and reported beside that design for the next budget decision.
# Where the free space of the full image stands against FREE_MIN_NETNATIVE.
FULL_RESERVE_VERDICT = "below"

# GNU ld map lines: an input section, possibly with its name on a line of
# its own, then address, size and the object file.
MAP_SECTION_RE = re.compile(r"^\s(\.(?:bss|data)\S*)\s+(0x[0-9a-fA-F]+)\s+(0x[0-9a-fA-F]+)\s+(\S+)\s*$")
MAP_NAME_RE = re.compile(r"^\s(\.(?:bss|data)\S*)\s*$")
MAP_WRAPPED_RE = re.compile(r"^\s+(0x[0-9a-fA-F]+)\s+(0x[0-9a-fA-F]+)\s+(\S+)\s*$")


def reserve_verdict(free, floor):
    """'below', 'at' or 'above' the reserve, by the bytes free in the
    firmware partition."""
    if free < floor:
        return "below"
    return "at" if free == floor else "above"


def map_input_sections(text):
    """[(section, bytes, object file)] for the .bss and .data input sections
    of a GNU ld map, in map order."""
    rows = []
    lines = text.split("\n")
    for i, line in enumerate(lines):
        m = MAP_SECTION_RE.match(line)
        if m:
            rows.append((m.group(1), int(m.group(3), 16), m.group(4)))
            continue
        name = MAP_NAME_RE.match(line)
        if name and i + 1 < len(lines):
            w = MAP_WRAPPED_RE.match(lines[i + 1])
            if w:
                rows.append((name.group(1), int(w.group(2), 16), w.group(3)))
    return rows


def object_static(rows, objects):
    """Bytes of the .bss and .data input sections of the named object files."""
    return sum(size for _, size, obj in rows if pathlib.PurePosixPath(obj).name in objects)


def symbol_static(elf, prefix):
    """Bytes of the data symbols whose names start with prefix. Code symbols
    are excluded by address: only .data and .bss count as static SRAM."""
    ranges = []
    for name in (".data", ".bss"):
        if name in elf.sections:
            _, addr, _, size, _ = elf.sections[name]
            ranges.append((addr, addr + size))
    total = 0
    for name, (addr, size) in elf.symbols.items():
        if name.startswith(prefix) and any(lo <= addr < hi for lo, hi in ranges):
            total += size
    return total


def full_static(elf, rows):
    """The static SRAM of each feature, in bytes, from the map and the ELF."""
    return {
        "ws_static": object_static(rows, FULL_WS_OBJECTS) + symbol_static(elf, FULL_WS_RUST),
        "http_static": object_static(rows, FULL_HTTP_OBJECTS) + symbol_static(elf, FULL_HTTP_RUST),
        "discovery_static": object_static(rows, FULL_DISCOVERY_OBJECTS),
    }


def full_feature_checks(elf, frozen_full, frozen_n45):
    """The native symbol, glue and frozen-set checks of the full image as
    (ok, label, detail) triples."""
    out = []
    for label, sym in FULL_FEATURE_SYMBOLS:
        out.append((sym in elf.symbols, f"full: {label} is linked", f"symbol {sym}"))
    absent = [s for s in FULL_ABSENT_SYMBOLS if s in elf.symbols]
    out.append((not absent, "full: no radio, AP or portal DNS entry point is linked",
                f"present {absent}"))
    out.append((not elf.undefined, "full: no strong undefined symbol in the ELF",
                f"undefined {sorted(elf.undefined)[:5]}"))
    glue = [m for m in frozen_full if FULL_GLUE_RE.search(m)]
    out.append((not glue, "full: no replacement Python glue is frozen for these features",
                f"frozen {glue}"))
    out.append((sorted(frozen_full) == sorted(frozen_n45),
                "full: the frozen modules are the N45 set, unchanged",
                f"full {len(frozen_full)}, N45 {len(frozen_n45)}"))
    return out


def full_pin_checks(measured):
    """The pinned measurements and the reserve verdict of the full image
    as (ok, label, detail) triples."""
    out = []
    for name, value in FULL_PINS.items():
        got = measured[name]
        out.append((got == value, f"full: {name} is the pinned measurement",
                    f"measured {got}, pinned {value}"))
    verdict = reserve_verdict(measured["free"], FREE_MIN_NETNATIVE)
    out.append((verdict == FULL_RESERVE_VERDICT,
                "full: the free space against the 320 KiB reserve is the pinned verdict "
                "(a known gap: the image is not promotable at this reserve)",
                f"{measured['free']} bytes, {verdict} the reserve by "
                f"{abs(measured['free'] - FREE_MIN_NETNATIVE)} bytes, pinned {FULL_RESERVE_VERDICT}"))
    return out


def full_budget_lines(full, n45, statics, n45_statics, use, n45_use, free, n45_free):
    """The full image against the N45 image, figure by figure."""
    rows = ["== full image against the N45 image"]

    def row(label, a, b):
        rows.append(f"{label:<34} full {a:>8}  N45 {b:>8}  delta {a - b:+d}")

    row("firmware use", use, n45_use)
    row("firmware free", free, n45_free)
    row("static SRAM total", static_sram(full), static_sram(n45))
    gc = lambda f: f["symbols"]["__GcHeapEnd"] - f["symbols"]["__GcHeapStart"]
    row("SRAM GC heap bytes", gc(full), gc(n45))
    row("frozen module count", len(full["frozen"]), len(n45["frozen"]))
    for name in ("ws_static", "http_static", "discovery_static"):
        row(name,
            statics[name], n45_statics.get(name, 0))
    gap = FREE_MIN_NETNATIVE - free
    rows.append(f"reserve verdict: {reserve_verdict(free, FREE_MIN_NETNATIVE)} the 320 KiB reserve"
                + (f", short by {gap} bytes" if gap > 0 else f", {-gap} bytes above it"))
    rows.append(f"net flash cost against N45: {use - n45_use:+d} bytes")
    return rows


def full_main(args):
    """The N81 audit: the full image against V1 and the N45 image."""
    full_uf2 = args.full_image / "zenibaos-netnative.uf2"
    full_elf_path = args.full_image / "zenibaos-netnative.elf"
    full_map_path = args.full_image / "zenibaos-netnative.elf.map"
    nn_uf2 = args.image / "zenibaos-netnative.uf2"
    nn_elf_path = args.image / "zenibaos-netnative.elf"
    cand_uf2 = args.candidate / "zenibaos-v1-candidate.uf2"
    cand_elf_path = args.candidate / "zenibaos-v1-candidate.elf"
    for path in (full_uf2, full_elf_path, full_map_path, nn_uf2, nn_elf_path, cand_uf2, cand_elf_path):
        check(path.is_file(), f"artifact exists: {path}")
    if failures:
        return finish(args.out)

    rc, info = run(["picotool", "info", "-a", str(full_uf2)])
    picotool_text.append(f"== full: {full_uf2}\n{info}")
    check(rc == 0, "picotool info succeeds on the full UF2")
    check(re.search(rf"^ version:\s+{re.escape(NN_VERSION)}\s*$", info, re.M) is not None,
          "full UF2 names the netnative version string")
    check(V1_VERSION not in info, "full UF2 carries no V1 version string")
    full_blob = full_elf_path.read_bytes()
    check(NN_BOARD in full_blob and V1_BOARD not in full_blob,
          "full ELF carries the netnative board name and no V1 board name")

    # Flash layout: the full image and the N45 image against the V1 table.
    rc, layout_out = run([sys.executable, str(args.layout), "--layout", str(args.layout_header),
                          "--elf", str(full_elf_path), "--uf2", str(full_uf2),
                          "--elf", str(nn_elf_path), "--uf2", str(nn_uf2)])
    check(rc == 0, "the full and N45 images fit the V1 flash layout")
    fw = re.findall(r"firmware use: (\d+) bytes \(.*?\), (\d+) bytes \(\d+ KiB\) free", layout_out)
    check(len(fw) == 2, "layout.py reports one firmware use per image", str(fw))
    use, free, n45_use, n45_free = (int(fw[0][0]), int(fw[0][1]), int(fw[1][0]), int(fw[1][1])) \
        if len(fw) == 2 else (None, None, None, None)
    for ok, label, detail in layout_checks(layout_table(args.layout_header.read_text())):
        check(ok, label, detail)

    # V1 digest stability and the digests of the new image.
    cand_sha, full_sha = sha256(cand_uf2), sha256(full_uf2)
    for ok, label, detail in digest_checks(cand_sha, full_sha):
        check(ok, label, detail)
    nn_sha = sha256(nn_uf2)
    check(full_sha != nn_sha, "the full UF2 digest differs from the N45 digest",
          f"full {full_sha}, N45 {nn_sha}")

    # Budget and native symbols: both images read from their ELF; the full
    # image's static SRAM per feature comes from its own map file.
    full_elf, nn_elf = Elf(full_blob), Elf(nn_elf_path.read_bytes())
    full_facts, nn_facts = elf_facts(full_elf), elf_facts(nn_elf)
    rows = map_input_sections(full_map_path.read_text())
    statics = full_static(full_elf, rows)
    n45_statics = full_static(nn_elf, map_input_sections(
        (args.image / "zenibaos-netnative.elf.map").read_text()))
    try:
        cfg = config(args.source)
    except Unresolved as e:
        check(False, "the configuration headers resolve", str(e))
        return finish(args.out)
    for ok, label, detail in (budget_checks("full", full_facts, cfg["lwip"], cfg["tls"], free, None)
                              + full_feature_checks(full_elf, full_facts["frozen"], nn_facts["frozen"])
                              + parse_arena_checks("full", full_elf)):
        check(ok, label, detail)
    measured = {
        "firmware_use": use, "free": free,
        "static_sram": static_sram(full_facts), "gc_heap": (full_facts["symbols"]["__GcHeapEnd"]
                                                             - full_facts["symbols"]["__GcHeapStart"]),
        **statics,
    }
    for ok, label, detail in full_pin_checks(measured):
        check(ok, label, detail)
    budget = full_budget_lines(full_facts, nn_facts, statics, n45_statics, use, n45_use, free, n45_free)
    report.append("")
    report.append(f"full UF2  sha256 {full_sha}  {full_uf2.stat().st_size} bytes")
    report.append(f"full ELF  {full_elf_path.stat().st_size} bytes")
    report.extend(budget)
    print("\n".join(budget))
    return finish(args.out, budget)


# ---- CTF11: the HTTP subset image ----

CTF_BOARD = b"Pimoroni Tufty 2350 (ZenibaOS CTF)"
CTF_VERSION = "bw-1.29.0-gc-zenibaos-ctf-20261231.1"
# The server is useful only with its transport: znhl_start binds the table,
# znhl_step runs the server, and zn_tcp_listen_open is reachable from the
# image only through that table. The full image has the first symbol and none
# of the others.
CTF_FEATURE_SYMBOLS = (
    ("HTTP server reply", "znx_http_server_reply"),
    ("transport start", "znhl_start"),
    ("transport step", "znhl_step"),
    ("transport stop", "znhl_stop"),
    ("TCP listen leaf", "zn_tcp_listen_open"),
    # CTF12: the radio binding. ctf/ap.py looks at it more closely.
    ("radio binding", "znr_bind"),
    ("radio start", "znrc_start"),
    ("radio step", "znrc_step"),
    ("radio stop", "znrc_stop"),
    # CTF16: znet.udp_listen().
    ("UDP endpoints", "znu_udp_listen_obj"),
    ("UDP step", "znu_step"),
)
# Symbols of what the image leaves out, by the prefix of each source file's
# exported names. The stock mDNS responder of lwIP (mdns_resp_*) is part of
# every image and is not one of these.
CTF_ABSENT_PREFIXES = (
    ("WebSocket", ("znws_", "znx_ws_", "_ZN8zenibaos3net3ffi2ws", "_ZN8zenibaos3net2ws")),
    ("mDNS", ("zn_mdns_",)),
    ("portal", ("znpt_", "znx_portal_", "zn_portal_", "_ZN8zenibaos3net3ffi6portal")),
    ("discovery", ("znd_",)),
    ("WLAN alias", ("znw_",)),
)
CTF_TRANSPORT_OBJECTS = ("znet_http_lwip.c.o", "tcp_listen.c.o")
# Measured on the image of CTF19 with the launcher icon grid (GH03), which adds
# 7,140 bytes. K02 changes nothing here: this image already left the bench
# modules out. K03 and then K10 (HTTP clients wait for a session: 344 bytes of
# flash and 1 byte of HTTP static) were measured on top.
# K04, K05 and K07 on top: firmware use +600 bytes, static SRAM +16 bytes, which
# also leave the GC heap. The scheduler lock around the files lock: firmware use
# +48 bytes. The rate readback diagnostics of the radio: firmware use +200 bytes.
# K06, K08, K09, K11 and the independent launches together: firmware use +3,032
# bytes, static SRAM +352 bytes, GC heap -352 bytes.
# K16 (a stuck app and HOME): firmware use +2,408 bytes, static SRAM +156 bytes,
# GC heap -156 bytes.
# The end of the 40C3 exceptions (the file system lock, the change to the two
# formats and the scan refusal): firmware use +2,360 bytes, static SRAM +12 bytes,
# GC heap -12 bytes.
CTF_PINS = {
    "firmware_use": 1675232,
    "free": 421920,
    "static_sram": 373940,
    "gc_heap": 123720,
    "http_static": 43909,
    "transport_static": 3668,
}
# What this image keeps free (CTF19): the V1 floor of 384 KiB, which is more
# than the reserve of the other native networking images.
CTF_FREE_MIN = FREE_MIN
# The bytes that the image may be short of CTF_FREE_MIN. The audit works
# out the verdict from the image. A change that takes the image below the reserve
# fails until it states here by how many bytes, and in docs/ctf-flash.md why.
CTF_SHORT = 0
# The same words with and without a stated shortfall: the check in default.nix
# looks for them.
CTF_RESERVE_LABEL = "ctf: the image keeps 384 KiB free, less the stated shortfall"
# The frozen modules of the N45 image that this one leaves out (CTF20), because
# nothing in it reaches them. ctf/frozen.py checks that on the sources.
CTF_UNFROZEN = (
    # micropython-lib and asyncio
    "requests/__init__.py", "mip/__init__.py", "ntptime.py", "ssl.py", "webrepl.py",
    "webrepl_setup.py", "urequests.py", "urllib/urequest.py", "umqtt/simple.py",
    "aioble/__init__.py", "aioble/core.py", "aioble/device.py", "aioble/peripheral.py",
    "aioble/server.py", "aioble/central.py", "aioble/client.py", "aioble/l2cap.py",
    "aioble/security.py", "asyncio/__init__.py", "asyncio/core.py", "asyncio/event.py",
    "asyncio/funcs.py", "asyncio/lock.py", "asyncio/stream.py", "uasyncio.py", "datetime.py",
    # the vendor's launcher library and helpers
    "hardware_test.py", "board.py", "easing.py", "fetch.py", "lsm6ds3.py", "pimoroni.py",
    "qwstpad.py", "screenshot.py", "secrets.py", "wifi.py", "badgeware/__init__.py",
    "badgeware/badge.py", "badgeware/filesystem.py", "badgeware/math.py", "badgeware/memory.py",
    "badgeware/rtc.py", "badgeware/state.py", "badgeware/text.py",
)
# The CTF's own frozen modules (CTF19): the store and the mailbox.
CTF_FROZEN = ("zeniba_ctfstore.py", "zeniba_mailbox.py")
# The session table of the HTTP server. It starts as zeros, so it must not
# have a copy in flash.
CTF_SESSION_TABLE = "_ZN8zenibaos3net3ffi11http_server4HTTP"


def ctf_static(elf, rows):
    """The static SRAM of the HTTP server and of its transport, in bytes."""
    return {
        "http_static": object_static(rows, FULL_HTTP_OBJECTS) + symbol_static(elf, FULL_HTTP_RUST),
        "transport_static": object_static(rows, CTF_TRANSPORT_OBJECTS),
    }


def ctf_feature_checks(elf, frozen_ctf, frozen_n45):
    """What the CTF image links, leaves out and freezes, as
    (ok, label, detail) triples."""
    out = []
    for label, sym in CTF_FEATURE_SYMBOLS:
        out.append((sym in elf.symbols, f"ctf: {label} is linked", f"symbol {sym}"))
    for label, prefixes in CTF_ABSENT_PREFIXES:
        present = sorted(n for n in elf.symbols if n.startswith(prefixes))
        out.append((not present, f"ctf: no {label} symbol is linked", f"present {present[:5]}"))
    out.append((not elf.undefined, "ctf: no strong undefined symbol in the ELF",
                f"undefined {sorted(elf.undefined)[:5]}"))
    back = sorted(set(frozen_ctf) & set(CTF_UNFROZEN))
    out.append((not back, "ctf: no frozen module that was left out is back", f"present {back[:5]}"))
    expected = sorted([m for m in frozen_n45 if m not in CTF_UNFROZEN] + list(CTF_FROZEN))
    out.append((sorted(m for m in frozen_ctf if m not in back) == expected
                and set(CTF_UNFROZEN) <= set(frozen_n45),
                "ctf: the other frozen modules are those of the N45 image, the store and the mailbox",
                f"ctf {len(frozen_ctf)}, N45 {len(frozen_n45)}, left out {len(CTF_UNFROZEN)}, "
                f"differing {sorted(set(expected) ^ set(frozen_ctf))[:5]}"))
    return out


def ctf_table_checks(elf):
    """Where the HTTP session table is, as (ok, label, detail) triples."""
    lo, size = elf.section(".bss")
    at = [elf.symbols[n][0] for n in elf.symbols if n.startswith(CTF_SESSION_TABLE)]
    return [(len(at) == 1 and lo <= at[0] < lo + size,
             "ctf: the HTTP session table is in .bss",
             f"at {[hex(a) for a in at]}, .bss is {lo:#x} to {lo + size:#x}")]


def ctf_verdict(measured):
    """The free space against the reserve, in words."""
    distance = measured["free"] - CTF_FREE_MIN
    verdict = reserve_verdict(measured["free"], CTF_FREE_MIN)
    return f"{measured['free']} bytes free, {verdict} the 384 KiB reserve, distance {distance:+d} bytes"


def ctf_pin_checks(measured):
    """The pinned measurements of the CTF image and its distance to the
    reserve as (ok, label, detail) triples. The distance is worked out here."""
    out = []
    for name, value in CTF_PINS.items():
        got = measured[name]
        out.append((got == value, f"ctf: {name} is the pinned measurement",
                    f"measured {got}, pinned {value}"))
    short = max(0, CTF_FREE_MIN - measured["free"])
    out.append((short == CTF_SHORT, CTF_RESERVE_LABEL,
                f"{ctf_verdict(measured)}, stated shortfall {CTF_SHORT}"))
    return out


def ctf_budget_lines(measured, n45):
    """The CTF image against the N45 image, figure by figure."""
    rows = ["== CTF image against the N45 image"]
    for name in CTF_PINS:
        a, b = measured[name], n45[name]
        rows.append(f"{name:<20} ctf {a:>8}  N45 {b:>8}  delta {a - b:+d}")
    rows.append(f"reserve verdict: {ctf_verdict(measured)}")
    return rows


def ctf_main(args):
    """The CTF11 audit: the HTTP subset image against V1 and the N45 image."""
    ctf_uf2 = args.ctf_image / "zenibaos-ctf.uf2"
    ctf_elf_path = args.ctf_image / "zenibaos-ctf.elf"
    ctf_map_path = args.ctf_image / "zenibaos-ctf.elf.map"
    nn_uf2 = args.image / "zenibaos-netnative.uf2"
    nn_elf_path = args.image / "zenibaos-netnative.elf"
    nn_map_path = args.image / "zenibaos-netnative.elf.map"
    cand_uf2 = args.candidate / "zenibaos-v1-candidate.uf2"
    cand_elf_path = args.candidate / "zenibaos-v1-candidate.elf"
    for path in (ctf_uf2, ctf_elf_path, ctf_map_path, nn_uf2, nn_elf_path, nn_map_path, cand_uf2, cand_elf_path):
        check(path.is_file(), f"artifact exists: {path}")
    if failures:
        return finish(args.out)

    # Identity: the image names itself and neither of the other two.
    rc, info = run(["picotool", "info", "-a", str(ctf_uf2)])
    picotool_text.append(f"== ctf: {ctf_uf2}\n{info}")
    check(rc == 0, "picotool info succeeds on the CTF UF2")
    check(re.search(rf"^ version:\s+{re.escape(CTF_VERSION)}\s*$", info, re.M) is not None,
          "ctf: the UF2 names the CTF version string")
    ctf_blob = ctf_elf_path.read_bytes()
    check(CTF_BOARD in ctf_blob, "ctf: the ELF carries the CTF board name")
    check(NN_BOARD not in ctf_blob and V1_BOARD not in ctf_blob,
          "ctf: the ELF carries no netnative or V1 board name")
    others = [v for v in (NN_VERSION, V1_VERSION) if v.encode() in ctf_blob]
    check(not others, "ctf: the ELF carries no netnative or V1 version string", f"present {others}")

    rc, layout_out = run([sys.executable, str(args.layout), "--layout", str(args.layout_header),
                          "--elf", str(ctf_elf_path), "--uf2", str(ctf_uf2),
                          "--elf", str(nn_elf_path), "--uf2", str(nn_uf2)])
    check(rc == 0, "the CTF and N45 images fit the V1 flash layout")
    fw = re.findall(r"firmware use: (\d+) bytes \(.*?\), (\d+) bytes \(\d+ KiB\) free", layout_out)
    check(len(fw) == 2, "layout.py reports one firmware use per image", str(fw))
    if len(fw) != 2:
        return finish(args.out)
    for ok, label, detail in layout_checks(layout_table(args.layout_header.read_text())):
        check(ok, label, detail)

    ctf_sha, nn_sha = sha256(ctf_uf2), sha256(nn_uf2)
    for ok, label, detail in digest_checks(sha256(cand_uf2), ctf_sha) + ctf_digest_checks(ctf_sha):
        check(ok, label, detail)
    check(ctf_sha != nn_sha, "the CTF UF2 digest differs from the N45 digest",
          f"ctf {ctf_sha}, N45 {nn_sha}")

    def measure(elf, facts, map_path, figures):
        use, free = (int(v) for v in figures)
        return {
            "firmware_use": use, "free": free,
            "static_sram": static_sram(facts),
            "gc_heap": facts["symbols"]["__GcHeapEnd"] - facts["symbols"]["__GcHeapStart"],
            **ctf_static(elf, map_input_sections(map_path.read_text())),
        }

    ctf_elf, nn_elf = Elf(ctf_blob), Elf(nn_elf_path.read_bytes())
    ctf_facts, nn_facts = elf_facts(ctf_elf), elf_facts(nn_elf)
    measured = measure(ctf_elf, ctf_facts, ctf_map_path, fw[0])
    n45 = measure(nn_elf, nn_facts, nn_map_path, fw[1])
    try:
        cfg = config(args.source, args.lwip_options)
    except Unresolved as e:
        check(False, "the configuration headers resolve", str(e))
        return finish(args.out)
    for ok, label, detail in (
            budget_checks("ctf", ctf_facts, cfg["lwip"], cfg["tls"], measured["free"], None)
            + ctf_feature_checks(ctf_elf, ctf_facts["frozen"], nn_facts["frozen"])
            + ctf_table_checks(ctf_elf)
            + parse_arena_checks("ctf", ctf_elf)
            + ctf_pin_checks(measured)):
        check(ok, label, detail)
    budget = ctf_budget_lines(measured, n45)
    report.append("")
    report.append(f"ctf UF2  sha256 {ctf_sha}  {ctf_uf2.stat().st_size} bytes")
    report.extend(budget)
    print("\n".join(budget))
    return finish(args.out, budget)


def finish(out_dir, budget=()):
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.txt").write_text("\n".join(report) + "\n")
    (out_dir / "budget.txt").write_text("\n".join(budget) + "\n")
    (out_dir / "picotool.txt").write_text("\n".join(picotool_text))
    return 1 if failures else 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", type=pathlib.Path,
                   help="the netnative image derivation")
    p.add_argument("--candidate", type=pathlib.Path,
                   help="the V1 candidate image derivation")
    p.add_argument("--source", type=pathlib.Path,
                   help="the netnative image's source tree")
    p.add_argument("--candidate-source", type=pathlib.Path,
                   help="the V1 candidate image's source tree")
    p.add_argument("--layout", type=pathlib.Path,
                   help="experiment/storage/layout.py")
    p.add_argument("--layout-header", type=pathlib.Path,
                   help="firmware/storage/zeniba_layout.h")
    p.add_argument("--inputs", type=pathlib.Path,
                   help="the image's Nix-derived input manifest (for --extract-pins)")
    p.add_argument("--netnative-inputs", type=pathlib.Path,
                   help="the netnative image's Nix input manifest (pins + full input set)")
    p.add_argument("--candidate-inputs", type=pathlib.Path,
                   help="the V1 candidate image's Nix input manifest (pins + full input set)")
    p.add_argument("--netnative-attrs", type=pathlib.Path,
                   help="the netnative image's full drvAttrs JSON")
    p.add_argument("--candidate-attrs", type=pathlib.Path,
                   help="the V1 candidate image's full drvAttrs JSON")
    p.add_argument("--allow-list", type=pathlib.Path,
                   help="the exact attribute-line allow-list JSON")
    p.add_argument("--pins", type=pathlib.Path,
                   help="the netnative image's extracted pin manifest")
    p.add_argument("--candidate-pins", type=pathlib.Path,
                   help="the V1 candidate image's extracted pin manifest")
    p.add_argument("--out", type=pathlib.Path)
    p.add_argument("--extract-pins", action="store_true",
                   help="write one image's pin manifest from --elf and --inputs")
    p.add_argument("--elf", type=pathlib.Path,
                   help="the built ELF for --extract-pins")
    p.add_argument("--check-pins", action="store_true",
                   help="compare two pin manifests from --pins and --candidate-pins")
    p.add_argument("--full", action="store_true",
                   help="audit the N81 full image (--full-image) against --image and --candidate")
    p.add_argument("--full-image", type=pathlib.Path,
                   help="the full-feature image derivation for --full")
    p.add_argument("--ctf", action="store_true",
                   help="audit the CTF11 image (--ctf-image) against --image and --candidate")
    p.add_argument("--ctf-image", type=pathlib.Path,
                   help="the HTTP subset image derivation for --ctf")
    p.add_argument("--lwip-options", type=pathlib.Path,
                   help="ctf/znet_ctf_lwip.h, which the --ctf image includes in its lwipopts.h")
    args = p.parse_args()

    if args.full:
        for name in ("full_image", "image", "candidate", "source", "layout", "layout_header", "out"):
            if getattr(args, name) is None:
                p.error(f"--full needs --{name.replace('_', '-')}")
        return full_main(args)

    if args.ctf:
        for name in ("ctf_image", "image", "candidate", "source", "layout", "layout_header",
                     "lwip_options", "out"):
            if getattr(args, name) is None:
                p.error(f"--ctf needs --{name.replace('_', '-')}")
        return ctf_main(args)

    if args.extract_pins:
        if args.elf is None or args.inputs is None:
            p.error("--extract-pins needs --elf and --inputs")
        try:
            sys.stdout.write(format_pins(extract_pins(args.elf, args.inputs)))
        except (OSError, ValueError) as e:
            print(f"pin extraction failed: {e}", file=sys.stderr)
            return 1
        return 0
    if args.check_pins:
        if args.pins is None or args.candidate_pins is None:
            p.error("--check-pins needs --pins and --candidate-pins")
        try:
            nn_pins = parse_pins(args.pins.read_text())
            cand_pins = parse_pins(args.candidate_pins.read_text())
        except (OSError, ValueError) as e:
            print(f"FAIL  the pin manifests are readable  {e}")
            return 1
        results = pin_checks(nn_pins, cand_pins)
        for ok, label, detail in results:
            print(f"{'ok  ' if ok else 'FAIL'}  {label}  {detail}")
        return 0 if all(ok for ok, _, _ in results) else 1
    for name in ("image", "candidate", "source", "candidate_source", "layout",
                 "layout_header", "pins", "candidate_pins",
                 "netnative_inputs", "candidate_inputs",
                 "netnative_attrs", "candidate_attrs", "allow_list", "out"):
        if getattr(args, name) is None:
            p.error(f"--{name.replace('_', '-')} is required")

    nn_uf2 = args.image / "zenibaos-netnative.uf2"
    nn_elf = args.image / "zenibaos-netnative.elf"
    cand_uf2 = args.candidate / "zenibaos-v1-candidate.uf2"
    cand_elf = args.candidate / "zenibaos-v1-candidate.elf"

    for path in (nn_uf2, nn_elf, cand_uf2, cand_elf):
        check(path.is_file(), f"artifact exists: {path}")
    if failures:
        return finish(args.out)

    # Identity: picotool names the image in its UF2.
    nn_rc, nn_info = run(["picotool", "info", "-a", str(nn_uf2)])
    cand_rc, cand_info = run(["picotool", "info", "-a", str(cand_uf2)])
    picotool_text.append(f"== netnative: {nn_uf2}\n{nn_info}")
    picotool_text.append(f"== candidate: {cand_uf2}\n{cand_info}")
    check(nn_rc == 0, "picotool info succeeds on the netnative UF2")
    check(cand_rc == 0, "picotool info succeeds on the candidate UF2")
    check(re.search(rf"^ version:\s+{re.escape(NN_VERSION)}\s*$", nn_info, re.M)
          is not None, "picotool names the netnative version string")
    check(V1_VERSION not in nn_info,
          "netnative UF2 carries no V1 version string")
    check(re.search(rf"^ version:\s+{re.escape(V1_VERSION)}\s*$", cand_info, re.M)
          is not None, "candidate keeps its V1 version string")

    # Identity: the board name lives in the linked ELF.
    nn_blob = nn_elf.read_bytes()
    cand_blob = cand_elf.read_bytes()
    check(NN_BOARD in nn_blob,
          "netnative ELF carries the netnative board name")
    check(V1_BOARD not in nn_blob,
          "netnative ELF carries no V1 board name")
    check(V1_BOARD in cand_blob,
          "candidate ELF carries the V1 board name")
    check(NN_BOARD not in cand_blob,
          "candidate ELF carries no netnative board name")

    # Layout: both images against the V1 flash layout, one run.
    rc, layout_out = run([
        sys.executable, str(args.layout),
        "--layout", str(args.layout_header),
        "--elf", str(nn_elf), "--uf2", str(nn_uf2),
        "--elf", str(cand_elf), "--uf2", str(cand_uf2),
    ])
    check(rc == 0, "both images fit the V1 flash layout")
    fw = [(int(u), int(f)) for u, f in
          re.findall(r"firmware use: (\d+) bytes \(.*?\), (\d+) bytes \(\d+ KiB\) free", layout_out)]
    uses = [u for u, _ in fw]
    check(len(uses) == 2, "layout.py reports one firmware use per image",
          str(uses))
    if len(uses) == 2:
        check(uses[0] > 0, "netnative firmware use is reported", f"{uses[0]} bytes, candidate {uses[1]} bytes")
    layout = layout_table(args.layout_header.read_text())
    for ok, label, detail in layout_checks(layout):
        check(ok, label, detail)

    # V1 digest stability: the candidate still builds the qualified
    # image, and the rename produces a different digest.
    nn_sha, cand_sha = sha256(nn_uf2), sha256(cand_uf2)
    for ok, label, detail in digest_checks(cand_sha, nn_sha):
        check(ok, label, detail)

    # The reviewed allow file holds both the rule B line entries and the
    # input allow-list (content-pinned sources and exact reference
    # derivations).
    allow = None
    input_allow = None
    try:
        allow_text = args.allow_list.read_text()
    except OSError as e:
        check(False, "the allow-list is readable", str(e))
        allow_text = None
    if allow_text is not None:
        try:
            allow = parse_allow_list(allow_text)
        except ValueError as e:
            check(False, "the derivation attribute allow-list is readable", str(e))
        try:
            input_allow = parse_input_allow(allow_text)
        except ValueError as e:
            check(False, "the input allow-list is readable", str(e))

    # Input sets: each image's full derivation input graph, pins present
    # in both images by exact reference drvPath/outPath, netnative-only
    # inputs on the explicit allow-list (sources by content SHA-256,
    # derivations by exact repo-built reference drvPath), and V1-only
    # inputs reported.
    try:
        nn_inputs = parse_input_manifest(args.netnative_inputs.read_text())
        cand_inputs = parse_input_manifest(args.candidate_inputs.read_text())
        inputs_parsed = True
    except (OSError, ValueError) as e:
        check(False, "the image input manifests are readable", str(e))
        nn_inputs = cand_inputs = {"pins": {}, "drvs": set(), "sources": set(), "refs": {}}
        inputs_parsed = False
    if inputs_parsed and nn_inputs["pins"] and cand_inputs["pins"] and input_allow is not None:
        for ok, label, detail in input_checks(nn_inputs, cand_inputs, input_allow):
            check(ok, label, detail)

    # Pins: the SDK and dependency pins are extracted from each built ELF
    # and each image's input manifest, compared and reported below.
    try:
        nn_pins = parse_pins(args.pins.read_text())
        cand_pins = parse_pins(args.candidate_pins.read_text())
    except (OSError, ValueError) as e:
        check(False, "the pinned-source manifests are readable", str(e))
        nn_pins, cand_pins = {}, {}
    for ok, label, detail in pin_checks(nn_pins, cand_pins):
        check(ok, label, detail)

    # Rule B: every added or removed line in every differing drvAttrs
    # attribute is reported and must match an exact (attribute, line)
    # allow-list entry with a reason and count. Store-path hashes are
    # normalized narrowly before both diffing and allow-list lookup. An
    # empty manifest is a failure, not a skipped diff.
    try:
        nn_attrs = parse_drv_attrs(args.netnative_attrs.read_text())
        cand_attrs = parse_drv_attrs(args.candidate_attrs.read_text())
        attrs_parsed = True
    except (OSError, ValueError) as e:
        check(False, "the image drvAttrs manifests are readable", str(e))
        nn_attrs, cand_attrs = {}, {}
        attrs_parsed = False
    attr_entries, attr_summaries = ([], [])
    if attrs_parsed and allow is not None:
        attr_entries, attr_summaries, b_results = drv_attr_checks(
            nn_attrs, cand_attrs, allow)
        for ok, label, detail in b_results:
            check(ok, label, detail)
    elif attrs_parsed and (not nn_attrs or not cand_attrs):
        check(False, "the image drvAttrs manifests are non-empty",
              f"netnative {len(nn_attrs)} attrs, candidate {len(cand_attrs)} attrs")

    # Size: the rename only shrinks identity strings.
    nn_elf_size, cand_elf_size = nn_elf.stat().st_size, cand_elf.stat().st_size
    delta = cand_elf_size - nn_elf_size
    # N45 wires the native service in, so the image is no longer the
    # candidate with a new name and its size is not bounded by it. The
    # partition check above and FREE_MIN below bound it; the parity audit
    # (N46) owns the comparison. The sizes are reported.
    check(nn_elf_size > 0 and nn_uf2.stat().st_size > 0, "netnative ELF and UF2 are not empty")

    # Budget (N06) and final module audit (N46): both images, then the
    # netnative deltas.
    nn_elf, cand_elf = Elf(nn_blob), Elf(cand_blob)
    nn_facts, cand_facts = elf_facts(nn_elf), elf_facts(cand_elf)
    for ok, label, detail in (target_checks("netnative", args.source, nn_elf.symbols)
                              + target_checks("candidate", args.candidate_source,
                                              cand_elf.symbols)
                              + module_checks("netnative", nn_elf, nn_facts["frozen"],
                                              cand_facts["frozen"])
                              + parse_arena_checks("netnative", nn_elf)):
        check(ok, label, detail)
    try:
        nn_cfg, cand_cfg = config(args.source), config(args.candidate_source)
    except Unresolved as e:
        check(False, "the configuration headers resolve", str(e))
        return finish(args.out)
    nn_free, cand_free = (fw[0][1], fw[1][1]) if len(fw) == 2 else (None, None)
    for ok, label, detail in (budget_checks("netnative", nn_facts, nn_cfg["lwip"], nn_cfg["tls"], nn_free,
                                             FREE_MIN_NETNATIVE)
                              + budget_checks("candidate", cand_facts, cand_cfg["lwip"],
                                              cand_cfg["tls"], cand_free, FREE_MIN)
                              + frozen_checks(nn_facts["frozen"], cand_facts["frozen"])):
        check(ok, label, detail)
    budget = budget_lines(nn_facts, cand_facts, nn_cfg, cand_cfg, nn_free, cand_free,
                          *(uses if len(uses) == 2 else (None, None)))
    budget.extend(input_lines(nn_inputs, cand_inputs, input_allow or {}))
    budget.extend(pin_lines(nn_pins))
    budget.extend(attr_diff_lines(attr_entries, attr_summaries))
    budget.extend(layout_lines(layout))
    for name, (value, _, _) in TARGET_MACROS.items():
        budget.append(f"target macro {name} = {value} (source rules and ELF checked)")

    report.append("")
    report.append(f"candidate UF2  sha256 {cand_sha}  {cand_uf2.stat().st_size} bytes")
    report.append(f"netnative UF2  sha256 {nn_sha}  {nn_uf2.stat().st_size} bytes")
    report.append(f"candidate ELF  {cand_elf_size} bytes")
    report.append(f"netnative ELF  {nn_elf_size} bytes  ({-delta:+d} bytes against the candidate)")
    if len(uses) == 2:
        report.append(f"firmware use    netnative {uses[0]} bytes, candidate {uses[1]} bytes")
    report.append("")
    report.extend(budget)
    print("\n".join(budget))

    return finish(args.out, budget)


if __name__ == "__main__":
    sys.exit(main())
