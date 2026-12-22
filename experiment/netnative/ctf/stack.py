#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""CTF21: draft"""
import re, subprocess, sys, functools

HEAD = re.compile(r"^([0-9a-f]+) <(.+)>:$")
LINE = re.compile(r"^([0-9a-f]+):\t(\S+)(?:\t(.*))?$")
TARGET = re.compile(r"\b([0-9a-f]+) <([^>+]+)(\+0x[0-9a-f]+)?>")
COND = {"eq","ne","cs","hs","cc","lo","mi","pl","vs","vc","hi","ls","ge","lt","gt","le"}


def regs(text):
    """How many words a register list has."""
    n = 0
    names = {"sl": 10, "fp": 11, "ip": 12, "sp": 13, "lr": 14, "pc": 15}
    for part in re.search(r"\{(.*)\}", text).group(1).split(","):
        ends = [names.get(e.strip(), None) or int(re.sub(r"\D", "", e.strip()) or 0) if e.strip() not in names else names[e.strip()] for e in part.split("-")]
        n += ends[-1] - ends[0] + 1
    return n


def width(text):
    return 8 if re.search(r"\{d", text) else 4


class Func:
    def __init__(self, name, addr):
        self.name, self.addr, self.lines = name, addr, []
        self.frame = 0
        self.calls = {}      # target -> deepest SP offset at the call
        self.indirect = 0    # deepest SP offset at an indirect call, -1 without
        self.ind_n = 0
        self.dynamic = False
        self.sets_sp = False


def parse(dis):
    funcs, cur = [], None
    for line in dis.splitlines():
        m = HEAD.match(line)
        if m:
            cur = Func(m.group(2), int(m.group(1), 16)); funcs.append(cur); continue
        m = LINE.match(line)
        if m and cur:
            cur.lines.append((int(m.group(1), 16), m.group(2), (m.group(3) or "").split("@")[0].strip(), m.group(3) or ""))
    return funcs


def walk(f):
    """Tracks SP through the function."""
    index = {l[0]: i for i, l in enumerate(f.lines)}
    seen = {}
    todo = [(0, 0)]
    f.indirect = -1
    def call(name, sp):
        f.calls[name] = max(f.calls.get(name, 0), sp)
    def flow(i, sp):
        while i < len(f.lines):
            if seen.get(i, -1) >= sp: return
            seen[i] = sp
            addr, op, a, raw = f.lines[i]
            op = op.replace(".n", "").replace(".w", "")
            stop = False
            if op == "push" or (op == "stmdb" and a.startswith("sp!")): sp += 4 * regs(a)
            elif op == "vpush" or (op == "vstmdb" and a.startswith("sp!")): sp += width(a) * regs(a)
            elif op == "vpop" or (op == "vldmia" and a.startswith("sp!")): sp -= width(a) * regs(a)
            elif op in ("pop",) or (op == "ldmia" and a.startswith("sp!")):
                sp -= 4 * regs(a)
                if "pc" in a: stop = True
            elif op in ("sub", "subw", "subs") and re.match(r"sp, (sp, )?#\d+$", a): sp += int(a.split("#")[1])
            elif op in ("add", "addw", "adds") and re.match(r"sp, (sp, )?#\d+$", a): sp -= int(a.split("#")[1])
            elif op in ("sub", "subs") and a.startswith("sp,"): f.dynamic = True
            elif re.match(r"\w+, \[sp, #-(\d+)\]!", a) or re.match(r"\w+, \w+, \[sp, #-(\d+)\]!", a): sp += int(re.search(r"#-(\d+)\]!", a).group(1))
            elif re.search(r"\[sp\], #(\d+)$", a):
                sp -= int(re.search(r"\[sp\], #(\d+)$", a).group(1))
                if a.startswith("pc"): stop = True
            elif op in ("mov", "add", "adds", "ldr") and a.startswith("sp,"): f.sets_sp = True; 
            elif op in ("bl", "blx") and TARGET.search(raw): call(TARGET.search(raw).group(2), sp)
            elif op == "blx" : f.indirect = max(f.indirect, sp); f.ind_n += 1
            elif op == "bx":
                if a != "lr": f.indirect = max(f.indirect, sp); f.ind_n += 1
                stop = True
            elif op in ("tbb", "tbh"):
                f.tables.append((i, sp)); stop = True
            elif op == "b" or (op.startswith("b") and op[1:] in COND) or op in ("cbz", "cbnz"):
                t = TARGET.search(raw)
                if t:
                    ta = int(t.group(1), 16)
                    if ta in index: todo.append((index[ta], sp))
                    else: call(t.group(2), sp)
                if op == "b": stop = True
            elif op == "ldr" and a.startswith("pc,"):
                t = TARGET.search(raw)
                f.indirect = max(f.indirect, sp); f.ind_n += 1; stop = True
            elif op == "udf": stop = True
            f.frame = max(f.frame, sp)
            if stop: return
            i += 1
    f.tables = []
    while todo:
        i, sp = todo.pop(); flow(i, sp)
        if not todo:
            for ti, sp in f.tables:
                j = ti + 1
                while j < len(f.lines):
                    if j not in seen and not f.lines[j][1].startswith("."): todo.append((j, sp)); break
                    j += 1


def load(elf, objdump="arm-none-eabi-objdump"):
    dis = subprocess.run([objdump, "-d", "--no-show-raw-insn", elf], capture_output=True, text=True, check=True).stdout
    funcs = {}
    for f in parse(dis):
        walk(f); funcs[f.name] = f
    return funcs

if __name__ == "__main__":
    import collections
    F = load(sys.argv[1])
    print(len(F), "dyn", [f.name for f in F.values() if f.dynamic][:40], "setsp", [f.name for f in F.values() if f.sets_sp][:40])
    for f in sorted(F.values(), key=lambda f: -f.frame)[:60]: print(f.frame, f.name[:90], "ind", f.ind_n)
