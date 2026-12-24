#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact checks for the ZenibaOS V1 candidate image (task U05).

Inspects the built ELF and UF2 without running them and compares them with
the U01 launcher image they extend and with the U02, U03 and U04 images
that each freeze a part of the same extensions:

  * identity: board name and version string;
  * layout: the S02 layout tool on all five images, firmware growth and
    the free space left (size_budget(), docs/size-budget.md);
  * the frozen code is the tested source: every string constant of the
    five extension modules, of the settings pages and what they import,
    of zeniba_shell.py and of the three P08 gate modules (so the bench can repeat P08 on this image) is in the image, and
    every name in the shell's EXTENSIONS tuple is frozen (the image build
    already fails unless the frozen zeniba_shell.py is U01's byte for byte);
  * settings pages: of the modules zeniba_prefs names in PAGES exactly the
    ones given here are frozen, and no other module of ours is;
  * HF16: mp_parse_set_arena() is a bare return, so the parser takes no
    shared arena, and U01's has a body, so the check can fail;
  * no function changed size but the parser's in ALLOW and none was added,
    and static SRAM is U01's less PARSE_ARENA_SRAM;
  * HF15: tinyusb's CDC interface carries the 2048-byte TX FIFO, so the
    boot log survives until the host opens the USB console;
  * the candidate's growth over U01 is the U02, U03 and U04 images' growth
    added up, within SLACK bytes, so it adds nothing they do not;
  * the reference apps the bench installs: each Python file compiles, the
    worker's app.json names its entry and service, and their sha256 digests
    are pinned: the audit fails if a file's digest differs from APP_SHA256;
  * glyph coverage: every character of the shell's and the extensions'
    string constants, and of the S04 fixture's package and manifest names,
    is a letter, a digit or has a glyph in the clockface font table.

Writes report.txt, memory.txt, apps.txt, layout.txt and picotool.txt to
--out. Any failed check exits 1.
"""

import argparse
import ast
import hashlib
import importlib.util
import json
import os
import re
import string
import subprocess
import sys

FLASH_START = 0x10000000
FIRMWARE_END = 0x10200000
TAG = "v1-candidate"
NAME = "zenibaos-v1-candidate"
BOARD = b"Pimoroni Tufty 2350 (ZenibaOS V1 candidate)"
EXT = ("zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power")
TASKS = ("zenibaos-u02-procman", "zenibaos-u03-settings", "zenibaos-u04-refapps")
# Frozen modules that are not in the shell's EXTENSIONS: the settings pages
# of zeniba_prefs.PAGES that this image has, and what they import.
PAGES = ("zeniba_display", "zeniba_wifi_page", "zeniba_power_page", "zeniba_time_page",
         "zeniba_profile", "zeniba_system")  # in zeniba_prefs.PAGES order
LIBS = PAGES + ("zeniba_keyboard", "zeniba_device")
APPS = ("apps/clock/main.py", "apps/minutely/app.json", "apps/minutely/worker.py")
# The digests docs/v1-qualification.md records; a change to apps/ must
# update both, or the audit fails.
APP_SHA256 = {
    "apps/clock/main.py": "864b73ff46dcbc98c56ce2b0b8a05a9154012730b5ed51545343383cf6bcef20",
    "apps/minutely/app.json": "c26b38842266c38d122db691b3d6f24d01d6be2f0484772fc473c22d0e75c88e",
    "apps/minutely/worker.py": "e48ae9f2f5caeff7faf5134f3b1be523861e9c23718a08c1a62b4f6e16aa9165",
}
# Functions allowed to differ in size from U01: HF16's empty setter, and the
# parser functions that lose their arena paths once no buffer can be set.
PARSE_ARENA = "mp_parse_set_arena"
ALLOW = (PARSE_ARENA, "build_tuple_from_stack", "mp_parse", "mp_parse_gc_scan_arena", "parser_alloc")
# The static SRAM that HF16 saves against U01: the arena paths and variables.
PARSE_ARENA_SRAM = 120
# Thumb "bx lr": the body of an empty function.
RETURN_ONLY = b"\x70\x47"
# Firmware size budget (docs/size-budget.md): what this image may add over
# U01, and what its firmware partition must keep free.
GROWTH_MAX = 96 * 1024
FREE_MIN = 384 * 1024
# Alignment and the frozen string pool differ a little once the five
# modules share one image; anything larger means other code changed.
SLACK = 256
# HF15: tinyusb's _cdcd_itf with the 2048-byte CDC TX FIFO P04 sets in the
# board header (the 256-byte default gives 604 bytes).
CDC_ITF_BYTES = 604 + 2048 - 256


def size_budget(grow, free):
    """The firmware size checks as (passed, message) pairs: grow is the
    firmware use this image adds over U01, free the bytes left in its
    firmware partition, both as layout.py measures them."""
    return [(0 < grow <= GROWTH_MAX, "frozen bytecode added: %+d bytes, at most %d" % (grow, GROWTH_MAX)),
            (free >= FREE_MIN, "firmware partition keeps %d bytes free, at least %d" % (free, FREE_MIN))]


def returns_at_once(sections, data, symbol):
    """True when the function symbol (address, size, ...) is a bare return.
    sections is p07's (address, file offset, size) list, data the ELF."""
    if symbol is None or symbol[1] != len(RETURN_ONLY):
        return False
    addr = symbol[0] & ~1
    for start, offset, size in sections:
        if start <= addr and addr + len(RETURN_ONLY) <= start + size:
            return data[offset + addr - start:offset + addr - start + len(RETURN_ONLY)] == RETURN_ONLY
    return False


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def font_chars(path):
    """The characters with a glyph in the font[] table of a clockface.c."""
    with open(path) as f:
        m = re.search(r"font\[\]\s*=\s*\{(.*?)\n\};", f.read(), re.S)
    chars = set()
    for lit in re.findall(r"\{'((?:\\.|[^\\'])*)',\s*\{[^}]*\}\}", m.group(1)):
        chars.add(lit.encode("ascii").decode("unicode_escape"))
    return chars


