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
  * SDK and dependency pins (MicroPython, pico-sdk, lwIP, Mbed TLS and
    cyw43-driver) derived independently for each image from that image
    derivation's own input graph, matched to the reference pins, recording
    each revision, input derivation and source store path; the version
    identifiers each built ELF embeds (MicroPython banner/upstream
    version, Pico SDK binary info, Mbed TLS version, cyw43 firmware ID)
    are kept as additional evidence, compared and reported;
  * dependency patches and non-patch source edits applied on top of the
    pinned inputs, listed per image from its build scripts with a reason,
    and checked against an explicit allow-list so any unlisted patch or
    edit fails;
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
SDK or dependency input pin differs from V1; or when a dependency patch
or source edit is not in the explicit allow-list.

Writes report.txt, budget.txt and picotool.txt to --out. Exits 1 on
any failed check. The runtime library and the Arm/soft-float ABI belong
to the abiCheck target, not this audit.
"""

import argparse
import hashlib
import pathlib
import re
import struct
import subprocess
import sys

# The current-build table of docs/v1-qualification.md records this UF2
# digest for the V1 candidate. The frozen sources must keep building it.
V1_UF2_SHA256 = "4b10b217c03ac8934a3f2bb691ad135f87fbf753d521f879d62803f2a8f1deeb"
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
# this image only. The wired image keeps 338,316 bytes free after the V1
# Python service, its lab drivers and its C module are gone, 77,460 bytes less
# than the candidate (free 415,776). 320 KiB is 64 KiB under the V1 floor. It
# is not the tightest round figure: 330 KiB would still pass but leave 532
# bytes, no room for any later row. 320 KiB leaves 10,636 bytes (3.2%), so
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

# Explicit allow-list of patches applied to dependency trees by either
# image's build scripts, with the reason each one is intentional. A patch
# not named here fails the audit. Non-dependency patches are listed too so
# that an unknown patch cannot hide in the scripts.
PATCH_ALLOW = {
    "pico-sdk-crt0-startup-rosc.patch": (
        "pico-sdk", "vendor reference build: Pico SDK crt0 startup/ROSC fix (both images)"),
    "cyw43-driver-bounded-auth-retry.patch": (
        "cyw43-driver", "vendor reference build: cyw43-driver bounded auth retry (both images)"),
    "micropython-manifest-sorted-walk.patch": (
        "micropython", "reference build: frozen module manifest sorted walk (both images)"),
    "modlwip-nonblocking-send.patch": (
        "micropython", "P07: non-blocking TCP send under lwIP queue pressure returns EAGAIN"),
    "rp2-flash-service.patch": (
        "micropython", "S02: route rp2 flash erase/program through the storage service"),
    "tinyusb-msc-sense.patch": (
        "tinyusb", "S02: USB MSC keeps its sense and per-command state"),
    "rp2-usb-disk.patch": (
        "micropython", "S05: gate rp2.Flash and expose USB disk mode"),
    "tinyusb-msc-range.patch": (
        "tinyusb", "S05: bounds-check READ10/WRITE10 ranges before data moves"),
    "vfs-fat-close-invalidates.patch": (
        "micropython", "S06: close a FAT file even when f_close fails"),
    "lwip-dns-flush.patch": (
        "lwip", "N23: flush the lwIP DNS table on an interface epoch change (netnative only)"),
    "n45-shell-native-service.patch": (
        None, "N45: frozen zeniba_shell.py adaptation, not a dependency"),
    "n45-volumes-attach.patch": (
        None, "N45: frozen zeniba_volumes.py adaptation, not a dependency"),
}

# Explicit allow-list of non-patch source edits applied to a dependency
# tree, keyed by (dependency, path relative to that dependency's tree),
# with the reason. A source edit not named here fails the audit.
SOURCE_EDIT_ALLOW = {
    ("micropython", "ports/rp2/main.c"): (
        "P04: call zeniba_soft_reset_begin at soft_reset_exit and zeniba_vm_ready after mp_init"),
    ("micropython", "ports/rp2/msc_disk.c"): (
        "S05: replace msc_disk.c with the USB disk mode source"),
    ("pico-sdk", "src/rp2_common/pico_multicore/include/pico/multicore.h"): (
        "S02: force multicore_fifo_push_blocking_inline inline so the lockout victim stays in RAM"),
}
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
        for sh in raw:
            if sh[1] != 2:  # SHT_SYMTAB
                continue
            strtab = raw[sh[6]][4]
            for off in range(sh[4], sh[4] + sh[5], 16):
                st_name, value, size, info, _, shndx = struct.unpack_from("<IIIBBH", blob, off)
                if st_name:
                    self.symbols.setdefault(self._cstr(strtab + st_name), (value, size))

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


def parse_input_pins(text):
    """{name: (rev, input drv, input store path)} from the Nix manifest
    derived from the image derivation's own input graph."""
    pins = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) != 4 or not all(parts):
            raise ValueError(f"malformed input pin line: {line!r}")
        if parts[0] in pins:
            raise ValueError(f"duplicate input pin line: {line!r}")
        pins[parts[0]] = (parts[1], parts[2], parts[3])
    missing = [n for n in PIN_NAMES if n not in pins]
    if missing:
        raise ValueError(f"input pin manifest lacks {missing}")
    return pins


