#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Records the comparison steps on a badge or in the emulator (task E21), and
compares two records. See docs/emulator-badge-comparison.md.

    simrecord.py steps                                   the steps, times and button lists
    simrecord.py emulator --uf2 F --work DIR --program P [--pair-drive D] [--from STEP]
    simrecord.py badge    --uf2 F --work DIR --serial S --go [--pair-drive D] [--from STEP]
    simrecord.py compare  EMULATOR.json BADGE.json [--out REPORT.md]
    simrecord.py sheet    EMULATOR.json --out SHEET.html

`badge` erases both volumes of the badge and needs a backup and --go. It never
flashes. Both recordings read the firmware back from the flash and refuse a
badge that does not hold the UF2. The work folder and the sheet hold pictures
of the firmware: keep them outside the repository and publish neither.
"""

import argparse
import ast
import base64
import html
import json
import os
import struct
import sys
import time

import cutloop
import repl
import simcompare
import simsides
import simsteps
from simsides import BOOTED, RECOVERY, SideError, Stopped, sha256

FLASH_BASE = 0x10000000
# The RP2350-E10 block that picotool adds. It is not a part of the image.
E10_BLOCK = 0x10FFFF00


def uf2_ranges(data):
    """[(address, bytes)] that the UF2 writes, neighbours joined."""
    blocks = {}
    if not data or len(data) % 512:
        raise SideError("not a whole UF2")
    for at in range(0, len(data), 512):
        magic0, magic1, _, address, size, _, _, _ = struct.unpack_from("<8I", data, at)
        if (magic0, magic1) != (0x0A324655, 0x9E5D5157):
            raise SideError("not a UF2: block %d" % (at // 512))
        if address != E10_BLOCK:
            blocks[address] = data[at + 32:at + 32 + size]
    out = []
    for address in sorted(blocks):
        if out and out[-1][0] + len(out[-1][1]) == address:
            out[-1][1].extend(blocks[address])
        else:
            out.append((address, bytearray(blocks[address])))
    return [(address, bytes(content)) for address, content in out]


IDENTITY = """
import binascii, hashlib, os, sys, uctypes
print('ID ' + repr((os.uname().version, sys.implementation._machine)))
h = hashlib.sha256()
for start, size in %r:
    for at in range(start, start + size, 4096):
        h.update(uctypes.bytearray_at(at, min(4096, start + size - at)))
