#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Checks apps/citizen/cqr.py on the pinned MicroPython VM.

  test_qr.py --cqr apps/citizen/cqr.py --upy <micropython> --qrencode <qrencode>
             [--qemu <qemu-system-arm> --firmware <firmware.elf>]

Two decoders that share no code with cqr.py, ZXing-C++ and ZBar, read the
framebuffers the VM drew. libqrencode builds the same symbols for a comparison
module by module. With --qemu the VM also runs as a 32-bit Cortex-M33 build
with the badge's heap block size, and the emulator counts instructions.

Every payload is synthetic. Prints "citizen qr: ok" and exits 0 if all pass.
"""
import argparse
import importlib.util
import re
import subprocess
import sys
import tempfile

import numpy as np
import zxingcpp
from PIL import Image
from pyzbar import pyzbar

HERE = __file__.rsplit("/", 1)[0]
PAPER = 0x1234
FILLER = "https://signal.me/#eu/Ab-9_z%40.~!$&'()*+,;=:/?"
SERVICES = (
    "mailto:pixel@example.org",
    "https://github.com/example-citizen",
    "https://signal.me/#eu/" + "Ab9-_xYz" * 8,
    "https://discord.gg/ExAmPlE123",
    "https://t.me/example_citizen",
    "https://matrix.to/#/@pixel:example.org",
    "https://matrix.to/#/%40a-long-localpart.for-the-badge%3Achat.subdomain.example.org?via=chat.subdomain.example.org",
    " spaces, \"quotes\" and \\ stay ",
    "0123456789",
    "HTTPS://EXAMPLE.ORG",
)
CAPACITY = (14, 26, 42, 62, 84, 106, 122, 152)
FORMULAS = (
    lambda r, c: (r + c) % 2, lambda r, c: r % 2, lambda r, c: c % 3, lambda r, c: (r + c) % 3,
    lambda r, c: (r // 2 + c // 3) % 2, lambda r, c: r * c % 2 + r * c % 3,
    lambda r, c: (r * c % 2 + r * c % 3) % 2, lambda r, c: ((r + c) % 2 + r * c % 3) % 2,
)
failures = []


def check(ok, what):
    if not ok:
        failures.append(what)
        print("FAIL " + what)


def text_of(length):
    return (FILLER * (length // len(FILLER) + 1))[:length]


def side(length):
    return 21 + 4 * next(i for i, cap in enumerate(CAPACITY) if length <= cap)


def script(cqr, cases, frames):
    with open(cqr) as f, open(HERE + "/test_qr_vm.py") as g:
        return "SOURCE = %r\nCASES = %r\nFRAMES = %r\n%s" % (f.read(), tuple(cases), frames, g.read())


def run_unix(upy, text):
    with tempfile.NamedTemporaryFile("w", suffix=".py") as f:
        f.write(text)
        f.flush()
        p = subprocess.run([upy, "-X", "heapsize=8M", f.name], capture_output=True, text=True, timeout=600)
    check(p.returncode == 0, "the unix VM exits 0: " + p.stderr[-400:])
    return p.stdout


def run_qemu(qemu, firmware, text):
    # One instruction is one nanosecond of virtual time (-icount shift=0), so
    # the VM's microseconds are thousands of instructions, the same each run.
    cmd = [qemu, "-machine", "mps3-an547", "-nographic", "-monitor", "null", "-semihosting",
           "-icount", "shift=0,sleep=off", "-serial", "stdio", "-kernel", firmware]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        # Raw REPL: Ctrl-A, the program, Ctrl-D. It answers OK, the output and
        # two Ctrl-D around the traceback.
        p.stdin.write(b"\x01" + text.encode() + b"\x04")
        p.stdin.flush()
        out = b""
        while out.count(b"\x04") < 2:
            byte = p.stdout.read(1)
            if not byte:
                break
            out += byte
    finally:
        p.kill()
    body, _, err = out.partition(b"\x04")
    check(err == b"\x04", "the Cortex-M VM raises nothing: %r" % err[-400:])
    return body.decode().split("OK", 1)[-1].replace("\r", "")


NOTES = {"LOAD": 3, "REFUSED": 1, "RAISED": 0, "REPEAT": 1, "SPARE": 1, "END": 0}  # numbers in each


def records(out, count):
    """Reads the VM's output: (cases, frames, notes, problems). There must be
    exactly one CASE and one FRAME for each of the `count` payloads, one of
    each note, and nothing else."""
    cases, frames, notes, problems = {}, {}, {}, []

    def keep(table, key, value, what):
        if key in table:
            problems.append("duplicate " + what)
        table[key] = value

    for line in out.splitlines():
        key, *rest = line.split() if line.strip() else [""]
        try:
            if key == "CASE":
                i, ok, us, allocated, held, fills = rest
                keep(cases, int(i), [{"True": True, "False": False}[ok]] + [int(v) for v in (us, allocated, held, fills)],
                     "CASE " + i)
            elif key == "FRAME":
                i, data = rest
                keep(frames, int(i), np.frombuffer(bytes.fromhex(data), "<u2").reshape(120, 160), "FRAME " + i)
            elif len(rest) == NOTES[key]:
                keep(notes, key, [int(v) for v in rest], key)
            else:
                problems.append("malformed " + key)
        except (KeyError, ValueError):
            problems.append("unexpected record %r" % line[:60])
    for what, table, wanted in (("CASE", cases, range(count)), ("FRAME", frames, range(count)), ("note", notes, NOTES)):
        problems += ["missing %s %s" % (what, k) for k in wanted if k not in table]
        problems += ["unexpected %s %s" % (what, k) for k in table if k not in wanted]
    return cases, frames, notes, problems


def parse(name, out, count):
    """The records of a complete run. Ends the test if any is missing, repeated
    or unknown, so no later check can be skipped for want of its input."""
    cases, frames, notes, problems = records(out, count)
    if problems:
        sys.exit("FAIL %s: %s" % (name, "; ".join(problems[:20])))
    check(notes["REFUSED"] == [0], name + ": refused payloads draw nothing")
    check(notes["REPEAT"][0] <= 0, name + ": 20 draws hold no memory (%r)" % notes["REPEAT"])
    reject_damaged(name, out, count)
    return cases, frames, notes


def reject_damaged(name, out, count):
    """Regression: the same output with one record omitted, repeated or added
    must be refused, for every kind of record."""
    lines = out.splitlines()
    last = count - 1
    for prefix, what in (("CASE 0 ", "CASE 0"), ("CASE %d " % last, "CASE %d" % last),
                         ("FRAME 0 ", "FRAME 0"), ("FRAME %d " % last, "FRAME %d" % last), ("END", "note END")):
        at = next(i for i, line in enumerate(lines) if line.startswith(prefix))
        found = records("\n".join(lines[:at] + lines[at + 1:]), count)[3]
        check(found == ["missing " + what], "%s: an omitted %s is refused (%r)" % (name, what, found))
        found = records("\n".join(lines + [lines[at]]), count)[3]
        check(found == ["duplicate " + what.replace("note ", "")], "%s: a repeated %s is refused (%r)" % (name, what, found))
        if prefix != "END":
            kind = what.split()[0]
            extra = lines[at].replace(prefix, "%s %d " % (kind, count), 1)
            found = records("\n".join(lines + [extra]), count)[3]
            check(found == ["unexpected %s %d" % (kind, count)], "%s: an extra %s is refused (%r)" % (name, kind, found))
    found = records("\n".join(line for line in lines if not line.startswith("FRAME ")), count)[3]
    check(len(found) == count, "%s: output without any FRAME is refused" % name)
    check(records(out + "\nBAD refusal", count)[3], "%s: a BAD line is refused" % name)
    print("%s: %d CASE and %d FRAME records, damaged copies refused" % (name, count, count))


def symbol_of(frame, payload, name):
    """Checks the geometry of a drawn frame. Returns its modules, dark = 1."""
    n = side(len(payload))
    scale = 120 // (n + 8)
    edge = (120 - n * scale) // 2
    square = frame[:, :120]
    check((frame[:, 120:] == PAPER).all(), name + ": nothing outside the square")
    check(np.isin(square, (0, 0xFFFF)).all(), name + ": solid black on white")
    dark = (square == 0).astype(np.uint8)
    inner = dark[edge:edge + n * scale, edge:edge + n * scale]
    check(inner.sum() == dark.sum() and edge >= 4 * scale, name + ": four light modules around the symbol")
    modules = inner[::scale, ::scale]
    check((np.kron(modules, np.ones((scale, scale), np.uint8)) == inner).all(), name + ": square modules")
    return modules


def decode(frame, payload, name):
    # As the panel shows it: every logical pixel is 2 x 2.
    grey = np.where(frame[:, :120] == 0, 0, 255).astype(np.uint8)
    image = np.kron(grey, np.ones((2, 2), np.uint8))
    found = zxingcpp.read_barcodes(image)
    check([(r.text, r.bytes) for r in found] == [(payload, payload.encode())], name + ": ZXing reads the exact payload")
    check(all(str(r.ec_level) == "M" for r in found), name + ": error correction level M")
    found = pyzbar.decode(Image.fromarray(image), symbols=[pyzbar.ZBarSymbol.QRCODE])
    check([r.data for r in found] == [payload.encode()], name + ": ZBar reads the exact payload")


def penalty(m):
    """ISO/IEC 18004, 7.8.3, written the slow way."""
    n, total = len(m), 0
    for lines in (m, m.T):
        for line in lines:
            s = "".join(map(str, line))
            total += sum(len(x.group()) - 2 for x in re.finditer("0{5,}|1{5,}", s))
            s = "0000" + s + "0000"
            total += sum(40 for i in range(4, n - 2) if s[i:i + 7] == "1011101"
                         and "0000" in (s[i - 4:i], s[i + 7:i + 11]))
    total += 3 * sum(m[r:r + 2, c:c + 2].sum() in (0, 4) for r in range(n - 1) for c in range(n - 1))
    return total + 10 * (abs(20 * int(m.sum()) - 10 * n * n) // (n * n))


def mask_of(m):
    """The mask number the first copy of the format information holds."""
    bits = "".join(str(m[8][c]) for c in (0, 1, 2, 3, 4))
    value = int(bits, 2) ^ 0b10101
    check(value >> 3 == 0, "the format information says level M")
    return value & 7


def flipped(n, mask):
    return np.array([[FORMULAS[mask](r, c) == 0 for c in range(n)] for r in range(n)], np.uint8)


def reference(qrencode, payload):
    p = subprocess.run([qrencode, "-8", "-l", "M", "-m", "0", "-t", "ASCII", "-o", "-", "--", payload],
                       capture_output=True, text=True, check=True)
    return np.array([[c == "#" for c in line[::2]] for line in p.stdout.split("\n")[:-1]], np.uint8)


def compare(modules, other, payload, name):
    """Module for module against libqrencode, which may choose another mask."""
    if modules.shape != other.shape:
        check(False, name + ": the same version as libqrencode")
        return False
    n = len(modules)
    mine, theirs = mask_of(modules), mask_of(other)
    data = np.ones((n, n), bool)  # where a mask applies
    data[:9, :9] = data[:9, n - 8:] = data[n - 8:, :9] = data[6, :] = data[:, 6] = False
    version = (n - 17) // 4
    if version > 1:
        at = [6, n - 7] if version < 7 else [6, 8 + 2 * version, n - 7]
        for r in at:
            for c in at:
                if (r, c) not in ((6, 6), (6, n - 7), (n - 7, 6)):
                    data[r - 2:r + 3, c - 2:c + 3] = False
    if version > 6:
        data[:6, n - 11:n - 8] = data[n - 11:n - 8, :6] = False
    fixed = ~data
    fixed[8, :9] = fixed[:9, 8] = fixed[8, n - 8:] = fixed[n - 7:, 8] = False
    check((modules[fixed] == other[fixed]).all(), name + ": the fixed patterns match libqrencode")
    a, b = modules ^ flipped(n, mine), other ^ flipped(n, theirs)
    check((a[data] == b[data]).all(), name + ": the codewords match libqrencode")
    if mine == theirs:
        check((modules == other).all(), name + ": the symbol matches libqrencode")
    return mine == theirs


def main():
    ap = argparse.ArgumentParser()
    for name in ("--cqr", "--upy", "--qrencode"):
        ap.add_argument(name, required=True)
    ap.add_argument("--qemu")
    ap.add_argument("--firmware")
    a = ap.parse_args()

    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("cqr", a.cqr)
    cqr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cqr)
    for mask in range(8):
        rows = [sum((FORMULAS[mask](r, c) == 0) << c for c in range(6)) for r in range(12)]
        check(bytes(rows) == cqr.MASKS[mask], "mask %d follows its formula" % mask)

    payloads = [text_of(n) for n in range(1, CAPACITY[-1] + 1)] + list(SERVICES)
    cases, frames, _ = parse("unix", run_unix(a.upy, script(a.cqr, payloads, True)), len(payloads))
    same = 0
    for i, payload in enumerate(payloads):
        name = "case %d (%d bytes)" % (i, len(payload))
        check(cases[i][0], name + ": draw() returns True")
        modules = symbol_of(frames[i], payload, name)
        decode(frames[i], payload, name)
        same += compare(modules, reference(a.qrencode, payload), payload, name)
        # The chosen mask is the first with the lowest penalty. Each candidate
        # is the same symbol with another mask and its format information.
        n, bits = cqr.encode(payload)
        version = (n - 17) // 4
        base, free = cqr._build(cqr._codewords(payload.encode(), version), version)
        scores = []
        for mask in range(8):
            whole = base ^ (cqr._mask(mask, n) & free) | cqr._format(mask, n)
            scores.append(penalty(np.array([[whole >> (r * (n + 4) + c) & 1 for c in range(n)]
                                            for r in range(n)], np.uint8)))
        check(mask_of(modules) == scores.index(min(scores)), name + ": the mask with the lowest penalty")
    print("unix VM: %d payloads, 1 to %d bytes, read by ZXing-C++ and ZBar" % (len(payloads), CAPACITY[-1]))
    print("libqrencode: codewords equal in all, the whole symbol in the %d with the same mask" % same)

    if a.qemu:
        lengths = list(CAPACITY)
        chosen = [text_of(n) for n in lengths]
        out = run_qemu(a.qemu, a.firmware, script(a.cqr, chosen, True))
        cases, frames, notes = parse("Cortex-M", out, len(chosen))
        us, allocated, held = notes["LOAD"]
        print("Cortex-M33 VM: load %.1f M instructions, %d bytes allocated, %d held" % (us / 1000, allocated, held))
        print("bytes  modules  scale  fills  M instructions  bytes allocated  bytes held")
        for i, payload in enumerate(chosen):
            ok, us, allocated, held, fills = cases[i]
            n = side(len(payload))
            name = "Cortex-M %d bytes" % len(payload)
            check(ok, name + ": draw() returns True")
            symbol_of(frames[i], payload, name)
            decode(frames[i], payload, name)
            check(held <= 64, name + ": the draw holds no memory (%d)" % held)
            # A regression limit, about a quarter above the measured figure.
            check(us < 25000, name + ": under 25 M instructions (%.1f)" % (us / 1000))
            print("%5d  %7d  %5d  %5d  %14.1f  %15d  %10d" % (
                len(payload), n, 120 // (n + 8), fills, us / 1000, allocated, held))
        spare = notes["SPARE"][0]
        check(spare <= 32768, "Cortex-M: the largest symbol draws in 32 KiB of free heap")
        print("largest symbol draws with %d bytes of heap free" % spare)

    if failures:
        print("%d checks failed" % len(failures))
        return 1
    print("citizen qr: ok")
    return 0


sys.exit(main())
