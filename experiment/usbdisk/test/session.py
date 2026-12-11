#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""S05 host sessions: a computer copying, interrupting, repairing and
formatting the public volume through USB disk mode, against the badge's own
code on both sides of the cable.

  session.py --upy <unix port with _zeniba_disk> --src <boot modules>
             --fakes <fake rp2, _zeniba_flash> --voltest <S03 test dir>
             --host-disk <host_disk binary> --work <scratch dir>
             [--jobs N]

The badge side alternates two programs over one flash image:

  * fw_step.py on the pinned unix port: the image's _boot_fat.py, main.py,
    S03 modules and zeniba_disk, with the badge's zeniba_disk.c; normal
    boots, the launcher's request, the recovery menu, the disk-mode boot;
  * host_disk replay: the pinned TinyUSB MSC class driver, the image's
    msc_disk.c and zeniba_disk.c, the S02 flash service on the simulated
    RP2350, serving the SCSI commands the computer sends.

The computer side is the host's own FAT code: mtools (mmd, mcopy) for
copies, dosfstools (mkfs.fat, fsck.fat) for format and repair. It reads the
disk through READ10 ("dump"), edits that view with those tools, and writes
back every 4 KiB block they changed as WRITE10 commands of up to 32 blocks,
in ascending block order as a writeback queue sends them (or data first, for
the interruption sweep), then SYNCHRONIZE CACHE and the eject.