print('FLASH ' + binascii.hexlify(h.digest()).decode())
"""


def identify(side, uf2):
    """What names the image. Refuses a badge that holds another one."""
    with open(uf2, "rb") as f:
        data = f.read()
    ranges = uf2_ranges(data)
    if any(a < FLASH_BASE for a, _ in ranges):
        raise SideError("the UF2 writes outside of the flash")
    lines = side.run(IDENTITY % ([(a, len(c)) for a, c in ranges],)).splitlines()
    version, machine = ast.literal_eval(Recorder.tagged(lines, "ID"))
    found, wanted = Recorder.tagged(lines, "FLASH"), sha256(b"".join(c for _, c in ranges))
    if found != wanted:
        raise SideError("the %s does not hold this UF2: it runs %r, and its flash differs from the file"
                        % (side.name, version))
    return {"uf2_sha256": sha256(data), "flash_sha256": found, "version": version, "machine": machine}


class _Step:
    def __init__(self, recorder, id):
        self.recorder, self.id = recorder, id

    def __enter__(self):
        r = self.recorder
        r.record = {"console": {}, "state": {}, "facts": {}, "screens": [], "notes": {}}
        r.current, r.began = self.id, time.time()
        r.side.badge.mark("step " + self.id)
        r.late("between the steps")
        r.say("== %s  %s" % (self.id, simsteps.BY_ID[self.id].title))

    def __exit__(self, kind, error, trace):
        r = self.recorder
        if isinstance(error, (SideError, repl.ReplError, repl.ReplTimeout, OSError)):
            # The step's own result: a side that stops is recorded, and this
            # recording ends here.
            r.record["stopped"] = "%s: %s" % (type(error).__name__, error)
            r.take("until it stopped")
        elif error is not None:
            return
        r.record["seconds"] = round(time.time() - r.began, 1)
        r.data["steps"][self.id] = r.record
        r.save()
        r.current = None


class Recorder:
    """What the steps of simsteps.py use."""

    SOFT_S = 60.0  # how long a soft reset may take

    def __init__(self, side, path, data, pair_drive=None, cuts=3, say=print):
        self.side, self.path, self.data = side, path, data
        self.pair_drive, self.cuts, self.say = pair_drive, cuts, say
        self.shots = os.path.join(side.work, "shots")
        os.makedirs(self.shots, exist_ok=True)
        self.record = self.current = None
        self.mark = 0

    def save(self):
        with open(self.path + ".new", "w") as f:
            json.dump(self.data, f, indent=1, sort_keys=True, ensure_ascii=False)
            f.write("\n")
        os.replace(self.path + ".new", self.path)

    def step(self, id):
        return _Step(self, id)

    # -- the console --

    def take(self, part, restarted=False):
        """Puts the lines since the last take into the record. After a restart
        they begin where the port last closed: what is before is our own
        typing at the prompt."""
        records = self.side.badge._records(self.mark)
        self.mark = self.side.badge.status()["offset"]
        if restarted:
            closed = [i for i, x in enumerate(records) if x["d"] == "ev" and x["s"].startswith("close")]
            records = records[closed[-1]:] if closed else records
        lines = [x.text for x in repl.logparse.lines(records)]
        name, n = part, 2
        while name in self.record["console"]:
            name, n = "%s %d" % (part, n), n + 1
        self.record["console"][name] = lines

    def late(self, part):
        """Lines that came after the last take, so that none is lost."""
        if any(x.text.strip() for x in repl.logparse.lines(self.side.badge._records(self.mark))):
            self.take(part)

    def aside(self, part, since):
        """Lines that are kept in the record and not compared."""
        records = self.side.badge._records(since)
        self.record.setdefault("console not compared", {})[part] = [x.text for x in repl.logparse.lines(records)]

    # -- what a step does --

    @staticmethod
    def tagged(lines, tag):
        for line in reversed(lines):
            if line.startswith(tag + " "):
                return line[len(tag) + 1:]
        raise SideError("no %s line from the badge" % tag)

    def run(self, code):
        """At the prompt. What the recorder types and reads there is not a part
        of the record; what the badge printed until then is."""
        if self.current:
            self.late("until the prompt")
        out = self.side.run(code)
        self.side.quiet(0.3)
        self.mark = self.side.badge.status()["offset"]
        return out

    def fact(self, name, value):
        self.record["facts"][name] = value

    def note(self, name, value):
        """Kept in the record, not compared."""
        self.record["notes"][name] = value

    def boot(self):
        """A restart, with both clocks set to the same time before it."""
        self.set_clock()
        self.side.restart()
        self.take("boot", restarted=True)

    def hold_c(self):
        self.side.hold_c()
        self.take("boot with C held", restarted=True)

    def _shot(self, n):
        return os.path.join(self.shots, "%s-%02d.png" % (self.current, n))

    def _pictures(self, texts, answer):
        for button, text in texts:
            n = len(self.record["screens"]) + 1
            shot = self._shot(n)
            entry = {"button": button, "shows": text}
            if os.path.isfile(shot) and self.side.name == "emulator":
                entry["shot"] = os.path.basename(shot)
            self.record["screens"].append(entry)
        if answer is not None:
            self.record.setdefault("judged", []).append(answer)

    def look(self, text):
        shot = self._shot(len(self.record["screens"]) + 1)
        self._pictures([(None, text)], self.side.look(text, shot))

    def walk(self, name, line=None):
        first = len(self.record["screens"])
        presses = simsteps.WALKS[name]
        answer = self.side.walk(presses, lambda n: self._shot(first + n))
        self._pictures(presses, answer)
        if line:
            self.side.wait_line(line, self.mark, 30.0)
        self.take("buttons")

    def probe(self):
        """Stops the shell and reads what the badge has. The next step must
        restart it."""
        lines = self.run(simsteps.STATE).splitlines()
        self.record["state"] = json.loads(self.tagged(lines, "STATE"))

    def set_clock(self):
        if self.run(simsteps.SET_CLOCK % simsteps.CLOCK).strip() != "0":
            raise SideError("the clock could not be set")

    def drive(self, operations, cut=None):
        self.set_clock()
        self.side.disk_mode()
        self.take("disk mode", restarted=True)
        # In front of the person's work with the cable: the same screen.
        self.look("USB DISK MODE")
        if cut:
            since = self.mark
            self.note("cut", self.side.cut_copy(*cut))
            self.aside("the cut", since)
            self.mark = self.side.badge.status()["offset"]
        self.late("before the eject")
        since = self.mark
        self.side.edit(operations)
        self.aside("boot after the drive", since)
        self.mark = self.side.badge.status()["offset"]

    def feed(self, code, ready, data, last):
        """Runs code that reads `data` from the console. Returns its lines. The
        code answers each 4096 bytes, because a badge that writes its flash
        takes nothing, and the multiplexer then gives the port up."""
        side = self.side
        side.prompt()
        since = side.badge.mark("feed")
        side.badge.exec_nowait(code)
        side.wait_line(ready, since)
        for at in range(0, len(data), 4096):
            block = data[at:at + 4096]
            side.badge.write(block, log="[%d bytes]" % len(block))
            side.wait_line("^left %d$" % (len(data) - at - len(block)), since)
        side.wait_line("^" + last, since, 300.0)
        side.quiet(0.3)
        self.mark = side.badge.status()["offset"]
        return [x.text for x in side.badge.lines_since(since)]

    def endless(self, code):
        side = self.side
        side.prompt()
        since = side.badge.mark("endless")
        side.badge.exec_nowait(code)
        side.wait_line("x{60}", since)
        time.sleep(1)
        stopped = side.badge.interrupt(timeout=20.0)
        side.quiet(0.3)
        self.mark = side.badge.status()["offset"]
        return stopped

    def soft_reset(self):
        """Ctrl-D at the prompt that a recovery boot left. A side that stops is
        the step's result, and it is brought back."""
        side = self.side
        self.mark = side.badge.mark("soft reset")
        try:
            side.badge.write(b"\x04")
            side.wait_line(BOOTED + "|" + RECOVERY, self.mark, self.SOFT_S)
            side.quiet()
            closed = any(x["d"] == "ev" and x["s"].startswith("close") for x in side.badge._records(self.mark))
            result = "restarted the whole badge" if closed else "started the shell again"
        except (SideError, OSError):
            result = "no answer in %d s" % self.SOFT_S
        self.fact("after the soft reset", result)
        self.take("soft reset")
        if result.startswith("no answer"):
            since = self.mark
            side.recover()
            self.aside("boot after the recorder brought it back", since)
            self.mark = side.badge.status()["offset"]

    def no_battery(self):
        self.side.no_battery()

    def cut_save(self, number, loop):
        side = self.side
        self.late("until the prompt")
        side.prompt()
        since = side.badge.mark("saves %d" % number)
        pairs = (("clock", None), ("clock", "minutely"), (None, "minutely"))
        side.badge.exec_nowait("print()\n" + loop.loop_code(number, pairs))
        side.wait_line(r"^CUTLOOP saved ", since)
        side.cut_power(number, self.cuts)
        self.aside("saves, cut and boot %d" % number, since)
        self.mark = side.badge.status()["offset"]
        saved = loop.parse_saved([x.text for x in side.badge.lines_since(since)])
        check = loop.parse_check(self.run(loop.check_code()).splitlines())
        return dict(loop.judge(saved, check, pairs), private=check["private"])