def fixture_labels(path):
    """The package folder and manifest names the S04 discovery fixture uses."""
    with open(path) as f:
        tree = ast.parse(f.read())
    labels = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            labels.update(re.findall(r"^apps/([^/]+)/", node.value))
            labels.update(re.findall(r'"name":\s*"([^"]*)"', node.value))
    return sorted(labels)


def drawn_constants(path):
    """Every string constant of a module except docstrings. Unlike the
    image check's string_constants() it keeps short ones: the launcher's
    "!" tag and the "'%s'" quotes are what the badge drew as blocks."""
    with open(path) as f:
        tree = ast.parse(f.read())
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docs.add(id(first.value))
    return sorted({n.value for n in ast.walk(tree)
                   if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs})


def glyph_gaps(strings, font):
    """Characters of strings that are neither a letter, a digit nor a glyph.
    A newline only separates the lines the shell draws, so it needs none."""
    allowed = set(string.ascii_letters) | set(string.digits) | set(font) | {"\n"}
    return sorted({c for s in strings for c in s if c not in allowed})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True)
    p.add_argument("--u01", required=True)
    p.add_argument("--tasks", nargs=3, required=True, help="the U02, U03 and U04 images")
    p.add_argument("--layout", required=True, help="experiment/storage/layout.py")
    p.add_argument("--layout-header", required=True)
    p.add_argument("--p07-audit", required=True)
    p.add_argument("--s05-audit", required=True)
    p.add_argument("--shell", required=True, help="experiment/launcher/zeniba_shell.py")
    p.add_argument("--ui", required=True, help="experiment/launcher/zeniba_ui.py")
    p.add_argument("--modules", nargs=5, required=True, help="the five extension sources")
    p.add_argument("--libs", nargs=len(LIBS), required=True, help="the LIBS sources, in that order")
    p.add_argument("--apps", nargs=3, required=True, help="the reference app files, in APPS order")
    p.add_argument("--p08", nargs=3, required=True, help="zeniba_p08.py, zeniba_p08_apps.py, zeniba_p08_trace.py")
    p.add_argument("--font", required=True, help="experiment/board-services/src/clockface.c")
    p.add_argument("--labels", required=True, help="the S04 discovery fixture")
    p.add_argument("--out", required=True)
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    aud = load_module("p07_audit", a.p07_audit)
    s05a = load_module("s05_audit", a.s05_audit)
    expect, run = aud.expect, aud.run

    base = os.path.join(a.image, NAME)
    u01 = os.path.join(a.u01, "zenibaos-u01-launcher")
    tasks = [os.path.join(d, n) for d, n in zip(a.tasks, TASKS)]
    for ext in (".uf2", ".elf", ".elf.map", ".dis"):
        expect(os.path.isfile(base + ext), "image has %s" % ext)
    elf, uf2 = base + ".elf", base + ".uf2"
    with open(uf2, "rb") as f:
        raw = f.read()
    digest = hashlib.sha256(raw).hexdigest()
    with open(u01 + ".uf2", "rb") as f:
        u01_digest = hashlib.sha256(f.read()).hexdigest()

    # ---- identity and layout ----
    info = run("picotool", "info", "-a", uf2)
    with open(os.path.join(a.out, "picotool.txt"), "w") as f:
        f.write(info)
    expect("zenibaos-" + TAG in info, "UF2 version string names the V1 candidate")
    with open(elf, "rb") as f:
        blob = f.read()
    expect(BOARD in blob and b"(ZenibaOS U01 launcher)" not in blob, "board name identifies the image")
    cmd = [sys.executable, "-I", a.layout, "--layout", a.layout_header]
    for b in [base, u01] + tasks:
        cmd += ["--elf", b + ".elf", "--uf2", b + ".uf2"]
    lay = subprocess.run(cmd, capture_output=True, text=True)
    with open(os.path.join(a.out, "layout.txt"), "w") as f:
        f.write(lay.stdout + lay.stderr)
    expect(lay.returncode == 0, "layout.py: this image, U01, U02, U03 and U04 fit the V1 layout")
    fw = [(int(u), int(f)) for u, f in
          re.findall(r"firmware use: (\d+) bytes \(.*?\), (\d+) bytes \(\d+ KiB\) free", lay.stdout)]
    uses = [u for u, _ in fw]
    expect(len(uses) == 5, "layout.py reports all five images' firmware use (%r)" % uses)

    # ---- frozen sources ----
    with open(a.shell) as f:
        shell_src = f.read()
    m = re.search(r"^EXTENSIONS = \(([^)]*)\)", shell_src, re.M)
    names = tuple(re.findall(r'"([a-z_]+)"', m.group(1))) if m else ()
    expect(names == EXT, "the shell's EXTENSIONS are the five V1 extensions (%r)" % (names,))
    for name in EXT + LIBS + ("zeniba_shell", "zeniba_ui"):
        expect(name.encode() + b".py\0" in blob, "frozen module %s.py" % name)
    with open(a.modules[EXT.index("zeniba_prefs")]) as f:
        m = re.search(r"^PAGES = \(([^)]*)\)", f.read(), re.M)
    pages = tuple(re.findall(r'"([a-z_]+)"', m.group(1))) if m else ()
    frozen = tuple(n for n in pages if n.encode() + b".py\0" in blob)
    expect(frozen == PAGES, "of the settings pages %r exactly %r are frozen (%r)" % (pages, PAGES, frozen))
    with open(u01 + ".elf", "rb") as f:
        base_mods = set(re.findall(rb"\b(zeniba_[a-z0-9_]+)\.py\0", f.read()))
    new = sorted(n.decode() for n in set(re.findall(rb"\b(zeniba_[a-z0-9_]+)\.py\0", blob)) - base_mods)
    expect(new == sorted(EXT + LIBS), "the modules added to U01's are the extensions and LIBS (%r)" % (new,))
    # The P08 gate is still frozen, so the bench can repeat it on this image.
    for path in list(a.modules) + list(a.libs) + [a.shell] + list(a.p08):
        consts = s05a.string_constants(path)
        missing = [c for c in consts if c.encode() not in blob]
        expect(consts and not missing, "%s: all %d string constants are in the image (missing %r)"
               % (os.path.basename(path).split("-", 1)[-1], len(consts), missing[:3]))
    # Every character the shell and extensions draw, and every package or
    # manifest name the S04 fixture uses, must be displayable by the font.
    drawn = []
    for path in [a.shell, a.ui] + list(a.modules) + list(a.libs):
        drawn += drawn_constants(path)
    labels = fixture_labels(a.labels)
    skipped = [l for l in labels if not l.isascii()]
    gaps = glyph_gaps(drawn + [l for l in labels if l.isascii()], font_chars(a.font))
    expect(not gaps, "every character the shell and extensions draw has a glyph (missing %r)" % gaps)
    shell_sha = hashlib.sha256(shell_src.encode()).hexdigest()

    # ---- HF16: no shared parser arena ----
    with open(u01 + ".elf", "rb") as f:
        u01_blob = f.read()
    for elf_path, data, want, what in ((elf, blob, True, "the parser takes no shared arena (%s is a bare return)"),
                                       (u01 + ".elf", u01_blob, False, "U01's parser still takes one (%s has a body)")):
        sym = s05a.symbols(elf_path, run).get(PARSE_ARENA)
        expect(sym is not None and returns_at_once(aud.sections(elf_path), data, sym) is want, what % PARSE_ARENA)

    # ---- nothing else changed ----
    mine = {n: v[1] for n, v in s05a.symbols(elf, run).items()}
    theirs = {n: v[1] for n, v in s05a.symbols(u01 + ".elf", run).items()}
    fset = set()
    for line in run("arm-none-eabi-nm", "-S", "--defined-only", elf).splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[2] in "tTwW":
            fset.add(parts[3])
    common = sorted(set(mine) & set(theirs))
    fdiff = [n for n in common if mine[n] != theirs[n] and n in fset and n not in ALLOW]
    expect(len(common) > 1000 and not fdiff,
           "%d symbols in both images; no function changed size but HF16's %s (%s)" % (len(common), ", ".join(ALLOW), fdiff[:6]))
    added = sorted(n for n in set(mine) - set(theirs) if n in fset)
    expect(not added, "no function added (%s)" % added[:6])
    mine_s, theirs_s = aud.section_sizes(elf), aud.section_sizes(u01 + ".elf")
    lines = ["image sha256 %s (%d bytes)" % (digest, len(raw)), "u01 image sha256 %s" % u01_digest,
             "zeniba_shell.py sha256 %s" % shell_sha,
             "fixture labels not checked against the font (non-ASCII): %r" % skipped]
    for sec in (".text", ".rodata", ".data", ".bss", ".uninitialized_data"):
        m_, t_ = mine_s.get(sec, (0, 0))[1], theirs_s.get(sec, (0, 0))[1]
        lines.append("%-22s u01=%8d %s=%8d delta=%+d" % (sec, t_, TAG, m_, m_ - t_))
    ram = (".data", ".bss", ".uninitialized_data")
    static = sum(mine_s.get(s, (0, 0))[1] for s in ram)
    static_u01 = sum(theirs_s.get(s, (0, 0))[1] for s in ram)
    lines.append("static SRAM: u01=%d %s=%d delta=%+d" % (static_u01, TAG, static, static - static_u01))
    if len(uses) == 5:
        grow = uses[0] - uses[1]
        parts = [u - uses[1] for u in uses[2:]]
        lines.append("firmware partition use: %s=%d u01=%d delta=%+d, %d bytes free"
                     % (TAG, uses[0], uses[1], grow, fw[0][1]))
        lines.append("task growth over u01: u02=%+d u03=%+d u04=%+d sum=%+d" % (parts[0], parts[1], parts[2],
                                                                               sum(parts)))
        expect(fw[0][1] == FIRMWARE_END - FLASH_START - uses[0],
               "layout.py's free bytes are what the 2 MiB firmware partition leaves (%d)" % fw[0][1])
        for ok, msg in size_budget(grow, fw[0][1]):
            expect(ok, msg)
        expect(abs(grow - sum(parts)) <= SLACK,
               "growth %+d is the U02, U03 and U04 growth added up (%+d), within %d bytes"
               % (grow, sum(parts), SLACK))
    expect(static == static_u01 - PARSE_ARENA_SRAM,
           "static SRAM is U01's less HF16's %d bytes (%+d)" % (PARSE_ARENA_SRAM, static - static_u01))
    expect(mine.get("_cdcd_itf") == CDC_ITF_BYTES,
           "HF15: _cdcd_itf is %r bytes, %d with a 2048-byte CDC TX FIFO that keeps the boot log "
           "until the host opens the console" % (mine.get("_cdcd_itf"), CDC_ITF_BYTES))

    # ---- the reference apps ----
    app_lines = []
    for rel, path in zip(APPS, a.apps):
        with open(path, "rb") as f:
            data = f.read()
        app_lines.append("%s sha256 %s (%d bytes)" % (rel, hashlib.sha256(data).hexdigest(), len(data)))
        digest = hashlib.sha256(data).hexdigest()
        expect(digest == APP_SHA256[rel], "%s has the pinned digest (%s)" % (rel, digest))
        if rel.endswith(".py"):
            try:
                compile(data, rel, "exec")
                ok = True
            except SyntaxError:
                ok = False
            expect(ok, "%s compiles" % rel)
        else:
            try:
                meta = json.loads(data)
            except ValueError:
                meta = {}
            expect(meta.get("worker") == "worker.py" and meta.get("service") == "minutely",
                   "%s names worker.py and service minutely (%r)" % (rel, meta))
    with open(os.path.join(a.out, "apps.txt"), "w") as f:
        f.write("\n".join(app_lines) + "\n")
    lines += app_lines
    with open(os.path.join(a.out, "memory.txt"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    with open(os.path.join(a.out, "report.txt"), "w") as f:
        f.write("\n".join(aud.report) + "\n" + "\n".join(lines) + "\n")
    if aud.failures:
        print("%d check(s) failed" % len(aud.failures), file=sys.stderr)
        sys.exit(1)
    print("audit: %d checks, ok" % len(aud.report))


if __name__ == "__main__":
    main()