The sweep's cuts are independent: each starts from a copy of the same flash
image. --jobs runs that many at once, each in its own scratch directory, and
prints their checks in sweep order.
"""
import argparse
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor

BLOCK = 4096
PUBLIC_BYTES = 0xC00000
BLOCKS = PUBLIC_BYTES // BLOCK
MAX_RUN = 32

failures = []
checks = [0]
# Set in a sweep worker: what one cut prints and fails, for the main thread
# to report in order.
cut_report = threading.local()


def say(text):
    lines = getattr(cut_report, "lines", None)
    if lines is None:
        print(text, flush=True)
    else:
        lines.append(text)


def check(cond, msg):
    say(("ok   " if cond else "FAIL ") + msg)
    if getattr(cut_report, "lines", None) is not None:
        cut_report.checks.append((bool(cond), msg))
        return
    checks[0] += 1
    if not cond:
        failures.append(msg)


class Session:
    def __init__(self, a, work):
        self.a = a
        self.work = work
        os.makedirs(self.work, exist_ok=True)
        self.image = os.path.join(self.work, "flash.img")
        self.payload = os.path.join(self.work, "payload.bin")
        self.env = dict(os.environ, MTOOLS_SKIP_CHECK="1", MTOOLS_NO_VFAT="0")

    # ---- the badge ----

    def fw(self, step, *files):
        cmd = [self.a.upy, "-X", "heapsize=96M", os.path.join(os.path.dirname(__file__), "fw_step.py"),
               self.a.src, self.a.fakes, self.a.voltest, self.image, step] + list(files)
        p = subprocess.run(cmd, cwd=os.path.dirname(os.path.abspath(__file__)), capture_output=True, text=True,
                           timeout=600)
        for line in p.stdout.splitlines():
            if line.startswith("RESULT "):
                return json.loads(line[7:])
        say(p.stdout + p.stderr)
        raise RuntimeError("fw_step %s failed" % step)

    def device(self, lines):
        script = os.path.join(self.work, "script.txt")
        with open(script, "w") as f:
            f.write("\n".join(lines) + "\n")
        p = subprocess.run([self.a.host_disk, "replay", self.image, script], capture_output=True, text=True,
                           timeout=600)
        if p.returncode != 0:
            say(p.stdout + p.stderr)
            raise RuntimeError("host_disk replay failed")
        return p.stdout.splitlines()

    # ---- the computer ----

    def host_view(self, path):
        """Reads the whole disk over USB, as the host's block layer would."""
        if os.path.exists(path):
            os.remove(path)
        out = self.device(["boot disk", "export", "tur", "dump " + path])
        assert "export 0 ok" in out, out
        assert ("dump %d bytes" % PUBLIC_BYTES) in out, out
        return out

    def tool(self, *cmd):
        p = subprocess.run(list(cmd), capture_output=True, text=True, env=self.env)
        if p.returncode != 0 and cmd[0] != "fsck.fat":
            raise RuntimeError("%s: %s%s" % (" ".join(cmd), p.stdout, p.stderr))
        return p

    def runs(self, old_path, new_path, order="ascending"):
        """The WRITE10 commands that turn old into new: runs of changed
        blocks, at most MAX_RUN blocks each."""
        with open(old_path, "rb") as f:
            old = f.read()
        with open(new_path, "rb") as f:
            new = f.read()
        changed = [i for i in range(BLOCKS) if old[i * BLOCK:(i + 1) * BLOCK] != new[i * BLOCK:(i + 1) * BLOCK]]
        out = []
        for lba in changed:
            if out and out[-1][0] + out[-1][1] == lba and out[-1][1] < MAX_RUN:
                out[-1][1] += 1
            else:
                out.append([lba, 1])
        if order == "data-first":
            out.reverse()
        return [tuple(r) for r in out], new

    def send(self, runs, new, cut=None, torn=False, eject=True):
        """Writes the runs through the device in a fresh disk-mode boot. With
        cut=k, power is lost (or the cable pulled) after the device wrote k
        blocks: TinyUSB hands a WRITE10 to the callback 4 KiB at a time, so
        the command the cut lands in has written its first blocks and no
        status went out. With torn, the next block is left erased, as a
        power loss between zf_write's erase and program leaves it."""
        with open(self.payload, "wb") as f:
            f.write(new)
        lines = ["boot disk", "export", "tur"]
        sent, left, nxt = [], (1 << 30) if cut is None else cut, None
        for lba, n in runs:
            if left <= 0:
                nxt = lba if nxt is None else nxt
                break
            m = min(n, left)
            sent.append((lba, m))
            left -= m
            if m < n:
                nxt = lba + m
                break
        for lba, n in sent:
            lines.append("write %d %d %s %d" % (lba, n, self.payload, lba * BLOCK))
        if cut is not None and torn and nxt is not None:
            lines.append("torn %d" % nxt)
        if cut is None:
            lines.append("sync")
            if eject:
                lines.append("eject")
        lines.append("save")
        out = self.device(lines)
        writes = [l for l in out if l.startswith("csw write")]
        check(all(l.split()[2] == "0" for l in writes) and len(writes) == len(sent),
              "  %d WRITE10 commands passed" % len(sent)) if cut is None else None
        return out


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for k in ("upy", "src", "fakes", "voltest", "host_disk", "work"):
        ap.add_argument("--" + k.replace("_", "-"), dest=k, required=True)
    ap.add_argument("--sweep-step", type=int, default=1, help="test every n-th cut point")
    ap.add_argument("--jobs", type=int, default=1, help="cut points to test at once")
    a = ap.parse_args()
    for k in ("upy", "src", "fakes", "voltest", "host_disk", "work"):
        setattr(a, k, os.path.abspath(getattr(a, k)))
    s = Session(a, a.work)
    w = s.work
    rnd = random.Random(5005)

    # Files a wearer copies: an app and an asset.
    files = {
        "main.py": ("apps/clock/main.py", b"import time\n\ndef draw():\n    return time.localtime()\n" * 30),
        "clock.bin": ("assets/clock.bin", bytes(rnd.getrandbits(8) for _ in range(256 * 1024 + 123))),
    }
    files2 = {
        "main.py": ("apps/clock/main.py", b"# version 2\n" + files["main.py"][1] * 2),
        "clock.bin": ("assets/clock.bin", bytes(rnd.getrandbits(8) for _ in range(300 * 1024 + 7))),
        "ticker.py": ("apps/ticker/main.py", b"def tick():\n    pass\n" * 50),
    }
    for k, (dest, data) in files.items():
        with open(os.path.join(w, k), "wb") as f:
            f.write(data)
    for k, (dest, data) in files2.items():
        with open(os.path.join(w, "v2-" + k), "wb") as f:
            f.write(data)
    want1 = {dest: hashlib.sha256(data).hexdigest() for dest, data in files.values()}
    want2 = {dest: hashlib.sha256(data).hexdigest() for dest, data in files2.values()}
    names = sorted(set(want1) | set(want2))

    def copy(view, spec, prefix=""):
        """mtools on the host's view of the disk."""
        dirs = set()
        for _, (dest, _) in spec.items():
            parts = dest.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                dirs.add("/".join(parts[:i]))
        for d in sorted(dirs):
            # mmd fails when the folder exists, which is fine.
            subprocess.run(["mmd", "-i", view, "::/" + d], capture_output=True, text=True, env=s.env)
        for k, (dest, _) in spec.items():
            s.tool("mcopy", "-o", "-i", view, os.path.join(w, prefix + k), "::/" + dest)

    def boot_ok(label, want, sel=True, s=s):
        r = s.fw("normal", *names)
        check(r["public"] == "mounted" and not r["needs_recovery"],
              "%s: normal boot mounts the public volume (%s, %s)" % (label, r["public"], r["public_reason"]))
        ok = all(r["files"].get(k) == v for k, v in want.items())
        check(ok, "%s: every copied file reads back with its SHA-256 on the badge" % label)
        if not ok:
            say(json.dumps(r["files"], indent=1))
        check(r["private_sha256"] == private0, "%s: private partition byte-identical" % label)
        if sel:
            check(r["selection"] == ["clock", "ticker", "saved"], "%s: saved selection loads (%r)" % (label, r["selection"]))
        check(r["state"] == 0, "%s: firmware owns the partition again" % label)
        return r

    def disk_boot(label, via="request", s=s):
        r = s.fw(via)
        check(r["disk_requests"] == 1, "%s: %s asks for a disk-mode reset" % (label, via))
        r = s.fw("disk")
        check(r["state"] == 1 and r["usb_starts"] == 1 and r["public"] == "released",
              "%s: disk-mode boot exports the disk (state %d, %s)" % (label, r["state"], r["public"]))
        check(r["public_reads"] == 0 and r["writes"] == 0, "%s: the disk boot neither read nor wrote the public "
              "partition" % label)
        check(r["private_sha256"] == private0, "%s: private partition byte-identical" % label)

    def eject_ok(out, label):
        check("csw sync 0 00/00/00 0" in out, "%s: SYNCHRONIZE CACHE passed" % label)
        check("csw eject 0 00/00/00 0" in out, "%s: eject passed" % label)
        check("state 2 reboots 1 delay 250" in out, "%s: eject leaves the host's ownership and resets after 250 ms"
              % label)

    # ---- provision ----
    print("-- provision: a formatted public volume, private settings saved")
    r = s.fw("provision")
    check(r["public"] == "mounted" and r["layout_ok"], "provision: public formatted and mounted")
    private0 = r["private_sha256"]
    check(r["selection"] == ["clock", "ticker", "saved"], "provision: selection saved")

    # ---- copy and hash ----
    print("-- copy an app and an asset from the computer")
    disk_boot("copy")
    view, edit = os.path.join(w, "view.img"), os.path.join(w, "edit.img")
    s.host_view(view)
    shutil.copy(view, edit)
    copy(edit, files)
    runs, new = s.runs(view, edit)
    print("   %d WRITE10 commands, %d blocks" % (len(runs), sum(n for _, n in runs)))
    out = s.send(runs, new)
    eject_ok(out, "copy")
    boot_ok("copy", want1)
    # The computer reads the files back over USB too.
    disk_boot("read back")
    s.host_view(view)
    for dest, digest in want1.items():
        outp = os.path.join(w, "back-" + dest.replace("/", "_"))
        s.tool("mcopy", "-o", "-i", view, "::/" + dest, outp)
        check(sha(outp) == digest, "read back over USB: %s matches its SHA-256" % dest)
    out = s.device(["boot disk", "export", "sync", "eject", "save"])
    eject_ok(out, "read back")
    boot_ok("read back", want1)
    base = os.path.join(w, "base.img")
    shutil.copy(s.image, base)

    # ---- interrupted copy, then repair ----
    print("-- an interrupted copy, repaired from the computer")
    disk_boot("sweep setup")
    shutil.copy(s.image, base)
    view0 = os.path.join(w, "view0.img")
    s.host_view(view0)
    shutil.copy(view0, edit)
    copy(edit, files2, prefix="v2-")

    def cut_point(order, runs, new, k, torn):
        """One interrupted copy and its repair, on a session of its own.
        Returns the outcome."""
        label = "%s cut %d%s" % (order, k, "h" if torn else "")
        with tempfile.TemporaryDirectory(prefix="cut-", dir=w) as work:
            c = Session(a, work)
            shutil.copy(base, c.image)
            c.send(runs, new, cut=k, torn=torn)
            r = c.fw("normal", *names)
            check(r["private_sha256"] == private0, "%s: private partition byte-identical" % label)
            check(r["selection"] == ["clock", "ticker", "saved"], "%s: saved selection loads" % label)
            if r["needs_recovery"]:
                kind = r["public"]
            else:
                states = []
                for dest in want2:
                    got = r["files"].get(dest)
                    states.append("new" if got == want2[dest] else "old" if got == want1.get(dest)
                                  else "missing" if got == "errno 2" else "bad")
                kind = "mounted:" + "".join(x[0] for x in states)
            # Repair: back to disk mode (recovery's d when the volume is
            # unusable, the launcher's request otherwise), then the host
            # checks the volume, or formats it if it does not mount, and
            # copies the files again.
            disk_boot(label, via="recover" if r["needs_recovery"] else "request", s=c)
            cview, fixed = os.path.join(work, "view.img"), os.path.join(work, "fixed.img")
            c.host_view(cview)
            shutil.copy(cview, fixed)
            fsck = c.tool("fsck.fat", "-a", "-w", fixed)
            if r["needs_recovery"] or fsck.returncode not in (0, 1):
                c.tool("mkfs.fat", "-S", "4096", "-n", "ZENIBA", fixed)
                copy(fixed, files2, prefix="v2-")
            else:
                copy(fixed, files2, prefix="v2-")
            fruns, fnew = c.runs(cview, fixed)
            eject_ok(c.send(fruns, fnew), label + " repair")
            boot_ok(label + " repaired", want2, s=c)
        return "%d%s:%s" % (k, "h" if torn else "", kind)

    def reported(*args):
        """cut_point() in a worker: its outcome, or the exception that ended
        it, with what it printed and checked."""
        cut_report.lines, cut_report.checks = [], []
        try:
            return cut_point(*args), None, cut_report.lines, cut_report.checks
        except Exception as e:  # noqa: BLE001 - raised again in sweep order
            return None, e, cut_report.lines, cut_report.checks

    outcomes = {}
    with ThreadPoolExecutor(max(1, a.jobs)) as pool:
        for order in ("ascending", "data-first"):
            runs, new = s.runs(view0, edit, order)
            total = sum(n for _, n in runs)
            print("   %s: %d WRITE10 commands, %d blocks" % (order, len(runs), total))
            for outcome, error, lines, made in pool.map(
                    lambda cut: reported(order, runs, new, *cut),
                    [(k, torn) for k in range(0, total, a.sweep_step) for torn in (False, True)]):
                print("\n".join(lines), flush=True)
                checks[0] += len(made)
                failures.extend(msg for good, msg in made if not good)
                if error is not None:
                    raise error
                outcomes.setdefault(order, []).append(outcome)
    for order, items in outcomes.items():
        print("   %s outcomes (k: blocks written before the cut, h: next block left erased;"
              " mounted:<per file o/n/m/b> = old, new, missing or bad content):" % order)
        print("     " + " ".join(items))

    # ---- host format ----
    print("-- the computer formats the public volume")
    disk_boot("format")
    s.host_view(view)
    shutil.copy(view, edit)
    s.tool("mkfs.fat", "-S", "4096", "-n", "ZENIBA", edit)
    runs, new = s.runs(view, edit)
    print("   mkfs.fat: %d WRITE10 commands, %d blocks" % (len(runs), sum(n for _, n in runs)))
    eject_ok(s.send(runs, new), "format")
    r = s.fw("normal")
    check(r["public"] == "mounted" and r["layout_ok"], "format: the host-formatted volume mounts with apps/ and "
          "assets/ created (%s)" % r["public_reason"])
    check(r["private_sha256"] == private0, "format: private partition byte-identical")
    check(r["selection"] == ["clock", "ticker", "saved"], "format: saved selection loads")
    disk_boot("format and copy")
    s.host_view(view)
    shutil.copy(view, edit)
    copy(edit, files)
    runs, new = s.runs(view, edit)
    eject_ok(s.send(runs, new), "format and copy")
    boot_ok("format and copy", want1)

    # A host format cut while writing its boot sector leaves a volume the
    # badge cannot mount: recovery, its "d", and a repair from the computer.
    print("-- a host format interrupted at the boot sector")
    disk_boot("interrupted format")
    shutil.copy(s.image, base)
    s.host_view(view)
    shutil.copy(view, edit)
    s.tool("mkfs.fat", "-S", "4096", "-n", "OTHER", "-i", "12345678", edit)
    runs, new = s.runs(view, edit)
    check(runs and runs[0][0] == 0, "interrupted format: mkfs.fat rewrites block 0 first")
    s.send(runs, new, cut=0, torn=True)
    r = s.fw("normal")
    check(r["needs_recovery"] and r["public"] == "corrupt" and r["writes"] == 0,
          "interrupted format: the badge reports a corrupt volume and writes nothing (%s)" % r["public_reason"])
    check(r["private_sha256"] == private0, "interrupted format: private partition byte-identical")
    disk_boot("interrupted format", via="recover")
    s.host_view(view)
    shutil.copy(view, edit)
    s.tool("mkfs.fat", "-S", "4096", "-n", "ZENIBA", edit)
    copy(edit, files)
    runs, new = s.runs(view, edit)
    eject_ok(s.send(runs, new), "interrupted format repair")
    boot_ok("interrupted format repaired", want1)

    if failures:
        print("%d of %d checks failed" % (len(failures), checks[0]))
        sys.exit(1)
    print("%d checks" % checks[0])
    print("session: ok")


main()