# ---- the command line ----


def outside_repository(path):
    real = os.path.realpath(path)
    while real != os.path.dirname(real):
        if os.path.exists(os.path.join(real, ".git")):
            sys.exit("simrecord: %s is in a Git checkout. It would hold pictures of the firmware: name a folder"
                     " outside." % path)
        real = os.path.dirname(real)


def groups_from(step):
    """The groups that still run: from the one with this step."""
    if step is None:
        return simsteps.GROUPS
    for i, (_, steps) in enumerate(simsteps.GROUPS):
        if step in [s.id for s in steps]:
            return simsteps.GROUPS[i:]
    sys.exit("simrecord: no step %s" % step)


def record(a, side, path):
    data = {"schema": 1, "side": side.name, "clock": simsteps.CLOCK, "steps": {}, "sessions": []}
    if a.start:
        with open(path) as f:
            data = json.load(f)
    try:
        side.open()
        image = identify(side, a.uf2)
        if a.start and data["image"] != image:
            raise SideError("the record is of another image")
        data["image"] = image
        data["sessions"].append(time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()))
        r = Recorder(side, path, data, a.pair_drive, a.cuts)
        r.record = {"screens": []}
        print("the %s holds the UF2 %s, version %s" % (side.name, image["uf2_sha256"], image["version"]))
        # The same content of the drive for the first group.
        groups = groups_from(a.start)
        if side.name == "badge" or a.start:
            print("== the drive gets clock and minutely, and nothing else")
            side.disk_mode()
            operations = simsteps.start_drive()
            if groups[0][0] is simsteps.broken_app:
                operations.pop()  # H5.07 deleted minutely
            side.edit(operations)
        side.prompt()
        side.quiet(0.3)
        r.mark = side.badge.status()["offset"]
        for group, _ in groups:
            group(r)
        if side.name == "badge":
            now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
            side.run(simsteps.SET_CLOCK % now)
            print("the badge's clock is set to %s UTC" % now)
    except (SideError, repl.ReplError, repl.ReplTimeout, OSError) as e:
        print("simrecord: stopped: %s" % e, file=sys.stderr)
        done = list(data["steps"])
        print("The steps so far are in %s. After the cause is found, go on with --from STEP; the last one recorded"
              " is %s." % (path, done and [s.id for s in simsteps.STEPS if s.id in done][-1] or "none"), file=sys.stderr)
        return 1
    finally:
        side.close()
    print("recorded in %s" % path)
    return 0


