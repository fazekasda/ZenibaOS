#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Cuts the power during flash writes of the emulated badge (emulator task
E14). See README.md, "Power cuts".

A recording run writes every flash erase and program to a log (rp2350sim
-flash-log). The log is split into units, a 4 KiB sector erase or a 256-byte
page program. A cut is a number N and a state of unit N; the units before N
are complete and the ones after it never happen:

  not-begun  the flash as after unit N-1
  half       the first half of the sector erased, or of the page programmed
  torn       every bit that unit N changes has its old or its new value,
             chosen by a generator with a fixed seed

The script writes that flash file and boots the unmodified image from it in a
new emulator, so the cut badge starts cold.

Scenarios: first (the first format of the private partition), select (a
selection save), erase (a selection save that erases a sector), wifi (a save
of wifi.json on the public volume). Every unit of each is cut in every state.
--ci cuts the named part that the check runs (ci_cuts), a few units of each.
"""

import argparse
import concurrent.futures
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time

import mkflash
import smoke

SECTOR, PAGE = 4096, 256
MAGIC = b"FLASHOP1"
STATES = ("not-begun", "half", "torn")
SEED = 14
SCENARIOS = ("first", "select", "erase", "wifi")
# --fault dma-reads-flash: a DMA channel reads one word of flash over and over
# while a sector is erased. The badge's flash service refuses to write then, so
# these console lines go around it: they call the boot ROM's flash_range_erase
# themselves, through two machine instructions (blx r2 and a return), in front
# of the save of a scenario. The sector is one that nothing uses.
DMA_FAULT = ("import rp2, array, machine",
             "exec('@micropython.asm_thumb\\ndef call(r0, r1, r2):\\n data(2, 0x4790)')",
             "erase=call(ord('R')|ord('E')<<8, 4, machine.mem16[0x16]); dma=rp2.DMA(); word=array.array('I',[0])",
             "state=machine.disable_irq(); dma.config(read=0x10000000, write=word, count=0x0fffffff,"
             " ctrl=dma.pack_ctrl(inc_read=False, inc_write=False), trigger=True); call(0xfff000, 4096, erase);"
             " machine.enable_irq(state)")
# -flash-busy of the recording runs. Nothing but the save runs in them, so the
# durations are short: they cost CI time and find nothing more.
RECORD_BUSY = "1ms,100us"
OLD, NEW, THIRD = "old-worker", "new-worker", "third-worker"
NET_OLD, NET_NEW = "old-net", "old-net,new-net"
# Files beside wifi.json that a cut of its save must not be able to hide from
# the report: in the root directory and in an app folder.
FILES = ("/system/notes.txt", "/system/todo.txt", "/system/apps/keep/a.txt", "/system/apps/keep/b.txt",
         "/system/apps/keep/c.txt", "/system/apps/keep/d.txt")


class Failed(Exception):
    pass


# ---- the log and the cut ----

def read_log(path):
    """The operations of a flash op log: (erase, offset, length, data)."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != MAGIC:
        raise Failed("%s: not a flash op log" % path)
    ops, at = [], 8
    while at < len(data):
        kind = data[at:at + 1]
        offset = int.from_bytes(data[at + 1:at + 5], "little")
        count = int.from_bytes(data[at + 5:at + 9], "little")
        at += 9
        body = None
        if kind == b"P":
            body = data[at:at + count]
            at += count
        if kind not in (b"E", b"P") or at > len(data):
            raise Failed("%s: truncated or damaged at byte %d" % (path, at))
        ops.append((kind == b"E", offset, count, body))
    return ops


def units(ops):
    """The operations as sector erases and page programs, in address order."""
    out = []
    for erase, offset, count, data in ops:
        size = SECTOR if erase else PAGE
        if offset % size or count % size or not count:
            raise Failed("operation at 0x%x of %d bytes is not made of whole units" % (offset, count))
        for i in range(0, count, size):
            out.append((erase, offset + i, size, None if erase else data[i:i + size]))
    return out


def after(old, unit):
    """What the unit makes of the bytes old: a program only clears bits."""
    erase, _, size, data = unit
    if erase:
        return b"\xff" * size
    return (int.from_bytes(old, "little") & int.from_bytes(data, "little")).to_bytes(size, "little")


