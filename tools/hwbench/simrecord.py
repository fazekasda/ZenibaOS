#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Records the comparison steps on a badge or in the emulator (task E21), and
compares two records. See docs/emulator-badge-comparison.md.

    simrecord.py steps                                   the steps, times and button lists
    simrecord.py emulator --uf2 F --work DIR --program P [--pair-drive D] [--from STEP]
    simrecord.py badge    --uf2 F --work DIR --serial S --backup B --go [--pair-drive D] [--from STEP]
    simrecord.py compare  EMULATOR.json BADGE.json [--out REPORT.md]
    simrecord.py sheet    EMULATOR.json --out SHEET.html

`badge` erases both volumes of the badge. It needs --go and a backup made by
simbackup.py, which it checks first. It never flashes. Both recordings read the
firmware back from the flash and refuse a badge that does not hold the UF2. The
work folder and the sheet hold pictures of the firmware: keep them outside the
repository and publish neither.
"""

import argparse
import ast
import base64
import html
import json
import os
import re
import struct
import subprocess
import sys
import time

import cutloop
import repl
import simbackup
import simcompare
import simsides
import simsteps
from simsides import BOOTED, RECOVERY, SideError, sha256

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
    return {"uf2_sha256": sha256(data), "flash_sha256": found, "version": version, "machine": machine,
            "flash_ranges": [[a, a + len(c)] for a, c in ranges]}


def read_log(path, offset):
    """(records, the offset behind the last of them). A record that is still
    being written stays for the next time, and so does all that comes later."""
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read()
    data = data[:data.rfind(b"\n") + 1]
    out = []
    for raw in data.splitlines():
        out.append(json.loads(raw.decode("utf-8", "backslashreplace")))
    return out, offset + len(data)


def texts(records):
    return [x.text for x in repl.logparse.lines(records)]


def closes(records):
    """Where the port closed."""
    return [i for i, x in enumerate(records) if x["d"] == "ev" and x["s"].startswith("close")]


def _whole(window, i, records):
    """Is this a whole KeyboardInterrupt traceback from line i of the window
    on? Returns the index of its last line, or None."""
    last = next((n for n in range(i + 1, len(window)) if not window[n][:1].isspace()), None)
    if last is None or window[last].strip() not in (simsteps.CTRL_C, simsteps.CTRL_C + ":"):
        return None
    if any(repl.logparse.PROMPT.strip() in x for x in window[i:last]):
        return None  # a prompt joined to one of its lines: the exception is a later one
    if last == len(window) - 1:
        rx = next(x for x in reversed(records) if x["d"] == "rx")
        if rx.get("p"):
            return None  # its last line has no end yet
    return last


def answers(records):
    """The lines where a traceback begins that answers a Ctrl-C of the recorder.

    Excused is only a complete KeyboardInterrupt traceback whose first and last
    line came after one logged Ctrl-C and before the next prompt, close or
    Ctrl-C, and only the first traceback there. Everything else is a crash,
    also when in doubt.

    "After" needs both the place in the log and the time. The multiplexer logs
    the beginning of a line that just came in behind a write that came later."""
    found, out = repl.logparse.lines(records), []
    sent = [i for i, x in enumerate(records) if x["d"] == "tx" and "\x03" in x["s"]]
    prompt = repl.logparse.PROMPT.strip()
    for at in sent:
        end = min([i for i in sent + closes(records) if i > at], default=len(records))
        before, window = texts(records[:at]), texts(records[:end])
        first = len(before)
        # The line that the Ctrl-C cut in two can become the prompt.
        if before and window[first - 1] != before[-1] and prompt in window[first - 1]:
            continue
        for i in range(first, len(window)):
            if prompt in window[i]:
                break
            if re.search(simsteps.CRASHES[0], window[i]):
                last = _whole(window, i, records[:end])
                if last is not None and min(found[i].m, found[last].m) >= records[at]["m"]:
                    out.append(i)
                break
    return out


# What can go wrong at the bench. It is written into the record, and the
# recording ends with a message in place of a traceback.
TROUBLE = (SideError, repl.ReplError, repl.ReplTimeout, OSError, RuntimeError, ValueError, subprocess.SubprocessError,
           KeyboardInterrupt)


def reason(error):
    if isinstance(error, KeyboardInterrupt):
        return "KeyboardInterrupt: Ctrl-C at the terminal"
    detail = getattr(error, "stderr", None)
    if isinstance(detail, bytes):
        detail = detail.decode("utf-8", "replace")
    return "%s: %s%s" % (type(error).__name__, error, " " + detail.strip() if detail else "")


class _Step:
    def __init__(self, recorder, id):
        self.recorder, self.id = recorder, id

    def __enter__(self):
        r = self.recorder
        r.record = {"console": {}, "state": {}, "facts": r.pending_facts, "screens": [], "notes": {},
                    "console not compared": r.pending, "answers to Ctrl-C": r.pending_answers}
        r.pending, r.pending_facts, r.pending_answers = {}, {}, {}
        r.current, r.began = self.id, time.time()
        r.late("between the steps")
        r.side.badge.mark("step " + self.id)
        r.say("== %s  %s" % (self.id, simsteps.BY_ID[self.id].title))

    def __exit__(self, kind, error, trace):
        r = self.recorder
        if error is not None:
            # The step's own result: a side that stops is recorded, and this
            # recording ends here.
            r.stopped_in = self.id
            r.record["stopped"] = reason(error)
            if r.side.ended():
                r.record["notes"]["the side"] = r.side.ended()
            try:
                r.take("until it stopped")
            except Exception as e:  # noqa: BLE001 the first error is the one to report
                r.record["notes"]["the last lines"] = reason(e)
        r.record["seconds"] = round(time.time() - r.began, 1)
        old = r.data["steps"].get(self.id)
        if old is not None:
            r.data.setdefault("replaced", {}).setdefault(self.id, []).append(old)
        r.data["steps"][self.id] = r.record
        r.save()
        r.current = None


class Recorder:
    """What the steps of simsteps.py use."""

    SOFT_S = 60.0  # how long a soft reset may take

    def __init__(self, side, path, data, pair_drive=None, say=print):
        self.side, self.path, self.data = side, path, data
        self.pair_drive, self.say = pair_drive, say
        self.shots = os.path.join(side.work, "shots")
        os.makedirs(self.shots, exist_ok=True)
        self.record = self.current = self.stopped_in = None
        # Lines and closes of the port between two steps, for the next one's record.
        self.pending, self.pending_facts, self.pending_answers = {}, {}, {}
        self.mark = 0

    def save(self):
        with open(self.path + ".new", "w") as f:
            json.dump(self.data, f, indent=1, sort_keys=True, ensure_ascii=False)
            f.write("\n")
        os.replace(self.path + ".new", self.path)

    def step(self, id):
        return _Step(self, id)

    # -- the console --

    def _advance(self):
        """The records since the mark. The mark moves to the end of what was
        read, not of the log, so that no line falls between two reads."""
        records, self.mark = read_log(self.side.log, self.mark)
        return records

    @staticmethod
    def _put(parts, part, lines):
        name, n = part, 2
        while name in parts:
            name, n = "%s %d" % (part, n), n + 1
        parts[name] = lines
        return name

    def take(self, part, restarted=False):
        """Puts the lines since the mark into the record. After a restart they
        begin where the port first closed. What is before is our own typing at
        the prompt and is kept beside it. How often the port closed is
        compared, so a second restart shows, and so do the lines before it."""
        records = self._advance()
        closed = closes(records)
        if restarted and closed:
            self._keep("at the prompt, before " + part, records[:closed[0]])
            records = records[closed[0]:]
        self._closed(self._put(self.record["console"], part, texts(records)), len(closed), restarted)

    def _closed(self, part, n, restarted=False):
        """Compared: how often the port closed in a part. Without a planned
        restart it is written down only if it closed, and is then a failure."""
        if restarted or n:
            self._put(self.record["facts"] if self.current else self.pending_facts, "port closed: " + part, n)

    def late(self, part):
        """Lines that came after the last take, so that none is lost."""
        records, _ = read_log(self.side.log, self.mark)
        if any(x.strip() for x in texts(records)) or closes(records):
            self.take(part)

    def _keep(self, part, records, last=None):
        """Keeps the lines, or the last of them, beside the comparison, and
        which of them answer our own Ctrl-C. Returns the part's name."""
        lines, begins = texts(records), answers(records)
        if not any(x.strip() for x in lines):
            return part
        cut = max(0, len(lines) - last) if last else 0
        now = self.current is not None
        name = self._put(self.record["console not compared"] if now else self.pending, part, lines[cut:])
        begins = [i - cut for i in begins if i >= cut]
        if begins:
            (self.record["answers to Ctrl-C"] if now else self.pending_answers)[name] = begins
        return name

    def aside(self, part, restarted=False, count=True):
        """The lines since the mark, kept in the record and not compared. How
        often the port closed is compared, also when no line came with it.
        Without `count` it is only a note, because the sides differ there."""
        records = self._advance()
        part, closed = self._keep(part, records), len(closes(records))
        if count:
            self._closed(part, closed, restarted)
        elif self.current:
            self.note("port closed: " + part, closed)

    # -- what a step does --

    @staticmethod
    def tagged(lines, tag):
        for line in reversed(lines):
            if line.startswith(tag + " "):
                return line[len(tag) + 1:]
        raise SideError("no %s line from the badge" % tag)

    def run(self, code):
        """At the prompt. What the badge printed until then is compared. What it
        prints from the Ctrl-C to the end of the code is kept beside it."""
        if self.current:
            self.late("until the prompt")
        else:
            self.aside("between the steps")
        try:
            out = self.side.run(code)
            self.side.quiet(0.3)
        finally:
            self.aside("at the prompt")
        return out

    def digest(self, path):
        """The SHA-256 that the last probe() read for a file."""
        return self.record["state"]["public files"].get(path)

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
        """As boot(). The clock is set here too, so that the lines are the same
        when a recording goes on at this step."""
        self.set_clock()
        self.side.hold_c()
        self.take("boot with C held", restarted=True)

    def _shot(self, n):
        return os.path.join(self.shots, "%s-%02d.png" % (self.current, n))

    def _pictures(self, presses, answers):
        for i, (button, text) in enumerate(presses):
            n = len(self.record["screens"]) + 1
            shot = self._shot(n)
            entry = {"button": button, "shows": text}
            if os.path.isfile(shot) and self.side.name == "emulator":
                entry["shot"] = os.path.basename(shot)
            if answers is not None:
                entry["judged"] = answers[i]
            self.record["screens"].append(entry)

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
            self.late("before the cut")
            self.note("cut", self.side.cut_copy(*cut))
            self.aside("the cut", count=False)
        self.late("before the eject")
        self.side.edit(operations)
        self.aside("boot after the drive", restarted=True)

    def feed(self, code, ready, data, last):
        """Runs code that reads `data` from the console. Returns its lines. The
        code answers each 4096 bytes, because a badge that writes its flash
        takes nothing, and the multiplexer then gives the port up."""
        side = self.side
        self.late("until the prompt")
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
        self.aside("a file sent to the badge")
        return [x.text for x in side.badge.lines_since(since)]

    def endless(self, code):
        side = self.side
        self.late("until the prompt")
        side.prompt()
        since = side.badge.mark("endless")
        side.badge.exec_nowait(code)
        side.wait_line("x{60}", since)
        time.sleep(1)
        stopped = side.badge.interrupt(timeout=20.0)
        side.quiet(0.3)
        records = self._advance()
        self._closed(self._keep("endless output, its last lines", records, last=20), len(closes(records)))
        self.note("endless output, lines", len(texts(records)))
        return stopped

    def soft_reset(self):
        """Ctrl-D at the prompt that a recovery boot left. A side that stops is
        the step's result, and it is brought back. A hang and a port that went
        away are two results."""
        side, error = self.side, None
        self.late("until the soft reset")
        since = side.badge.mark("soft reset")
        try:
            side.badge.write(b"\x04")
            side.badge.expect(BOOTED + "|" + RECOVERY, self.SOFT_S, since)
            side.quiet()
        except (repl.ReplTimeout, OSError) as e:
            error = e
        closed = len(closes(read_log(side.log, since)[0]))
        connected = side.badge.connected()
        if error is None:
            result = "restarted the whole badge" if closed else "started the shell again"
        elif not connected:
            result = "the port is gone"
        elif isinstance(error, repl.ReplTimeout):
            result = "no answer in %d s" % self.SOFT_S
        else:
            result = "the port took no bytes"
        self.fact("after the soft reset", result)
        self.fact("soft reset: the port closed, times", closed)
        self.fact("soft reset: the port is there at the end", connected)
        self.fact("soft reset: error", "none" if error is None else type(error).__name__)
        if error is not None:
            self.note("soft reset: error", reason(error))
            self.note("soft reset: the side", side.ended())
        self.take("soft reset")
        if error is not None:
            side.recover()
            self.aside("boot after the recorder brought it back", count=False)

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
        side.cut_power(number, simsteps.CUTS)
        self.aside("saves, cut and boot %d" % number, restarted=True)
        saved = loop.parse_saved([x.text for x in side.badge.lines_since(since)])
        check = loop.parse_check(self.run(loop.check_code()).splitlines())
        return dict(loop.judge(saved, check, pairs), private=check["private"])