def extract_pins(elf_path, inputs):
    """The actual pin manifest of one built image: {name: (rev, input drv,
    input store path, embedded ELF identifier)}. The input fields come
    from the image derivation's own input graph; the ELF evidence is read
    from the built image."""
    elf = Elf(pathlib.Path(elf_path).read_bytes())
    evidence = pin_elf_evidence(elf)
    pins = parse_input_pins(pathlib.Path(inputs).read_text())
    return {name: (pins[name][0], pins[name][1], pins[name][2], evidence[name])
            for name in PIN_NAMES}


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


def _strip_nix_hash(base):
    return re.sub(r"^[0-9a-z]{32}-", "", base)


def _resolve_vars(text, variables):
    out = text
    for _ in range(6):
        new = re.sub(
            r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)",
            lambda m: variables.get(m.group(1) or m.group(2), m.group(0)), out)
        if new == out:
            break
        out = new
    return out


def _script_lines(text):
    """Join shell backslash continuations and drop blank lines."""
    lines, buf = [], ""
    for raw in text.splitlines():
        if raw.rstrip().endswith("\\"):
            buf += raw.rstrip()[:-1] + " "
            continue
        line = (buf + raw).strip()
        buf = ""
        if line:
            lines.append(line)
    if buf.strip():
        lines.append(buf.strip())
    return lines


def dep_of_path(path):
    p = path.strip("'\"")
    if "lib/pico-sdk" in p or p.startswith("pico-sdk/") or p == "pico-sdk":
        return "pico-sdk"
    if "lib/cyw43-driver" in p or p.startswith("cyw43-driver/") or "cyw43-driver" in p:
        return "cyw43-driver"
    if "lib/lwip" in p or p.startswith("lwip/") or p == "lwip" or "lwip" in p:
        return "lwip"
    if "lib/mbedtls" in p or p.startswith("mbedtls/") or "mbedtls" in p:
        return "mbedtls"
    if "lib/tinyusb" in p or p.startswith("tinyusb/") or "tinyusb" in p:
        return "tinyusb"
    if p.startswith("micropython/") or p == "micropython" or p.startswith("$mp/") or p == "$mp":
        return "micropython"
    return None


def dep_rel(dep, path):
    p = path.strip("'\"")
    if dep == "micropython":
        m = re.search(r"(?:^|/)micropython/(.*)$", p)
        return m.group(1) if m else p
    marker = f"micropython/lib/{dep}/"
    if marker in p:
        return p.split(marker, 1)[1]
    marker = f"lib/{dep}/"
    if marker in p:
        return p.split(marker, 1)[1]
    return p


def parse_edit_script(text):
    """The patches and non-patch source edits applied by one image's build
    script, with allow-list status. Returns a list of entry dicts."""
    lines = _script_lines(text)
    variables = {}
    for line in lines:
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
        if m and not line.startswith(("if ", "then ", "for ", "while ")):
            variables[m.group(1)] = _resolve_vars(m.group(2), variables)
    patches, edits = [], []
    for line in lines:
        if line.startswith("#"):
            continue
        if re.search(r"(^|[;&|]\s*)patch(\s|$)", line):
            m = re.search(r"<\s*(\S+)", line)
            if not m:
                continue
            raw_patch = m.group(1).strip("'\"")
            name = _strip_nix_hash(raw_patch.rstrip("/").split("/")[-1])
            tm = re.search(r"-d\s+(\"[^\"]+\"|'[^']+'|\S+)", line)
            if tm:
                target = tm.group(1).strip("'\"")
            else:
                rest = line.split("patch", 1)[1]
                toks = [t for t in rest.split() if not t.startswith("-") and t != "<"]
                target = toks[0] if toks else ""
            target_res = _resolve_vars(target, variables)
            dep = dep_of_path(target_res)
            if dep is None:
                dep = dep_of_path(_resolve_vars(line, variables))
            allow = PATCH_ALLOW.get(name)
            if allow is not None:
                adep, reason = allow
                dep = adep
                allowed = True
            else:
                allowed = False
                reason = "not in PATCH_ALLOW"
            patches.append({"type": "patch", "name": name, "dep": dep,
                            "reason": reason, "allowed": allowed})
            continue
        is_sed = re.search(r"(^|[;&|]\s*|&&\s*)sed\b[^\n]*\s-i(\s|$)", line)
        is_install = re.search(r"(^|[;&|]\s*|&&\s*)install\b", line)
        is_sub = re.search(r"(^|[;&|]\s*|&&\s*)substituteInPlace\b", line)
        is_cp = re.search(r"(^|[;&|]\s*|&&\s*)cp\b", line)
        if not (is_sed or is_install or is_sub or is_cp):
            continue
        if is_sub:
            rest = line.split("substituteInPlace", 1)[1].strip()
            toks = [t for t in rest.split() if not t.startswith("--")]
            target = toks[0] if toks else ""
        elif is_sed:
            target = line.split()[-1]
        elif is_install:
            toks = [t for t in line.split() if not t.startswith("-")]
            target = toks[-1] if toks else ""
        else:
            target = line.split()[-1]
        target_res = _resolve_vars(target, variables)
        dep = dep_of_path(target_res)
        if dep is None:
            continue
        rel = dep_rel(dep, target_res)
        reason = SOURCE_EDIT_ALLOW.get((dep, rel))
        edits.append({"type": "source-edit", "name": f"{dep}:{rel}", "dep": dep,
                      "target": rel, "reason": reason or "not in SOURCE_EDIT_ALLOW",
                      "allowed": reason is not None})
    seen, unique_edits = set(), []
    for e in edits:
        if e["name"] in seen:
            continue
        seen.add(e["name"])
        unique_edits.append(e)
    return patches + unique_edits