def apply(image, unit, state="done", n=0):
    _, offset, size, _ = unit
    old = bytes(image[offset:offset + size])
    new = after(old, unit)
    if state == "not-begun":
        return
    if state == "half":
        new = new[:size // 2] + old[size // 2:]
    elif state == "torn":
        a, b = int.from_bytes(old, "little"), int.from_bytes(new, "little")
        keep = random.Random("%d:%d" % (SEED, n)).getrandbits(8 * size)
        new = (a ^ ((a ^ b) & keep)).to_bytes(size, "little")
    image[offset:offset + size] = new


def cut_image(start, todo, n, state):
    """The flash after a cut at unit n, counted from 1. After the last unit,
    len(todo) + 1, nothing is cut."""
    image = bytearray(start)
    for unit in todo[:n - 1]:
        apply(image, unit)
    if n <= len(todo):
        apply(image, todo[n - 1], state, n)
    return bytes(image)


def ci_cuts(name, todo):
    """The named part that --ci cuts of a scenario, as {unit: states}, units
    from 1. Each entry is there for one outcome, which table() asks for."""
    def erase(sector, rewrite):
        """The erase that starts the nth rewrite of the sector, from 1."""
        found = [n for n, u in enumerate(todo, 1) if u[0] and u[1] == sector]
        if len(found) < rewrite:
            raise Failed("%s: no rewrite %d of sector 0x%06x" % (name, rewrite, sector))
        return found[rewrite - 1]

    def program(sector, rewrite, which):
        """A program of that rewrite, which counted from 0. Before the first
        one begins, the erase is complete."""
        n = erase(sector, rewrite) + 1 + which
        if n > len(todo) or todo[n - 1][0] or not sector <= todo[n - 1][1] < sector + SECTOR:
            raise Failed("%s: rewrite %d of sector 0x%06x has no program %d" % (name, rewrite, sector, which))
        return n

    if name == "first":
        # The first program torn leaves the volume unmounted. The boot after
        # the last unit, which every sweep has, finds it mounted.
        return {next(n for n, u in enumerate(todo, 1) if not u[0]): ("torn",)}
    if name == "select":
        # Old after the save's first program, and new. A save that writes the
        # file in place has lost the selection there.
        return {2: ("not-begun",), len(todo): ("half",)}
    if name == "erase":
        # Old with the erase of a sector in use half done, and new.
        in_use = [n for n, u in enumerate(todo, 1) if u[0]][-1]
        return {in_use: ("half",), len(todo): ("half",)}
    # The root directory is rewritten four times and the FAT sector 0x301000
    # twice. The boot after the last unit has the new file.
    return dict(sorted({
        program(0x303000, 1, 0): ("not-begun",),  # erased, does not mount
        erase(0x301000, 1): ("torn",),  # mounted, the old file, others lost
    }.items()))


# ---- the emulator ----

# The launcher and recovery both come after this line; then the screen is drawn.
BOOTED = "ZenibaOS: clock "


def wait(text, timeout="20s"):
    return {"wait_console": {"text": text, "timeout": timeout}}


def pause(duration):
    return {"wait": duration}


def repl(lines):
    """Stops the shell with Ctrl-C and runs the lines, each after the last one
    ended. The markers are spelled so that the echo does not match."""
    steps = [{"console": "\x03"}, wait(">>> ")]
    for i, line in enumerate(lines):
        mark = "%d-%d" % (len(steps), i)
        steps += [{"console": "%s; print('ok'+'%s.')\r" % (line, mark)}, wait("ok%s." % mark, "60s")]
    return steps


IMPORTS = ("import zeniba_storage as t, zeniba_settings as s, zeniba_volumes as v, zeniba_wifi as w",
           "import zeniba_recovery as rc, os, hashlib, binascii, machine")
HELPERS = (
    "exec(\"def h(p):\\n try: return binascii.hexlify(hashlib.sha256(open(p,'rb').read()).digest()[:8])\\n"
    " except Exception: return 'ERR'\")",
    "exec(\"def tree(p):\\n try:\\n  for e in os.ilistdir(p):\\n   q=p+'/'+e[0]\\n"
    "   if e[1]&0x4000: tree(q)\\n   else: print('R file',q,h(q))\\n except Exception: print('R lost',p)\")",
)
STATE = ("print('R private',t.private_state()[0])", "print('R public',v.public_state()[0])",
         "r=s.load(); print('R sel',r['worker'],r['source'])")
WIFI = ("x=w.load(); print('R wifi',x['state'],x['source'],','.join(n['ssid'] for n in x['networks']))",
        "tree('/system')",
        # Clusters of the public volume: all, free.
        "exec(\"try: print('R free',*os.statvfs('/system')[2:4])\\nexcept OSError: print('R free none')\")")


class Sim:
    def __init__(self, a, keep):
        self.a, self.keep = a, keep
        # Erase and program calls that took time, in the runs with a save.
        self.timed = [0, 0]
        # {worker: the screen with it selected, before a save}, as boot_cut
        # hashes it. So CI needs no cut boot of the flash before a save.
        self.before = {}
        # What the boot of the formatted badge showed, for --ci.
        self.booted = None
        self.screens = {f[:-4]: smoke.read_ppm(os.path.join(a.screens, f)) for f in os.listdir(a.screens)
                        if f.startswith("launcher") and f.endswith(".ppm")}

    def run(self, folder, flash, steps, log=False, shots=(), busy=False):
        """Boots the file flash in folder. Returns (exit code, console, ops)."""
        board = os.path.join(folder, "board.yaml")
        oplog = os.path.join(folder, "flash.log")
        for path in [board, oplog] + list(shots):
            if os.path.lexists(path):
                os.remove(path)
        steps = steps + [{"console": "print('smoke-'+'done')\r"}]
        with open(self.a.board) as f:
            text = f.read().rstrip("\n")
        with open(board, "x") as f:
            f.write("%s\n    scenarios: %s\n" % (text, json.dumps([{"name": "cut", "steps": steps}])))
        command = smoke.sandbox(self.a.sandbox, self.keep) + [
            self.a.emulator, "-boards", board, "-board", "tufty", "-flash", flash, "-scenario", "cut",
            "-seconds", "40", "-expect", smoke.DONE, "-stop-on-expect", "-wall-timeout", "600s",
            "-log-format", "text"] + (["-flash-log", oplog] if log else []) + (["-flash-busy", RECORD_BUSY] if busy else [])
        began = time.monotonic()
        p = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        with p.stdout:
            console = p.stdout.read().decode(errors="replace").replace("\r", "")
        _, status, used = os.wait4(p.pid, 0)
        p.returncode = os.waitstatus_to_exitcode(status)
        virtual = re.search(r"virtual_seconds=([0-9.]+)", console)
        cpu = "" if self.a.sandbox else ", cpu %.1f s" % (used.ru_utime + used.ru_stime)
        print("boot %s: wall %.1f s%s, virtual %.1f s"
              % (os.path.basename(folder), time.monotonic() - began, cpu,
                 float(virtual.group(1)) if virtual else 0), flush=True)
        ops = read_log(oplog) if log and smoke.regular(oplog) else None
        return p.returncode, console, ops

    def record(self, name, start, lines, save=False, shot=False):
        """A run that may write. Returns (units, flash at the end, console),
        and proves that the whole log replays to that flash. In the save of a
        scenario the emulator reports every access to flash or PSRAM during an
        erase or program. With shot, self.shot is the screen before the lines
        and self.reference how it differs from the smoke check's launcher."""
        folder = os.path.join(self.keep, name)
        os.makedirs(folder, exist_ok=True)
        flash = os.path.join(folder, "flash.bin")
        with open(flash, "wb") as f:
            f.write(start)
        if save and lines and self.a.fault == "dma-reads-flash":
            lines = DMA_FAULT + lines
        png = os.path.join(folder, "before.png")
        first = [wait(BOOTED, "15s"), pause(DRAW), {"screenshot": png}] if shot else [wait("launcher: ")]
        code, console, ops = self.run(folder, flash, first + repl(IMPORTS + lines), log=True,
                                      shots=[png] if shot else (), busy=save)
        found = smoke.flash_faults(console)
        if found:
            raise Failed("recording run %s: %s" % (name, "\n".join(found)))
        if save and not code:
            counts = re.search(r'msg="flash busy" erases=(\d+) programs=(\d+) faults=0', console)
            if not counts or not any(map(int, counts.groups())):
                raise Failed("recording run %s: the emulator timed no erase or program" % name)
            self.timed = [a + int(b) for a, b in zip(self.timed, counts.groups())]
        if code or ops is None:
            raise Failed("recording run %s: exit code %d\n%s" % (name, code, smoke.tail(console)))
        with open(flash, "rb") as f:
            end = f.read()
        if self.a.fault == "drop-op" and ops:
            del ops[len(ops) // 2]
        if shot:
            self.shot = shot_hash(smoke.read_png(png))
            self.reference = smoke.compare("launcher", self.screens, png)
        todo = units(ops)
        image = bytearray(start)
        for unit in todo:
            apply(image, unit)
        if bytes(image) != end:
            raise Failed("%s: the log of %d units does not replay to the flash file of the run" % (name, len(todo)))
        shutil.rmtree(folder)
        return todo, end, console


def outside(todo, layout, name):
    """The first unit that does not lie in the partition, or None."""
    first = layout["ZF_%s_OFFSET" % name]
    end = first + layout["ZF_%s_BYTES" % name]
    return next((u for u in todo if not first <= u[1] <= end - u[2]), None)


def rows(console):
    """The probe's lines: {key: [words]}, the files as {path: hash}."""
    found, files = {}, {}
    for line in console.splitlines():
        words = line.split()
        if len(words) < 2 or words[0] != "R":
            continue
        if words[1] == "file" and len(words) == 4:
            files[words[2]] = words[3]
        elif words[1] == "lost":
            found.setdefault("lost", []).extend(words[2:])
        else:
            found[words[1]] = words[2:]
    found["files"] = files
    return found


# ---- one cut ----

# What a cut badge needs before it is usable again. The badge decides, so that
# one emulator run can do all of it.
# The public volume also gets recovery's format when it mounts but has fewer
# free clusters than the number, or a file of the mapping is gone or changed.
# The badge offers no recovery then.
FIX_PUBLIC = ("exec(\"if v.public_state()[0]!='mounted' or os.statvfs('/system')[3]<%d or any(str(h(p))[2:-1]!=x for p,x in %r.items()):\\n"
              " print('R retry',rc.retry()[0])\\n"
              " print('R format',rc.format_public(read=lambda p:'ERASE PUBLIC')[0])\\n"
              " f=open('/system/after.txt','w'); f.write('usable'); f.close()\")")
FIX_PRIVATE = ("exec(\"if t.private_state()[0] not in ('mounted','formatted'):\\n"
               " print('R repair',rc.format_private(read=lambda p:'ERASE PRIVATE')[0])\")",)
SAVE_AGAIN = ("s.save(None,'%s')" % THIRD,)
AFTER_RESET = ("print('R private2',t.private_state()[0])", "print('R public2',v.public_state()[0])",
               "r=s.load(); print('R again',r['worker'],r['source'])",
               "exec(\"try: print('R free2',*os.statvfs('/system')[2:4])\\nexcept OSError: pass\")",
               "exec(\"try: print('R usable',open('/system/after.txt').read())\\nexcept OSError: pass\")")
# Virtual time: the screen is drawn after BOOTED, then the button is held and
# the screen drawn again. The launcher loop is slow to emulate, so no longer.
DRAW, HOLD, REDRAW = "150ms", "60ms", "60ms"


def enough(extra):
    """The fewest free clusters that need no format: a cut may leave one in
    use that a save without a cut gives back."""
    return int(extra["free"][1]) - 1


def shot_hash(drawn):
    return hashlib.sha256(repr(drawn).encode()).hexdigest()[:16]


def boot_cut(sim, name, flash_bytes, extra):
    """Boots a cut image: the screen it reaches, whether a button changes it,
    and what the badge reports. In the same run the way out through recovery,
    if it needs one, and another save, then a reset and a last look."""
    folder = os.path.join(sim.keep, name)
    os.makedirs(folder, exist_ok=True)
    flash = os.path.join(folder, "flash.bin")
    shots = [os.path.join(folder, "before.png"), os.path.join(folder, "after.png")]
    scenario = name.split("-")[0]
    probe = IMPORTS + HELPERS + STATE + (WIFI if scenario == "wifi" else ())
    fix = (FIX_PUBLIC % ((enough(extra), {p: x[2:-1] for p, x in extra["files"].items()}) if scenario == "wifi"
                         else (0, {})),)
    fix += () if scenario == "wifi" else FIX_PRIVATE + SAVE_AGAIN
    with open(flash, "wb") as f:
        f.write(flash_bytes)
    steps = [wait(BOOTED, "15s"), pause(DRAW), {"screenshot": shots[0]},
             {"button": {"id": "down", "hold": HOLD}}, pause(REDRAW), {"screenshot": shots[1]}]
    steps += repl(probe + fix) + [{"console": "machine.reset()\r"}, wait("launcher: ")]
    code, console, _ = sim.run(folder, flash, steps + repl(IMPORTS + AFTER_RESET), shots=shots)
    first = console.split("machine.reset()")[0]
    screen = "launcher" if "launcher: " in first else \
        "recovery" if "public volume unusable" in first else "neither launcher nor recovery"
    result = {"screen": screen, "button": False, "problems": []}
    if code:
        result["problems"].append("exit code %d\n%s" % (code, smoke.tail(console)))
        return result
    drawn = smoke.read_png(shots[0])
    if len(set(drawn)) == 1:
        result["problems"].append("the %s screen is one colour" % screen)
    if scenario == "first":
        # The default selection: the screen that the smoke check knows.
        result["reference"] = smoke.compare("launcher", sim.screens, shots[0])
    result["button"] = drawn != smoke.read_png(shots[1])
    result["shot"] = shot_hash(drawn)
    result.update(rows(console))
    with open(flash, "rb") as f:
        result["flash"] = f.read()
    return result


# ---- the scenarios ----

def setup(sim, names, a, layout):
    """Returns {scenario: (start flash, units, extra)} for the names."""
    fresh = os.path.join(sim.keep, "fresh.bin")
    mkflash.build(a.uf2, fresh, apps=a.apps, layout=a.layout)
    with open(fresh, "rb") as f:
        fresh = f.read()
    out = {}
    todo, booted, _ = sim.record("record-first", fresh, (), save=True)
    out["first"] = (fresh, todo, None)
    quiet, _, console = sim.record("record-boot", booted, STATE, shot=True)
    # This boot is the one after the first format's last unit. --ci takes it
    # for that and does not boot the same flash again.
    found = rows(console)
    sim.booted = {"cell": found["private"][0], "problems": [], "private": found["private"], "shot": sim.shot,
                  "reference": sim.reference}
    if (found["private"], found["public"], found["sel"]) != (["mounted"], ["mounted"], ["None", "default"]):
        sim.booted["problems"] = ["the formatted badge reports %r" % found]
    if quiet:
        raise Failed("a boot and load() write %d units; the save sweeps would count them as the save" % len(quiet))
    if "select" in names or "erase" in names:
        _, current, _ = sim.record("record-old", booted, ("s.save(None,'%s')" % OLD,))
        old, new = OLD, NEW
        for i in range(40):
            line = "s.save(None,'%s')" % new
            if a.fault == "in-place":
                line = "os.remove(s.SELECTION_FILE); f=open(s.SELECTION_FILE,'w'); n=f.write(s._encode(None,'%s'));" \
                       " f.close()" % new
            shot = old not in sim.before
            todo, end, _ = sim.record("record-save", current, (line,), save=True, shot=shot)
            if shot:
                sim.before[old] = sim.shot
            if i == 0:
                out["select"] = (current, todo, (old, new))
            if any(u[0] for u in todo):
                out["erase"] = (current, todo, (old, new))
                break
            current, old, new = end, new, old
        else:
            raise Failed("no selection save of 40 erased a sector")
    if "wifi" in names:
        lines = HELPERS + ("w.save('old-net','password-old',False)", "os.mkdir('/system/apps/keep')")
        lines += tuple("f=open('%s','w'); n=f.write('%s\\n'*%d); f.close()" % (p, p, 300 + 50 * i)
                       for i, p in enumerate(FILES))
        _, start, _ = sim.record("record-wifi-old", booted, lines)
        todo, end, _ = sim.record("record-wifi", start, ("w.save('new-net','password-new',False)",), save=True)
        # The same run then formats a copy, for the level of a new volume.
        _, _, console = sim.record("record-wifi-check", end, HELPERS + WIFI + (FIX_PUBLIC % (1 << 30, {}),)
                                   + AFTER_RESET[-2:])
        found = rows(console)
        files = {p: h for p, h in found["files"].items() if p in FILES}
        if len(files) != len(FILES) or "ERR" in files.values() or "free" not in found or "free2" not in found:
            raise Failed("the files beside wifi.json are not all there without a cut: %r" % files)
        if int(found["free2"][1]) <= int(found["free"][1]):
            raise Failed("a formatted volume has %s free clusters, not more than one with the files" % found["free2"][1])
        out["wifi"] = (start, todo, {"files": files, "free": found["free"], "new": found["free2"]})
    for name, (_, todo, _) in out.items():
        stray = outside(todo, layout, "PUBLIC" if name == "wifi" else "PRIVATE")
        if stray:
            raise Failed("%s: the save writes 0x%06x, outside its partition" % (name, stray[1]))
    return out


def judge(scenario, result, extra, start, layout):
    """Adds to result its cell for the table and what it breaks."""
    bad = result["problems"]
    if "private" not in result:
        result["cell"] = "BROKEN"
        return
    if not result["button"]:
        bad.append("the %s screen does not react to a button" % result["screen"])
    if result["screen"] not in ("launcher", "recovery"):
        bad.append("the badge reached neither the launcher nor recovery")
    private, public = result["private"][0], result["public"][0]
    cell = []
    if scenario == "wifi":
        first, end = layout["ZF_PRIVATE_OFFSET"], layout["ZF_PRIVATE_OFFSET"] + layout["ZF_PRIVATE_BYTES"]
        if result["flash"][first:end] != start[first:end]:
            bad.append("the private partition changed")
        free = result.get("free")
        if free is None or public == "mounted" and free == ["none"]:
            bad.append("the badge did not report its free clusters")
            free = None
        space = bool(free) and free != ["none"] and int(free[1]) < enough(extra)
        state, nets = result["wifi"][0], (result["wifi"][2:] or [""])[0]
        kind = {NET_OLD: "old", NET_NEW: "new"}.get(nets, "neither") if state == "ok" else "neither"
        lost = sorted(p for p, h in extra["files"].items() if result["files"].get(p) != h)
        result.update(kind=kind, lost=lost, space=space)
        cell.append(kind)
        # A save that removes the old file first would leave neither file.
        if kind == "neither" and public == "mounted":
            bad.append("neither wifi.json on a mounted volume")
        if lost:
            cell.append("-%d files" % len(lost))
        if public != "mounted":
            cell.append("public %s" % public)
    else:
        if result["screen"] != "launcher":
            bad.append("the badge did not reach the launcher")
        if public != "mounted":
            bad.append("public volume %s" % public)
        worker, source = result["sel"]
        if scenario == "first":
            cell.append(private)
            if (worker, source) != ("None", "default"):
                bad.append("selection %s %s after a cut first format" % (worker, source))
        else:
            old, new = extra
            kind = {old: "old", new: "new"}.get(worker)
            if source != "saved" or kind is None or private != "mounted":
                bad.append("selection is %s (%s), private %s" % (worker, source, private))
                kind = "neither"
            result["kind"] = kind
            cell.append(kind)
        if result.get("again") != [THIRD, "saved"]:
            bad.append("a new save did not survive a boot: %r" % (result.get("again"),))
    if public != "mounted" and result["screen"] != "recovery":
        bad.append("the public volume does not mount and the badge does not show recovery")
    if public != "mounted" or result.get("lost") or result.get("space"):
        if (result.get("format"), result.get("public2"), result.get("usable")) != (["mounted"], ["mounted"], ["usable"]):
            bad.append("recovery's format did not make the public volume usable: %r" % (result.get("format"),))
        elif scenario == "wifi" and result.get("free2") != extra["new"]:
            bad.append("after recovery's format the volume has %r free clusters, a new one %r"
                       % (result.get("free2"), extra["new"]))
    result["cell"] = " ".join(cell) + (" FAIL" if bad else "")


def sweep(pool, sim, scenario, start, todo, extra, chosen, a, layout):
    """Submits a boot for every cut of chosen, {unit: states}, to the pool.
    Returns a function that waits for them and returns (report, failures)."""
    if cut_image(start, todo, 1, "not-begun") != start:
        raise Failed("%s: a cut before unit 1 does not leave the flash as it was before the save" % scenario)
    cuts = {}
    # One more cut after the last unit: it must give the new state.
    for n, state in [(n, s) for n in chosen for s in chosen[n]] + [(len(todo) + 1, "not-begun")]:
        used = "not-begun" if a.fault == "ignore-state" else state
        image = cut_image(start, todo, n, used)
        cuts[n, state] = hashlib.sha256(image).hexdigest(), used
    # Equal flash, equal boot: one of them is enough.
    once = {}
    ready = {}
    if a.ci and scenario == "first":
        cuts[len(todo) + 1, "not-begun"] = "booted", "not-begun"
        ready["booted"] = sim.booted
    for (n, state), (digest, used) in cuts.items():
        if digest not in ready:
            once.setdefault(digest, (n, used))

    def boot(n, used):
        name = "%s-%d-%s" % (scenario, n, used)
        result = boot_cut(sim, name, cut_image(start, todo, n, used), extra)
        judge(scenario, result, extra, start, layout)
        result.pop("flash", None)
        shutil.rmtree(os.path.join(sim.keep, name), ignore_errors=True)
        return result

    booting = {digest: pool.submit(boot, *cut) for digest, cut in once.items()}
    before = sim.before.get(extra[0]) if scenario in ("select", "erase") else None
    return lambda: table(scenario, todo, extra, chosen, cuts,
                         dict(ready, **{d: f.result() for d, f in booting.items()}), before)


def table(scenario, todo, extra, chosen, cuts, results, before):
    report = ["", "%s: %d units (%d erases, %d programs), %d of them cut, %d cuts, %d boots"
              % (scenario, len(todo), sum(u[0] for u in todo), sum(not u[0] for u in todo), len(chosen),
                 sum(len(s) for s in chosen.values()), len(results)),
              "  unit kind    offset    %s" % "".join("%-33s" % s for s in STATES)]
    failures = []
    # Every cut before the last unit: (unit, state, what its boot gave).
    made = [(n, s, results[cuts[n, s][0]]) for n in chosen for s in chosen[n]]
    for n in chosen:
        line = "  %4d %-7s 0x%06x  " % (n, "erase" if todo[n - 1][0] else "program", todo[n - 1][1])
        for state in STATES:
            result = results[cuts[n, state][0]] if (n, state) in cuts else {"cell": "-", "problems": []}
            line += "%-33s" % result["cell"]
            failures += ["%s unit %d %s: %s" % (scenario, n, state, p) for p in result["problems"]]
        report.append(line.rstrip())
    last = results[cuts[len(todo) + 1, "not-begun"][0]]
    if scenario == "first" and last.get("reference"):
        failures.append("first after the last unit: %s" % last["reference"])
    report.append("  after the last unit, no cut: %s" % last["cell"])
    failures += ["%s after the last unit: %s" % (scenario, p) for p in last["problems"]]
    if scenario in ("select", "erase") and last.get("kind") != "new":
        failures.append("%s: without a cut the new selection is not there" % scenario)
    if scenario == "wifi" and (last.get("kind") != "new" or last.get("lost") or last.get("public") != ["mounted"]):
        failures.append("wifi: without a cut the new file and the other files are not all there")
    every = [result for _, _, result in made]
    # The launcher of a cut badge looks like the one of a badge that was not
    # cut, before the save or after it.
    uncut = [before, results[cuts[len(todo) + 1, "not-begun"][0]].get("shot")]
    if (1, "not-begun") in cuts:
        uncut.append(results[cuts[1, "not-begun"][0]].get("shot"))
    for n, state, result in made:
        if result["screen"] == "launcher" and "shot" in result and result["shot"] not in uncut:
            failures.append("%s unit %d %s: the launcher screen differs from both without a cut" % (scenario, n, state))
    kinds = [r.get("kind") for r in every]
    if scenario in ("select", "erase"):
        report.append("  old %d, new %d, neither %d" % tuple(kinds.count(k) for k in ("old", "new", "neither")))
        if not kinds.count("old") or "new" not in kinds + [last.get("kind")]:
            failures.append("%s: the cuts must give the old selection and the new one at least once" % scenario)
    if scenario == "wifi":
        report.append("  wifi.json: old %d, new %d, neither %d; cuts that lost another file: %d; public volume not"
                      " mounted: %d" % (kinds.count("old"), kinds.count("new"), kinds.count("neither"),
                                        sum(bool(r.get("lost")) for r in every),
                                        sum(r.get("public", [""])[0] not in ("", "mounted") for r in every)))
        unmounted = sum(r.get("public", [""])[0] not in ("", "mounted") for r in every)
        if not kinds.count("old") or "new" not in kinds + [last.get("kind")] or not unmounted:
            failures.append("wifi: the cuts must give the old file, the new one and an unmounted volume at least"
                            " once each")
        if not any(r.get("lost") and r.get("public") == ["mounted"] for r in every):
            failures.append("wifi: no cut lost a file on a mounted volume, so recovery's format is not tried there")
        report.append("  recovery's format run and checked after %d cuts"
                      % sum(r.get("format") == ["mounted"] for r in every))
        report.append("  free clusters of the public volume, where they differ from %s of %s without a cut:"
                      % (extra["free"][1], extra["free"][0]))
        for n, state, result in made:
            free = result.get("free")
            if free and free != ["none"] and free != extra["free"]:
                report.append("    unit %d %s: %s of %s" % (n, state, free[1], free[0]))
    if scenario == "first":
        if {r.get("private", [""])[0] == "unmounted" for r in every + [last]} != {True, False}:
            failures.append("first: the cuts must leave the private volume unmounted and mounted at least once each")
        bare = [r for r in every if r.get("private", [""])[0] == "unmounted"]
        report.append("  private volume unmounted after %d cuts; recovery.format_private() gave a volume that is"
                      " mounted after a reset for %d of them"
                      % (len(bare), sum(r.get("private2") == ["mounted"] for r in bare)))
    return report, failures


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--emulator", required=True)
    p.add_argument("--board", required=True, help="tufty.yaml")
    p.add_argument("--uf2", required=True)
    p.add_argument("--apps", required=True)
    p.add_argument("--layout", required=True)
    p.add_argument("--screens", required=True, help="folder with the smoke check's expected screens")
    p.add_argument("--reproduce", default="nix run .#sim-powercut --", help="command that runs this again")
    p.add_argument("--report", help="folder for report.txt")
    p.add_argument("--keep", help="folder for the flash files; with --at the cut file stays there")
    p.add_argument("--sandbox", metavar="BWRAP", help="run the emulator in this bubblewrap")
    p.add_argument("--jobs", type=int, default=4, help="boots at the same time")
    p.add_argument("--scenario", action="append", choices=SCENARIOS, help="default: all")
    p.add_argument("--ci", action="store_true", help="cut only the named part that the check runs, not every unit")
    p.add_argument("--at", type=int, help="boot one cut of one --scenario: the unit, from 1")
    p.add_argument("--state", choices=STATES, default="torn", help="with --at")
    p.add_argument("--fault", choices=("in-place", "ignore-state", "drop-op", "dma-reads-flash"),
                   help="break something on purpose, to see the check fail")
    a = p.parse_args(argv)
    names = a.scenario or list(SCENARIOS)
    if a.at is not None and len(names) != 1:
        p.error("--at needs exactly one --scenario")
    if a.at is not None and not a.keep:
        p.error("--at needs --keep DIR, where the cut flash file stays")

    started = time.monotonic()
    keep = smoke.keep_folder(a.keep, "sim-powercut")
    _, layout = mkflash.read_layout(a.layout)
    sim = Sim(a, keep)
    report, failures = ["tufty2350-sim-powercut"], []
    try:
        found = setup(sim, names, a, layout)
        print("recording runs: %.0f s" % (time.monotonic() - started), flush=True)
        report.append("no access to flash or PSRAM during an erase or program was seen in the runs that save"
                      " (%d erase and %d program calls)" % tuple(sim.timed))
        waiting = []
        with concurrent.futures.ThreadPoolExecutor(a.jobs) as pool:
            for name in names if a.at is None else ():
                start, todo, extra = found[name]
                chosen = ci_cuts(name, todo) if a.ci else {n: STATES for n in range(1, len(todo) + 1)}
                waiting.append(sweep(pool, sim, name, start, todo, extra, chosen, a, layout))
            for finish in waiting:
                text, bad = finish()
                report += text
                failures += bad
                print("\n".join(text), flush=True)
        if a.at is not None:
            name, (start, todo, extra) = names[0], found[names[0]]
            if not 0 < a.at <= len(todo):
                raise Failed("%s has units 1 to %d" % (name, len(todo)))
            image = cut_image(start, todo, a.at, a.state)
            path = os.path.join(keep, "cut-%s-%d-%s.bin" % (name, a.at, a.state))
            with open(path, "wb") as f:
                f.write(image)
            result = boot_cut(sim, "%s-one" % name, image, extra)
            judge(name, result, extra, start, layout)
            result.pop("flash", None)
            report += ["unit %d of %d: %s at 0x%06x, %s" % (a.at, len(todo), "erase" if todo[a.at - 1][0]
                                                           else "program", todo[a.at - 1][1], a.state),
                       "result: %s" % result["cell"]]
            report += ["  %s: %s" % (k, result[k]) for k in sorted(result) if k not in ("cell", "problems")]
            report += ["cut flash file: %s" % path]
            failures += result["problems"]
    except Failed as e:
        failures.append(str(e))
    again = "%s%s%s%s" % (a.reproduce, "".join(" --scenario " + n for n in a.scenario or ()),
                          " --ci" if a.ci else "",
                          "" if a.at is None else " --at %d --state %s --keep DIR" % (a.at, a.state))
    if failures:
        report += [""] + failures[:20] + ["%d failures" % len(failures)]
    spent = os.times()
    cpu = "" if a.sandbox else " %.0f s of CPU," % sum(spent[:4])
    report += ["", "run again: " + again, "total %.0f s wall,%s %d jobs" % (time.monotonic() - started, cpu, a.jobs),
               "result: %s" % ("FAIL" if failures else "ok")]
    text = smoke.scrub("\n".join(report) + "\n")
    print(text if a.at is not None else "\n".join(report[-30 if failures else -4:]))
    if a.report:
        os.makedirs(a.report, exist_ok=True)
        with open(os.path.join(a.report, "report.txt"), "w") as f:
            f.write(text)
    if not a.keep:
        shutil.rmtree(keep, ignore_errors=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