# ---- the command line ----


def outside_repository(path):
    if simbackup.in_checkout(path):
        sys.exit("simrecord: %s is in a Git checkout. It would hold pictures of the firmware: name a folder"
                 " outside." % path)


def groups_from(step):
    """The groups that still run: from the one with this step."""
    if step is None:
        return simsteps.GROUPS
    for i, (_, steps) in enumerate(simsteps.GROUPS):
        if step in [s.id for s in steps]:
            return simsteps.GROUPS[i:]
    sys.exit("simrecord: no step %s" % step)


def record(a, side, path):
    data = {"schema": 2, "side": side.name, "serial": side.serial, "clock": simsteps.CLOCK, "steps": {}, "sessions": []}
    if a.start:
        with open(path) as f:
            data = json.load(f)
        found = str(data.get("side")), str(data.get("serial"))
        if (found[0], found[1].lower()) != (side.name, side.serial.lower()):
            side.close()
            sys.exit("simrecord: %s is the record of the %s %s, not of the %s %s. Nothing was touched."
                     % (path, *found, side.name, side.serial))
    r, goes_on = None, a.start or simsteps.STEPS[0].id
    try:
        side.open()
        image = identify(side, a.uf2)
        if a.start and data["image"] != image:
            raise SideError("the record is of another image")
        data["image"] = image
        data["sessions"].append(time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()))
        r = Recorder(side, path, data, a.pair_drive)
        r.mark = side.badge.status()["offset"]
        print("the %s holds the UF2 %s, version %s" % (side.name, image["uf2_sha256"], image["version"]))
        # The same content of the drive for the first group.
        groups = groups_from(a.start)
        if side.name == "badge" or a.start:
            print("== the drive gets clock and minutely, and nothing else")
            if a.start:
                side.restart()  # a stop can have left it in disk mode
            side.disk_mode()
            operations = simsteps.start_drive()
            if groups[0][0] is simsteps.broken_app:
                operations.pop()  # H5.07 deleted minutely
            side.edit(operations)
        side.prompt()
        side.quiet(0.3)
        r.aside("the start of the recording", count=False)
        for group, steps in groups:
            goes_on = steps[0].id
            group(r)
        if side.name == "badge":
            now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
            side.run(simsteps.SET_CLOCK % now)
            print("the badge's clock is set to %s UTC" % now)
    except TROUBLE as e:
        at = r.stopped_in if r is not None else None
        where = "in the step " + at if at else "outside of a step"
        data.setdefault("stops", []).append("%s: %s" % (where, reason(e)))
        if r is not None:
            r.save()
        print("simrecord: stopped %s: %s" % (where, reason(e)), file=sys.stderr)
        if os.path.exists(path):
            print("The record is in %s. After the cause is found, go on with --from %s. Before that, on a badge: press"
                  " RESET, with the battery connected." % (path, at or goes_on), file=sys.stderr)
        else:
            print("Nothing was recorded yet. After the cause is found, start the same command again, without --from."
                  " Before that, on a badge: press RESET, with the battery connected.", file=sys.stderr)
        return 130 if isinstance(e, KeyboardInterrupt) else 1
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
        if name == "emulator":
            q.add_argument("--program", required=True, help="bin/sim-run of nix build .#sim-run")
        else:
            q.add_argument("--serial", required=True)
            q.add_argument("--backup", help="the folder that simbackup.py save made of this badge")
            q.add_argument("--go", action="store_true", help="erase both volumes of the badge")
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
        return 0 if simcompare.clean(results) else 1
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
        if not a.go or not a.backup:
            print("This erases the settings volume and every file on the badge's drive, and cuts its power. Back up the"
                  " badge first with simbackup.py, then add --backup FOLDER and --go. Nothing was touched.")
            return 0
        try:
            simbackup.check(a.backup, a.serial)
        except simbackup.BackupError as e:
            sys.exit("simrecord: the backup is not good: %s. Nothing was touched." % e)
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
    path = os.path.join(side.work, side.name + ".json")
    if bool(a.start) != os.path.exists(path):
        side.close()
        sys.exit("simrecord: %s" % ("%s is there already. Name a new folder, or go on with --from STEP." % path
                                    if not a.start else "there is no record in %s to go on with" % side.work))
    return record(a, side, path)


if __name__ == "__main__":
    sys.exit(main())