def sheet(data, shots):
    """The emulator's pictures beside the presses, as one page."""
    out = ["<!doctype html><meta charset=utf-8><title>Screens to compare</title><style>body{font:16px sans-serif;"
           "margin:16px}figure{display:inline-block;width:320px;margin:0 16px 16px 0;vertical-align:top}"
           "img{border:1px solid #888}h2{border-top:2px solid;padding-top:8px}</style>"
           "<h1>Screens to compare</h1><p>Made on this computer from the firmware. Do not publish. Times on a clock may"
           " differ.</p>"]
    for step in simsteps.STEPS:
        if step.id not in data["steps"]:
            continue
        out.append("<h2>%s: %s</h2>" % (html.escape(step.id), html.escape(step.title)))
        for n, x in enumerate(data["steps"][step.id]["screens"], 1):
            with open(os.path.join(shots, os.path.basename(x["shot"])), "rb") as f:
                picture = base64.b64encode(f.read()).decode()
            press = "press <b>%s</b>: " % x["button"].upper() if x["button"] else ""
            out.append('<figure><img width=320 height=240 src="data:image/png;base64,%s"><figcaption>%d. %s%s'
                       '</figcaption></figure>' % (picture, n, press, html.escape(x["shows"])))
    return "\n".join(out) + "\n"