def edit_checks(tag, edits):
    """Fail any dependency patch or source edit not in the explicit
    allow-list."""
    out = []
    for e in edits:
        if e["allowed"]:
            continue
        if e["type"] == "patch":
            if e["dep"] is not None:
                label = f"{tag}: dependency patch {e['name']} is allow-listed"
            else:
                label = f"{tag}: patch {e['name']} is allow-listed"
        else:
            label = f"{tag}: dependency source edit {e['name']} is allow-listed"
        out.append((False, label, e["reason"]))
    return out


def edit_lines(nn_edits, cand_edits):
    """Per-image dependency patches and source edits as report rows."""
    rows = ["== dependency patches and source edits (from each image's build scripts)"]
    for tag, edits in (("netnative", nn_edits), ("candidate", cand_edits)):
        rows.append(f"{tag}:")
        if not edits:
            rows.append("  none")
        for e in edits:
            dep = e["dep"] if e["dep"] is not None else "non-dependency"
            status = e["reason"] if e["allowed"] else "NOT ALLOW-LISTED"
            rows.append(f"  {e['type']:<11} {e['name']}  [{dep}]  {status}")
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


def config(source):
    """The lwIP and TLS values from one image source tree."""
    root = source / "micropython"
    target = {n: str(v) for n, (v, _, _) in TARGET_MACROS.items()}
    lwip_defs = preprocess(root, LWIP_HEADERS, target)
    tls_defs = preprocess(root, TLS_HEADERS, target)
    return {"lwip": values(lwip_defs, LWIP_REPORT), "tls": values(tls_defs, TLS_REPORT)}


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
                   help="the image's Nix-derived dependency input manifest (for --extract-pins)")
    p.add_argument("--netnative-script", type=pathlib.Path,
                   help="the netnative build scripts (reference build root + postUnpack)")
    p.add_argument("--candidate-script", type=pathlib.Path,
                   help="the candidate build scripts (reference build root + postUnpack)")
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
    args = p.parse_args()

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
                 "netnative_script", "candidate_script", "out"):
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

    # Pins: the SDK and dependency pins are extracted from each built ELF
    # and each image's own source tree, compared and reported below.
    try:
        nn_pins = parse_pins(args.pins.read_text())
        cand_pins = parse_pins(args.candidate_pins.read_text())
    except (OSError, ValueError) as e:
        check(False, "the pinned-source manifests are readable", str(e))
        nn_pins, cand_pins = {}, {}
    for ok, label, detail in pin_checks(nn_pins, cand_pins):
        check(ok, label, detail)

    # Dependency patches and source edits: listed per image and checked
    # against the explicit allow-list.
    try:
        nn_edits = parse_edit_script(args.netnative_script.read_text())
        cand_edits = parse_edit_script(args.candidate_script.read_text())
    except OSError as e:
        check(False, "the image build scripts are readable", str(e))
        nn_edits, cand_edits = [], []
    for ok, label, detail in (edit_checks("netnative", nn_edits)
                              + edit_checks("candidate", cand_edits)):
        check(ok, label, detail)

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
                                              cand_facts["frozen"])):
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
    budget.extend(pin_lines(nn_pins))
    budget.extend(edit_lines(nn_edits, cand_edits))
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