def steps_table():
    out = ["| Step | What | Presses | Cable | Badge time |", "| --- | --- | --- | --- | --- |"]
    for s in simsteps.STEPS:
        out.append("| %s | %s | %d | %d | %d s |" % (s.id, s.title, s.presses, s.cables, s.seconds))
    out.append("| Total | | %d | %d | %.0f min |" % (
        sum(s.presses for s in simsteps.STEPS), sum(s.cables for s in simsteps.STEPS),
        sum(s.seconds for s in simsteps.STEPS) / 60))
    return "\n".join(out)


def press_lists():
    out = []
    for id, presses in simsteps.WALKS.items():
        out += ["**%s**" % id, ""]
        out += ["%d. %s: %s" % (n, button.upper(), text) for n, (button, text) in enumerate(presses, 1)] + [""]
    return "\n".join(out).rstrip()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("steps")
    for name in ("emulator", "badge"):
        q = sub.add_parser(name)
        q.add_argument("--uf2", required=True)
        q.add_argument("--sha256", help="refuse a UF2 with another digest")
        q.add_argument("--work", required=True, help="folder for the record, the logs and the pictures")
        q.add_argument("--pair-drive", help="output of nix build .#ctf-drive, for the step PAIR")
        q.add_argument("--from", dest="start", metavar="STEP", help="go on with the group of this step")
        q.add_argument("--cuts", type=int, default=3, help="power cuts of H8.1 (default 3)")
        if name == "emulator":
            q.add_argument("--program", required=True, help="bin/sim-run of nix build .#sim-run")
        else:
            q.add_argument("--serial", required=True)
            q.add_argument("--go", action="store_true", help="both volumes of the badge are backed up; erase them")
    q = sub.add_parser("compare")
    q.add_argument("a")
    q.add_argument("b")
    q.add_argument("--out")
    q = sub.add_parser("sheet")
    q.add_argument("record")
    q.add_argument("--out", required=True)
    a = p.parse_args(argv)

    if a.command == "steps":
        print(steps_table() + "\n\n" + press_lists())
        return 0
    if a.command == "compare":
        with open(a.a) as f, open(a.b) as g:
            one, two = json.load(f), json.load(g)
        try:
            results = simcompare.compare(one, two)
        except simcompare.OtherImage as e:
            print("simrecord: not compared: %s" % e, file=sys.stderr)
            return 2
        text = simcompare.report(one, two, results)
        if a.out:
            with open(a.out, "w") as f:
                f.write(text)
        print(text)
        return 1 if any(x["verdict"] == simcompare.DIFFERENT for x in results) else 0
    if a.command == "sheet":
        outside_repository(a.out)
        with open(a.record) as f:
            data = json.load(f)
        with open(a.out, "w") as f:
            f.write(sheet(data, os.path.join(os.path.dirname(os.path.realpath(a.record)), "shots")))
        print("wrote %s" % a.out)
        return 0

    outside_repository(a.work)
    if a.sha256:
        with open(a.uf2, "rb") as f:
            found = sha256(f.read())
        if found != a.sha256.lower():
            sys.exit("simrecord: %s has the SHA-256 %s" % (a.uf2, found))
    if a.command == "badge":
        if not a.go:
            print("This erases the settings volume and every file on the badge's drive, and cuts its power. Back up both"
                  " volumes first (docs/emulator-badge-comparison.md), then add --go. Nothing was touched.")
            return 0
        side = simsides.Hardware(a.work, a.serial)
    else:
        apps = os.path.join(os.path.realpath(a.work), "apps")
        if not os.path.isdir(apps):
            for name in ("clock", "minutely"):
                for rel, source in simsides.tree(os.path.join(simsteps.REPOSITORY, "apps", name)):
                    target = os.path.join(apps, name, rel)
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with open(source, "rb") as f, open(target, "wb") as g:
                        g.write(f.read())
        side = simsides.Emulator(a.work, a.program, a.uf2, apps)
    return record(a, side, os.path.join(side.work, side.name + ".json"))


if __name__ == "__main__":
    sys.exit(main())
