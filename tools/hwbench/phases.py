# SPDX-License-Identifier: Apache-2.0
"""The steps of docs/v1-hardware-validation.md.

A step is auto (the host does it), manual (the operator does it and reports
what the screen showed) or measure (a number with its instrument). Each has
console checks: regular expressions that must match lines the badge printed
after the step began. An auto step's action may raise NeedOperator when it
needs a person, for example to hold HOME and press RESET; the runner then
prompts and runs the action again once the operator is done.

Every action takes the runner's Ctx (hwbench.py) and returns a dict of data
to record, or None.
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import time
from pathlib import Path

import badgecode
import cutloop
import logparse
import scanbench

# USB names of the images the bench runs: stock MicroPython and the ZenibaOS
# images enumerate as Pimoroni, the board test as a Raspberry Pi Pico.
BADGE_PORT_NAMES = ("usb-Pimoroni_", "usb-Raspberry_Pi_")

FIXTURE_HOST = "zeniba-fixture.test"
FIXTURE_PORT = 8443
HOTSPOT_CON = "zeniba-bench"
HOTSPOT_ADDR = "10.42.0.1"
MANIFEST_SHA256 = "ac209b592a5202a8b8c5127367ac3d97113ffea1ec9b60202f27d51e5038862f"
CA_MAX = 4096
# The webcam pointed at the badge and the power meter.
CAMERA = os.environ.get("HWBENCH_CAMERA", "/dev/video4")

# Package, file in the build output, expected sha256 (docs/v1-hardware-validation.md).
IMAGES = {
    "candidate": ("tufty2350-v1-candidate", "zenibaos-v1-candidate.uf2",
                  "26ea7b5e77d4c20dcb8dffdab852c3295ed2c8f5e2f370c77fdfe04f9a7e041a"),
    "p08": ("tufty2350-p08-lifecycle", "zenibaos-p08-lifecycle.uf2",
            "783b05ba89e52ac522cd64e57f051bdb85dcbca99eeaada7dcfb5d322ffecfb4"),
    "boardtest": ("tufty2350-boardtest", "zenibaos-boardtest.uf2",
                  "caf8a363af134cf0b43e30bf13d8e27f918b111bf93aa0705562adc57fde864f"),
    "stock": ("tufty2350-reference", "tufty2350-reference.uf2",
              "f122e00d79a3d070e8f0579f63c79684aa02bcd6a87b77583e92bba6af99e6bc"),
    "stock-fs": ("tufty2350-reference", "tufty2350-reference-with-filesystem.uf2",
                 "b98137f12e3bbcfb80b8aac317179dd71f0e924088483d69b04f362bd796f18b"),
}

AUDITS = {
    "candidate": ("tufty2350-v1-candidate", ("memory.txt", "apps.txt")),
    "p08": ("tufty2350-p08-lifecycle", ("uf2-layout.txt", "memory.txt")),
    "boardtest": ("tufty2350-boardtest", ("uf2-layout.txt",)),
}

HOST_CHECKS = ("candidate-host-tests", "lifecycle-tests", "paced-fixture", "hwbench")


class StepError(Exception):
    """The step failed; the message says why. `data` is recorded with the
    failure, so the figures that failed stay in the report."""

    def __init__(self, message, data=None):
        super().__init__(message)
        self.data = data or {}


class NeedOperator(Exception):
    """An auto step needs a person before its action can run again."""

    def __init__(self, instruction, screen=""):
        super().__init__(instruction)
        self.instruction = instruction
        self.screen = screen


class Step:
    def __init__(self, id, title, kind="auto", *, action=None, after=None, instruction="", screen="",
                 expect=(), timeout=10.0, gates=(), asks=(), photo=False, fail_on=(), settle=0.0, in_order=False):
        self.id = id
        self.phase = id.split(".")[0]
        self.title = title
        self.kind = kind
        self.action = action
        self.after = after
        self.instruction = instruction
        self.screen = screen
        self.expect = tuple(expect)
        self.timeout = timeout
        self.gates = tuple(gates)
        self.asks = tuple(asks)
        self.photo = photo
        # Console lines that end the wait for `expect` at once, as a failure.
        self.fail_on = tuple(fail_on)
        # Seconds to keep watching for `fail_on` after `expect` has matched.
        self.settle = settle
        # The `expect` lines must also appear in the order given.
        self.in_order = in_order

    @property
    def needs_operator(self):
        """A manual step, or a measurement the host does not take itself."""
        return self.kind == "manual" or (self.kind == "measure" and self.action is None)


# Host helpers -----------------------------------------------------------


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 16), b""):
            h.update(block)
    return h.hexdigest()


def nix_out(ctx, attr):
    out = ctx.run(["nix", "build", ".#" + attr, "--no-link", "--print-out-paths"], timeout=7200)
    return Path(out.strip().splitlines()[-1])


def image_path(ctx, name):
    images = ctx.session.info.get("images", {})
    if name not in images:
        raise StepError("image %s not built in this session; run H0.01" % name)
    p = Path(images[name]["path"])
    if sha256_file(p) != IMAGES[name][2]:
        raise StepError("image %s changed since H0.01" % name)
    return p


def fixture(ctx, *args, check=True, timeout=120):
    return ctx.run(["python3", "tools/paced-fixture/fixture.py", *args], check=check, timeout=timeout)


def fixture_state():
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(Path.home(), ".local", "state")
    return Path(base) / "zenibaos" / "paced-fixture"


def dns_query(server, name, timeout=3.0):
    """A minimal A-record lookup against one server. Returns the IPv4
    addresses in the answer."""
    qid = secrets.randbits(16)
    q = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    for part in name.rstrip(".").split("."):
        q += bytes([len(part)]) + part.encode()
    q += b"\x00" + struct.pack(">HH", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.sendto(q, (server, 53))
        r, _ = s.recvfrom(2048)
    rid, flags, qd, an, _, _ = struct.unpack(">HHHHHH", r[:12])
    if rid != qid or flags & 0x000F:
        return []
    i = 12
    for _ in range(qd):
        while r[i]:
            i += r[i] + 1
        i += 5
    out = []
    for _ in range(an):
        if r[i] & 0xC0 == 0xC0:
            i += 2
        else:
            while r[i]:
                i += r[i] + 1
            i += 1
        rtype, _, _, rdlen = struct.unpack(">HHIH", r[i:i + 10])
        i += 10
        if rtype == 1 and rdlen == 4:
            out.append(socket.inet_ntoa(r[i:i + 4]))
        i += rdlen
    return out


def bench_file(ctx, name, mode=0o600):
    p = ctx.need_bench() / name
    if p.exists() and p.stat().st_mode & 0o077:
        raise StepError("%s must not be readable by others" % p)
    return p


def write_private(path, data, mode=0o600):
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())


def hotspot_env(ctx):
    """The hotspot's SSID and passphrase, generated once and kept in BENCH.
    Registers both as secrets of the session before anyone uses them."""
    p = bench_file(ctx, "hotspot.json")
    redact = bench_file(ctx, "redact.txt")
    if not p.exists():
        cfg = {"ssid": "zeniba-bench-" + secrets.token_hex(2), "key": secrets.token_urlsafe(18)}
        write_private(p, json.dumps(cfg))
    cfg = json.loads(p.read_text())
    known = redact.read_text().splitlines() if redact.exists() else []
    if cfg["ssid"] not in known or cfg["key"] not in known:
        write_private(redact, "\n".join([cfg["ssid"], cfg["key"]] + known) + "\n")
    ctx.session.add_redactions([cfg["ssid"], cfg["key"]])
    return cfg


def snapshot(ctx, name):
    """One webcam frame of the badge and the meter, attached to the session.
    Returns the attachment record, or None without a camera."""
    if not os.path.exists(CAMERA) or shutil.which("ffmpeg") is None:
        return None
    tmp = ctx.path / ("%s.jpg" % name)
    # The C920 resets its lens when streaming starts. Apply the bench
    # settings during warmup, after opening the stream and before capture.
    profile = (Path("/sys/class/video4linux") / Path(CAMERA).resolve().name / "name")
    tune = (profile.is_file() and profile.read_text().strip() == "HD Pro Webcam C920"
            and shutil.which("v4l2-ctl") and os.environ.get("HWBENCH_TUNE", "1") != "0")
    frame = 40 if tune else 20
    cmd = ["ffmpeg", "-loglevel", "error", "-f", "v4l2", "-input_format", "mjpeg",
           "-video_size", "1920x1080", "-i", CAMERA, "-vf", "select=gte(n\\,%d)" % frame,
           "-frames:v", "1", "-q:v", "2", "-y", str(tmp)]
    with subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as p:
        try:
            if tune:
                time.sleep(0.6)
                if p.poll() is None:
                    for controls in ("focus_automatic_continuous=0,auto_exposure=1,white_balance_automatic=0",
                                     "focus_absolute=100,exposure_time_absolute=156,gain=48,white_balance_temperature=5600"):
                        subprocess.run(["v4l2-ctl", "-d", CAMERA, "-c", controls], timeout=3, check=True)
            p.communicate(timeout=30)
        finally:
            if p.poll() is None:
                p.kill()
    if p.returncode != 0 or not tmp.exists():
        return None
    a = ctx.session.attach(str(tmp), tmp.name)
    tmp.unlink()
    return a


# Badge helpers ----------------------------------------------------------


def devices():
    import devices as d

    return d


def only_serial_port():
    """A glob for the one badge on this host, whatever image it runs.
    Stops when there is none or more than one."""
    d = devices()
    ports = [p for p in d.find_serial_ports() if os.path.basename(p).startswith(BADGE_PORT_NAMES)]
    serials = sorted(set(d.usb_serial(p) for p in ports if d.usb_serial(p)))
    if len(serials) != 1:
        raise SystemExit("cannot tell which serial port is the badge (%d found); give --device, or the badge's "
                         "serial number with init --serial" % len(serials))
    return d.serial_glob(serials[0])


def badge_ready(ctx, timeout=20.0):
    """Waits for the serial port and a REPL prompt. Returns the badge client."""
    if not ctx.mux_running():
        raise StepError("the serial mux is not running: hwbench.py mux start")
    b = ctx.badge()
    if not b.wait_connected(timeout):
        raise NeedOperator("Connect the badge with the USB data cable and make sure it is powered on.",
                           "Any screen; the host must see its serial port")
    if not b.interrupt(timeout=5.0):
        raise StepError("no REPL prompt after Ctrl-C")
    return b


def badge_info(b):
    out = b.run("import os, gc, sys\nprint(repr((tuple(os.uname()), gc.mem_free(), sys.implementation._machine)))")
    import ast

    uname, free, machine = ast.literal_eval(out.strip().splitlines()[-1])
    return {"uname": list(uname), "gc_free": free, "machine": machine}


def badge_sha256(b, path):
    code = (
        "import hashlib, binascii\n"
        "h = hashlib.sha256()\n"
        "with open(%r, 'rb') as f:\n"
        "    while True:\n"
        "        d = f.read(4096)\n"
        "        if not d:\n"
        "            break\n"
        "        h.update(d)\n"
        "print(binascii.hexlify(h.digest()).decode())\n" % path
    )
    return b.run(code, timeout=60).strip().splitlines()[-1]


def wait_boot_drive(timeout):
    d = devices()
    return d.wait_for(lambda: d.find_boot_drive(d.lsblk()), timeout)


def flash(ctx, name):
    """Copies an image to the RP2350 boot drive. Enters the boot ROM through
    machine.bootloader() when a REPL answers, else asks for HOME + RESET."""
    d = devices()
    uf2 = image_path(ctx, name)
    if not ctx.mux_running():
        raise StepError("the serial mux is not running, so nothing tells the badge from another RP2350 board: "
                        "hwbench.py mux start")
    serial = (ctx.session.info.get("board", {}).get("usb_serial") or "").lower()
    if not serial:
        # Before the badge is sent to its boot ROM, so it keeps running.
        raise StepError("the session names no badge; create it with `init --serial`, so that no other RP2350 is flashed")
    drive = d.find_boot_drive(d.lsblk())
    how = "already in the boot ROM"
    if drive is not None and ctx.badge().connected():
        raise StepError("%s is an RP2350 boot drive, but the badge is still running: it belongs to another board"
                        % drive.get("path"))
    if drive is None and ctx.badge().connected():
        b = ctx.badge()
        if b.interrupt(timeout=3.0):
            b.bootloader()
            how = "machine.bootloader()"
            drive = wait_boot_drive(15.0)
    if drive is None:
        raise NeedOperator("Hold HOME (BOOT), press and release RESET, then release HOME.",
                           "The screen goes dark; the host sees an RP2350 drive")
    found = ((drive.get("parent") or drive).get("serial") or "").lower()
    if found != serial:
        # The boot ROM reports the same serial number as the images.
        raise StepError("the RP2350 boot drive %s has serial %s, not the badge's %s" % (drive["path"], found, serial))
    mnt = d.mount(drive["path"])
    t0 = time.monotonic()
    digest = d.copy_file(str(uf2), os.path.join(mnt, uf2.name))
    gone = d.wait_for(lambda: d.find_boot_drive(d.lsblk()) is None or None, 30.0)
    if not gone:
        raise StepError("the RP2350 drive did not go away after the copy")
    return {"image": name, "uf2": uf2.name, "sha256": digest, "entered_boot_rom": how,
            "flash_s": round(time.monotonic() - t0, 1)}


def public_volume(ctx, timeout=30.0):
    d = devices()
    serial = ctx.session.info.get("board", {}).get("usb_serial")
    if not serial:
        raise StepError("the badge's USB serial number is not known, so any USB drive could match: "
                        "run H1.02 or start the session with init --serial")
    vol = d.wait_for(lambda: d.find_volume(d.lsblk(), serial=serial), timeout)
    if vol is None:
        raise StepError("the public volume did not appear over USB")
    return vol


def enter_disk_mode(ctx):
    """Candidate only: zeniba_disk.request() from the REPL, then mount."""
    b = badge_ready(ctx)
    b.exec_nowait("import zeniba_disk\nzeniba_disk.request()")
    vol = public_volume(ctx)
    return vol, devices().mount(vol["path"])


def eject(ctx, vol):
    """Ejects the candidate's public volume and waits for the normal boot
    after it. In disk mode the badge keeps its serial port beside the
    drive, so the reset the eject triggers (250 ms later) shows as the port
    closing and opening again, then the shell's boot lines."""
    d = devices()
    b = ctx.badge()
    off = b.mark("eject")
    d.unmount(vol["path"])
    how = d.eject(vol["path"])
    if not b.wait_disconnected(15.0):
        raise StepError("the badge did not reset after the eject (%s)" % how)
    if not b.wait_connected(30.0):
        raise StepError("the badge did not come back on serial after the eject")
    try:
        b.expect(_ZEN + r"launcher: \d+ packages|foreground \S+ launched|recovery|Recovery", 40.0, since=off)
    except Exception:
        raise StepError("no shell boot line after the eject")
    return how


def copy_into(ctx, mnt, rel_src, rel_dst):
    """Copies a repository file or folder onto the mounted volume. Returns
    {destination: sha256}."""
    d = devices()
    src = ctx.repo / rel_src
    dst = Path(mnt) / rel_dst
    if src.is_dir():
        return {rel_dst + "/" + k: v for k, v in d.copy_tree(str(src), str(dst)).items()}
    dst.parent.mkdir(parents=True, exist_ok=True)
    return {rel_dst: d.copy_file(str(src), str(dst))}


def script_start(ctx, code):
    """Starts bench code in the raw REPL of a fresh interpreter, where the
    frozen main.py has not run. Returns the log offset of its output."""
    b = badge_ready(ctx, timeout=30.0)
    if not b.raw_soft_reset():
        raise StepError("no raw prompt after the soft reset")
    off = b.mark("script")
    b.exec_nowait(code)
    return off


def script_wait(ctx, since, done, timeout):
    """The script's output lines once one matches `done`. A traceback or
    the timeout fails the step."""
    b = ctx.badge()
    deadline = time.monotonic() + timeout
    while True:
        lines = [ln.text for ln in b.lines_since(since)]
        if any(re.search(done, x) for x in lines):
            return lines
        if any(x.startswith("Traceback (most recent call last)") or "\x04Traceback" in x for x in lines):
            time.sleep(0.5)  # the rest of the traceback
            lines = [ln.text for ln in b.lines_since(since)]
            raise StepError("the script raised:\n" + "\n".join(lines[-8:]))
        if time.monotonic() >= deadline:
            raise StepError("no line matching %r in %d s; last lines:\n%s" % (done, timeout, "\n".join(lines[-5:])))
        time.sleep(0.5)


def script_offset(ctx):
    """Where the pending step's script began printing."""
    return ctx.session.get_state()["pending"]["data"]["script_offset"]


def parsed(fn, *args):
    """A parser's result; its ValueError is a failed step."""
    try:
        return fn(*args)
    except ValueError as e:
        raise StepError(str(e))


def keep_lines(ctx, name, lines):
    """Attaches a script's output to the session. Returns the name."""
    p = ctx.path / name
    p.write_text("\n".join(lines) + "\n")
    a = ctx.session.attach(str(p))
    p.unlink()
    return a["name"]


def reset_via_repl(ctx):
    """Hard reset. The step's console checks then read only this boot, not
    an earlier one of the same step."""
    b = badge_ready(ctx)
    ctx.check_from = b.mark("reset")
    b.reset()
    if not b.wait_disconnected(10.0):
        raise StepError("the badge did not reset")
    if not b.wait_connected(30.0):
        raise StepError("the badge did not come back after the reset")


# H0 · Host preflight ----------------------------------------------------


def h0_images(ctx):
    images = {}
    for name, (attr, fname, want) in IMAGES.items():
        out = nix_out(ctx, attr)
        p = out / fname
        got = sha256_file(p)
        if got != want:
            raise StepError("%s: sha256 %s, expected %s" % (fname, got, want))
        images[name] = {"package": attr, "path": str(p), "sha256": got, "bytes": p.stat().st_size}
    ctx.session.update_info(images=images)
    return {"images": {k: v["sha256"] for k, v in images.items()}}


def h0_audits(ctx):
    got = {}
    for name, (attr, files) in AUDITS.items():
        out = nix_out(ctx, "checks.x86_64-linux." + attr)
        for f in files:
            a = ctx.session.attach(str(out / f), "audit-%s-%s" % (name, f))
            got["%s/%s" % (name, f)] = a["sha256"]
    return {"audits": got}


def h0_host_tests(ctx):
    for c in HOST_CHECKS:
        nix_out(ctx, "checks.x86_64-linux." + c)
    return {"host_checks": list(HOST_CHECKS)}


def h0_fixture_certs(ctx):
    state = fixture_state()
    if not (state / "certs.json").exists():
        fixture(ctx, "certs", "--hostname", FIXTURE_HOST)
    certs = json.loads((state / "certs.json").read_text())
    ca = state / "ca.der"
    if sha256_file(ca) != certs.get("ca_sha256"):
        raise StepError("ca.der does not match ca_sha256 in certs.json")
    write_private(bench_file(ctx, "zeniba-ca.der"), ca.read_bytes())
    out = fixture(ctx, "manifest", "--size", "65536")
    if MANIFEST_SHA256 not in out:
        raise StepError("fixture manifest digest is not %s" % MANIFEST_SHA256)
    return {"fixture_ca_sha256": certs["ca_sha256"], "manifest_sha256": MANIFEST_SHA256}


def h0_example_root(ctx):
    """The root that validates https://example.com/, which the minutely
    worker fetches. Saved as BENCH/ca.der for /system/ca.der."""
    cx = ssl.create_default_context()
    with socket.create_connection(("example.com", 443), timeout=15) as s:
        with cx.wrap_socket(s, server_hostname="example.com") as t:
            chain = t.get_verified_chain()
    root = chain[-1]
    der = root if isinstance(root, bytes) else root.public_bytes(ssl._ssl.ENCODING_DER)
    if len(der) > CA_MAX:
        raise StepError("example.com root is %d bytes, over the badge's %d" % (len(der), CA_MAX))
    p = bench_file(ctx, "ca.der")
    write_private(p, der)
    subject = ctx.run(["openssl", "x509", "-inform", "DER", "-in", str(p), "-noout", "-subject", "-enddate"])
    return {"example_root_sha256": hashlib.sha256(der).hexdigest(), "example_root_bytes": len(der),
            "example_root": " ".join(subject.split())}


def h0_provisioning(ctx):
    hs = hotspot_env(ctx)
    wifi = {"v": 1, "selected": hs["ssid"], "networks": [{"ssid": hs["ssid"], "key": hs["key"]}]}
    write_private(bench_file(ctx, "wifi.json"), json.dumps(wifi))
    net = {"ssid": hs["ssid"], "key": hs["key"], "host": FIXTURE_HOST,
           "ports": {"good": FIXTURE_PORT, "wrong-host": 8444, "untrusted": 8445}, "ca": "/zeniba-ca.der"}
    write_private(bench_file(ctx, "zeniba-net.json"), json.dumps(net))
    return {"wifi_json_bytes": len(json.dumps(wifi)), "provisioning": "wifi.json, zeniba-net.json in BENCH"}


def h0_hotspot(ctx):
    hs = hotspot_env(ctx)
    conf = Path("/etc/NetworkManager/dnsmasq-shared.d/zeniba-bench.conf")
    if not conf.exists():
        raise NeedOperator(
            "Create %s as root with these two lines, then answer done:\n"
            "    address=/%s/%s\n    log-queries\n" % (conf, FIXTURE_HOST, HOTSPOT_ADDR),
            "Nothing on the badge")
    ctx.run(["nmcli", "radio", "wifi", "on"])
    cons = ctx.run(["nmcli", "-t", "-f", "NAME", "connection", "show"]).split()
    if HOTSPOT_CON not in cons:
        ifname = ctx.run(["nmcli", "-t", "-f", "DEVICE,TYPE", "device"]).split()
        wifi = [line.split(":")[0] for line in ifname if line.endswith(":wifi")]
        if not wifi:
            raise StepError("no Wi-Fi device for the hotspot")
        ctx.run(["nmcli", "connection", "add", "type", "wifi", "ifname", wifi[0], "con-name", HOTSPOT_CON,
                 "autoconnect", "no", "ssid", hs["ssid"], "802-11-wireless.mode", "ap",
                 "802-11-wireless.band", "bg", "ipv4.method", "shared", "ipv4.addresses", HOTSPOT_ADDR + "/24",
                 "ipv6.method", "disabled", "wifi-sec.key-mgmt", "wpa-psk"])
    # Every time, so that a connection left half made gets its key. It goes
    # in on stdin: arguments show in the process list.
    ctx.run(["nmcli", "connection", "edit", HOTSPOT_CON],
            input="set 802-11-wireless.ssid %s\nset wifi-sec.psk %s\nsave persistent\nquit\n"
                  % (hs["ssid"], hs["key"]))
    ctx.run(["nmcli", "connection", "up", HOTSPOT_CON], timeout=60)
    addrs = dns_query(HOTSPOT_ADDR, FIXTURE_HOST)
    if HOTSPOT_ADDR not in addrs:
        raise StepError("the hotspot's DNS answers %r for %s" % (addrs, FIXTURE_HOST))
    ex = dns_query(HOTSPOT_ADDR, "example.com")
    if not ex:
        raise StepError("the hotspot's DNS does not resolve example.com")
    return {"hotspot": HOTSPOT_CON, "addr": HOTSPOT_ADDR, "fixture_dns": addrs, "example_dns": ex}


def fixture_pid(ctx):
    """(pid, name) of the running fixture, or (None, None)."""
    try:
        pid, name = (ctx.path / "fixture.pid").read_text().split()
        pid = int(pid)
        try:
            # A fixture this process started stays a zombie until it is
            # collected, and a zombie still takes signals.
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            pass
        os.kill(pid, 0)
        # The file can outlive the fixture, and after a reboot its number may
        # belong to any process.
        if b"fixture.py" not in Path("/proc/%d/cmdline" % pid).read_bytes():
            return None, None
        return pid, name
    except (OSError, ValueError):
        return None, None


def fixture_stop(ctx):
    pid, _ = fixture_pid(ctx)
    if pid is not None:
        os.kill(pid, signal.SIGTERM)
        for _ in range(50):
            if fixture_pid(ctx)[0] is None:
                break
            time.sleep(0.1)
        else:
            raise StepError("the fixture (pid %d) did not stop" % pid)
    (ctx.path / "fixture.pid").unlink(missing_ok=True)


def fixture_start(ctx, log_chunks=False):
    """The good variant on the fixture port, logging to fixture-good.jsonl,
    or with every chunk logged to fixture-chunks.jsonl for the S02 bench."""
    name = "chunks" if log_chunks else "good"
    if fixture_pid(ctx)[1] == name:
        return
    fixture_stop(ctx)
    argv = ["python3", str(ctx.repo / "tools/paced-fixture/fixture.py"), "serve", "--variant", "good",
            "--port", str(FIXTURE_PORT), "--log", str(ctx.path / ("fixture-%s.jsonl" % name))]
    if log_chunks:
        argv.append("--log-chunks")
    with open(ctx.path / ("fixture-%s.out" % name), "ab") as out:
        p = subprocess.Popen(argv, cwd=str(ctx.repo), stdout=out, stderr=out, stdin=subprocess.DEVNULL,
                             start_new_session=True)
    (ctx.path / "fixture.pid").write_text("%d %s\n" % (p.pid, name))
    time.sleep(1.0)
    if p.poll() is not None:
        (ctx.path / "fixture.pid").unlink()
        raise StepError("the fixture exited with code %d; is port %d taken? See fixture-%s.out"
                        % (p.returncode, FIXTURE_PORT, name))


def h0_fixture_serving(ctx):
    fixture_start(ctx)
    out = fixture(ctx, "fetch", "--hostname", FIXTURE_HOST, "--connect", HOTSPOT_ADDR, "--size", "4096",
                  "--first-pause-ms", "0", "--interval-ms", "0", timeout=120)
    return {"host_fetch": out.strip().splitlines()[-1] if out.strip() else ""}


# H1 · Identify, back up, clocks -----------------------------------------


def h1_identify(ctx):
    b = badge_ready(ctx)
    info = badge_info(b)
    st = b.status()
    path = st.get("path", "")
    serial = devices().usb_serial(path) if path else None
    board = dict(ctx.session.info.get("board", {}))
    board.update({"usb_serial": serial, "serial_path": path, "stock_uname": info["uname"],
                  "stock_machine": info["machine"], "stock_gc_free": info["gc_free"]})
    ctx.session.update_info(board=board)
    return board


def h1_drive_backup(ctx):
    d = devices()
    vol = public_volume(ctx, timeout=5.0)
    mnt = d.mount(vol["path"])
    dst = bench_file(ctx, "tufty-drive")
    listing = bench_file(ctx, "tufty-drive.sha256")
    if listing.exists():
        # A backup from an earlier attempt: check it against the drive.
        digests = d.tree_digests(mnt)
        if listing.read_text() != "".join("%s  %s\n" % (v, k) for k, v in sorted(digests.items())):
            raise StepError("the drive differs from the backup in %s" % dst)
    else:
        if dst.exists():
            shutil.rmtree(dst)
        old = os.umask(0o077)
        try:
            digests = d.copy_tree(mnt, str(dst))
        finally:
            os.umask(old)
        if d.tree_digests(str(dst)) != digests:
            raise StepError("the backup copy does not read back")
        write_private(listing, "".join("%s  %s\n" % (v, k) for k, v in sorted(digests.items())))
    listing = "".join("%s  %s\n" % (v, k) for k, v in sorted(digests.items()))
    p = ctx.path / "tufty-drive-listing.txt"
    p.write_text(listing)
    a = ctx.session.attach(str(p), "h1-tufty-drive-listing.txt")
    d.unmount(vol["path"])
    d.eject(vol["path"])
    return {"files": len(digests), "listing": a["name"]}


def bench_sh(ctx, *args):
    """Runs experiment/lifecycle/bench.sh with the mux stopped, because
    mpremote needs the port to itself."""
    import hwbench

    was = ctx.mux_running()
    dev = None
    if was:
        if not ctx.badge().wait_connected(30.0):
            raise StepError("no serial port for bench.sh")
        dev = ctx.badge().status().get("path")
        if not dev:
            raise StepError("the mux reports no port path")
        hwbench.mux_stop(ctx.session)
        time.sleep(0.5)
    env = dict(os.environ, BENCH=str(ctx.need_bench()), DEV=dev or os.environ.get("DEV", ""))
    try:
        p = subprocess.run(["bash", str(ctx.repo / "experiment/lifecycle/bench.sh"), *args], cwd=str(ctx.repo),
                           env=env, capture_output=True, text=True, timeout=1800)
    finally:
        if was:
            hwbench.mux_start(ctx.session, ctx.session.info["mux_device"])
            ctx._badge = None
    out = (p.stdout + p.stderr).strip()
    if p.returncode != 0:
        raise StepError("bench.sh %s failed:\n%s" % (" ".join(args), "\n".join(out.splitlines()[-15:])))
    return out


def h1_record(ctx):
    out = bench_sh(ctx, "record")
    names = (ctx.need_bench() / "root-before.txt").read_text().split()
    return {"littlefs_root_entries": len(names), "bench": out.splitlines()[-1] if out else ""}


def h1_clocks(ctx):
    b = badge_ready(ctx)
    snippet = fixture(ctx, "rtc", "--lead", "3")
    out = b.run(snippet, timeout=30)
    if "RTC_OK" not in out:
        raise StepError("the RTC snippet did not print RTC_OK: %s" % out.strip()[-200:])
    check = b.run(fixture(ctx, "rtc", "--check"), timeout=30)
    line = [x for x in check.splitlines() if "RTC_STATE" in x]
    if not line:
        raise StepError("no RTC_STATE line")
    state = fixture(ctx, "rtc-state", line[-1], check=False)
    if '"trusted": true' not in state.replace("True", "true"):
        raise StepError("the clocks are not trusted: %s" % state.strip())
    return {"rtc_ok": out.strip().splitlines()[-1], "rtc_state": state.strip()}


def h1_stock_checks(ctx):
    b = badge_ready(ctx)
    hs = hotspot_env(ctx)
    code = (
        "import network, time\n"
        "w = network.WLAN(network.STA_IF)\n"
        "w.active(True)\n"
        "names = [s[0].decode('utf-8', 'replace') for s in w.scan()]\n"
        "print('SCAN', len(names), %r in names)\n"
        "w.connect(%r, %r)\n"
        "t = time.ticks_ms()\n"
        "while not w.isconnected() and time.ticks_diff(time.ticks_ms(), t) < 20000:\n"
        "    time.sleep_ms(100)\n"
        "print('JOIN', w.isconnected(), time.ticks_diff(time.ticks_ms(), t), w.ifconfig()[0] if w.isconnected() else '')\n"
        "w.disconnect()\n"
        "w.active(False)\n" % (hs["ssid"], hs["ssid"], hs["key"])
    )
    out = b.run(code, timeout=60, secret=True)
    scan = [x for x in out.splitlines() if x.startswith("SCAN")]
    join = [x for x in out.splitlines() if x.startswith("JOIN")]
    if not scan or not scan[-1].endswith("True"):
        raise StepError("the stock scan did not list the hotspot: %s" % (scan or out))
    if not join or " True " not in join[-1] + " ":
        raise StepError("the stock firmware did not join the hotspot: %s" % (join or out))
    parts = join[-1].split()
    return {"scan_networks": int(scan[-1].split()[1]), "join_ms": int(parts[2]), "badge_ip": parts[3]}


# H4 · Candidate bring-up ------------------------------------------------


def h4_flash_candidate(ctx):
    return flash(ctx, "candidate")


def h4_disk_check(ctx):
    """The drive in a double-tap disk boot holds the files backed up in H1."""
    d = devices()
    vol = public_volume(ctx, timeout=10.0)
    mnt = d.mount(vol["path"])
    want = listing(ctx, "tufty-drive.sha256")
    got = d.tree_digests(mnt)
    missing = sorted(set(want) - set(got))
    changed = sorted(k for k in set(want) & set(got) if want[k] != got[k])
    eject(ctx, vol)
    if missing or changed:
        raise StepError("drive differs from the H1 backup: missing %s, changed %s" % (missing[:5], changed[:5]))
    return {"files_checked": len(want), "size_bytes": vol.get("size")}


# H5 · Wearer workflow ---------------------------------------------------


def h5_install(ctx):
    if not bench_file(ctx, "tufty-drive.sha256").exists():
        raise StepError("no backup of the drive in BENCH (H1.04); this step replaces apps on it")
    vol, mnt = enter_disk_mode(ctx)
    replaced = []
    for name in ("clock", "minutely"):
        # A stock badge ships its own apps/clock (a Badgeware app). The
        # fixture installs onto a volume without one, so the bench removes
        # it first; it is in the H1 drive backup.
        old = Path(mnt) / "apps" / name
        if old.exists():
            replaced.append("%s (%d files)" % (name, sum(1 for p in old.rglob("*") if p.is_file())))
            shutil.rmtree(old)
    digests = {}
    digests.update(copy_into(ctx, mnt, "apps/clock", "apps/clock"))
    digests.update(copy_into(ctx, mnt, "apps/minutely", "apps/minutely"))
    d = devices()
    digests["wifi.json"] = d.copy_file(str(bench_file(ctx, "wifi.json")), os.path.join(mnt, "wifi.json"))
    digests["ca.der"] = d.copy_file(str(bench_file(ctx, "ca.der")), os.path.join(mnt, "ca.der"))
    eject(ctx, vol)
    b = badge_ready(ctx, timeout=30)
    bad = {}
    for rel, want in digests.items():
        if rel == "wifi.json":
            continue
        got = badge_sha256(b, "/system/" + rel)
        if got != want:
            bad[rel] = got
    if bad:
        raise StepError("files differ on the badge after the eject: %r" % bad)
    reset_via_repl(ctx)
    return {"copied": sorted(digests), "verified_on_badge": len(digests) - 1, "removed_stock": replaced}


def h5_reset(ctx):
    reset_via_repl(ctx)


def h5_truncate_clock(ctx):
    src = (ctx.repo / "apps/clock/main.py").read_bytes()
    half = src[: len(src) // 2]
    vol, mnt = enter_disk_mode(ctx)
    p = Path(mnt) / "apps/clock/main.py"
    with open(p, "wb") as f:
        f.write(half)
        f.flush()
        os.fsync(f.fileno())
    eject(ctx, vol)
    b = badge_ready(ctx, timeout=30)
    got = badge_sha256(b, "/system/apps/clock/main.py")
    if got != hashlib.sha256(half).hexdigest():
        raise StepError("the truncated clock on the badge has sha256 %s" % got)
    # The eject has already restarted the badge. Images before HF15 dropped what
    # it printed before the host opened the port, and the failure was among
    # that. A soft reset boots the shell again with the port open, so the step
    # sees the failure on every image.
    b.soft_reset()
    return {"truncated_bytes": len(half), "of": len(src)}


def h5_repair_clock(ctx):
    vol, mnt = enter_disk_mode(ctx)
    digests = copy_into(ctx, mnt, "apps/clock/main.py", "apps/clock/main.py")
    eject(ctx, vol)
    b = badge_ready(ctx, timeout=30)
    got = badge_sha256(b, "/system/apps/clock/main.py")
    want = digests["apps/clock/main.py"]
    if got != want:
        raise StepError("the repaired clock on the badge has sha256 %s, expected %s" % (got, want))
    reset_via_repl(ctx)
    return {"clock_sha256": got}


def h5_clock_set(ctx):
    """After Set clock (U03) both clocks hold the time the operator set.
    Then the host puts the right UTC time back through rtc_set()."""
    b = badge_ready(ctx)
    got = parsed(badgecode.parse_clocks, b.run(badgecode.CLOCKS).splitlines(), time.time())
    if got["status"] != 0 or abs(got["aon_minus_rtc_s"]) > 1:
        raise StepError("the clocks differ after Set clock: %r" % got)
    line = [x for x in (ln.text for ln in b.lines_since(ctx.session.get_state()["pending"]["offset"] or 0))
            if "clock set to " in x]
    if not line:
        raise StepError("the console did not print the time that was set")
    off = b.run("import _zeniba_board as bd\nprint(bd.rtc_set(%r))\n" % time.strftime(
        "%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 0.3))).strip()
    back = parsed(badgecode.parse_clocks, b.run(badgecode.CLOCKS).splitlines(), time.time())
    if off != "0" or abs(back["rtc_offset_s"]) > 2 or abs(back["aon_minus_rtc_s"]) > 1:
        raise StepError("the right time did not go back: rtc_set %s, %r" % (off, back))
    reset_via_repl(ctx)
    return {"set_by_wearer": line[-1].split("clock set to ", 1)[1], "after_set": got, "after_restore": back}


# H4 · The drive as it was in H1 -----------------------------------------


def h4_drive_contents(ctx):
    """Puts the H1 backup back on the public volume in USB disk mode and
    removes everything else, so that H4.04 compares against stock."""
    want = listing(ctx, "tufty-drive.sha256")
    src = bench_file(ctx, "tufty-drive")
    vol, mnt = enter_disk_mode(ctx)
    d = devices()
    have = d.tree_digests(mnt)
    extra = sorted(set(have) - set(want))
    for rel in extra:
        os.unlink(os.path.join(mnt, rel))
    for base, dirs, files in os.walk(mnt, topdown=False):
        if base != mnt and not dirs and not files and "System Volume Information" not in base:
            os.rmdir(base)
    t0 = time.monotonic()
    copied = 0
    todo = sorted(k for k in want if have.get(k) != want[k])
    for rel in todo:
        d.copy_file(str(src / rel), os.path.join(mnt, rel))
        copied += (src / rel).stat().st_size
    took = time.monotonic() - t0
    eject(ctx, vol)
    return {"removed": len(extra), "copied_files": len(todo), "copied_bytes": copied, "copy_s": round(took, 1)}


def listing(ctx, name):
    """{relative path: sha256} from a `sha256  path` file in BENCH."""
    want = {}
    for line in bench_file(ctx, name).read_text().splitlines():
        digest, _, rel = line.partition("  ")
        want[rel] = digest
    return want


# H6 · Benches from the candidate's REPL ---------------------------------


CANDIDATE_VERSION = "bw-1.29.0-gc-zenibaos-v1-candidate"
P08_CANDIDATE = ["p08-cand1", "p08-cand2", "p08-cand3", "p08-cand4"]


def h6_p08_start(ctx, fresh):
    """Starts the P08 gate from the candidate's REPL. `fresh` starts it on
    a new interpreter; otherwise it follows the recovery boot, as
    docs/v1-bench.md describes."""
    b = badge_ready(ctx, timeout=30.0)
    if fresh and not b.raw_soft_reset():
        raise StepError("no raw prompt after the soft reset")
    b.exec_nowait("print()\nimport zeniba_p08\nzeniba_p08.main()\n")
    return {"started": "on a fresh interpreter" if fresh else "after the recovery boot"}


def h6_s02(ctx):
    fixture_start(ctx, log_chunks=True)
    try:
        off = script_start(ctx, badgecode.s02_code())
        lines = script_wait(ctx, off, r"^S02 RESULT ", 600)
    finally:
        fixture_start(ctx)
    log = ctx.path / "s02-badge.log"
    log.write_text("\n".join(lines) + "\n")
    out = ctx.run(["python3", "experiment/storage/correlate_s02.py", str(log),
                   str(ctx.path / "fixture-chunks.jsonl")], check=False)
    (ctx.path / "s02-correlate.txt").write_text(out)
    for name in ("s02-badge.log", "s02-correlate.txt", "fixture-chunks.jsonl"):
        ctx.session.attach(str(ctx.path / name))
    data = {"result": [x for x in lines if x.startswith("S02 RESULT")][-1],
            "flash": [x for x in lines if x.startswith("S02 FLASH")][-1:],
            "load": [x for x in lines if x.startswith("S02 LOAD")][-1:],
            "correlate": out.strip().splitlines()[-1] if out.strip() else ""}
    reset_via_repl(ctx)
    if "RESULT INCONCLUSIVE" not in data["result"]:
        raise StepError("the badge's local checks did not pass: %s" % data["result"])
    if not re.search(r"\bPASS\b", out) or re.search(r"\b(FAIL|INCONCLUSIVE)\b", data["correlate"]):
        raise StepError("the correlator did not print PASS: %r" % data)
    return data


def select_defaults(ctx, foreground, worker):
    b = badge_ready(ctx, timeout=30.0)
    out = b.run("import zeniba_settings as zs\nprint('SELECTED', zs.save(%r, %r))\n" % (foreground, worker))
    if "'source': 'saved'" not in out:
        raise StepError("the selection was not saved: %s" % out.strip())


def h6_ipc_install(ctx):
    vol, mnt = enter_disk_mode(ctx)
    digests = {}
    for name in ("ipcsrv", "ipcfg"):
        digests.update(copy_into(ctx, mnt, "tools/hwbench/packages/" + name, "apps/" + name))
    eject(ctx, vol)
    select_defaults(ctx, "ipcfg", "ipcsrv")
    return {"copied": {k: v for k, v in digests.items() if "__pycache__" not in k}}


def h6_ipc_start(ctx):
    off = script_start(ctx, badgecode.IPCBENCH)
    script_wait(ctx, off, r"IPCBENCH press HOME", 90)
    return {"script_offset": off}


def h6_ipc_result(ctx):
    lines = script_wait(ctx, script_offset(ctx), r"IPCBENCH done", 90)
    name = keep_lines(ctx, "h6-ipc.txt", lines)
    got = parsed(badgecode.parse_ipcbench, lines)
    select_defaults(ctx, "clock", "minutely")
    reset_via_repl(ctx)
    bad = [k for k, ok in got["checks"].items() if not ok]
    if bad:
        raise StepError("IPC checks failed: %s; see %s" % ("; ".join(bad), name))
    return {"checks": sorted(got["checks"]), "ipc": got["stages"]["resumed"]["ipc"],
            "queued_while_held": got["stages"]["waited"]["queued"], "after_stop": got["after_stop"],
            "refused": got["refused"],
            "alloc": {k: v["alloc"] for k, v in got["stages"].items()}, "log": name}


def h6_scan(ctx):
    """Scan time and heap with 5, 30 and 64 packages, clock and minutely
    among them and running. The other packages move out of apps/ first, so
    the counts are exact, and come back at the end."""
    out = {}
    d = devices()
    vol, mnt = enter_disk_mode(ctx)
    apps, aside = Path(mnt) / "apps", Path(mnt) / "apps-aside"
    if aside.exists():
        raise StepError("apps-aside exists from an earlier attempt; put it back by hand")
    done = 2
    try:
        apps.rename(aside)
        for name in ("clock", "minutely"):
            copy_into(ctx, mnt, "apps/" + name, "apps/" + name)
        for count in (5, 30, 64):
            if vol is None:
                vol, mnt = enter_disk_mode(ctx)
                apps, aside = Path(mnt) / "apps", Path(mnt) / "apps-aside"
            scanbench.generate(str(apps), count - done, start=done - 2)
            done = count
            subprocess.run(["sync", "-f", str(mnt)], check=True)
            eject(ctx, vol)
            vol = None
            off = script_start(ctx, badgecode.SHELL + "run(5000)\n" + scanbench.scan_code()
                               + "print('SCANBENCH done worker=%d' % z.phase(1))\n")
            lines = script_wait(ctx, off, r"^SCANBENCH done worker=2", 180)
            got = parsed(scanbench.parse_scan, "\n".join(lines))
            if (got["packages"], got["ok"], got["state"]) != (count, count, "scanned"):
                raise StepError("%d packages scanned as %r" % (count, got))
            out[str(count)] = got
    finally:
        if vol is None:
            vol, mnt = enter_disk_mode(ctx)
            apps, aside = Path(mnt) / "apps", Path(mnt) / "apps-aside"
        if aside.exists():
            if apps.exists():
                shutil.rmtree(apps)
            aside.rename(apps)
        d.unmount(vol["path"])
        eject(ctx, vol)
    return {"scan": out}


# H7 · Measurements the badge takes itself -------------------------------


def h7_home_time(ctx):
    off = script_start(ctx, badgecode.hometime_code(10))
    lines = script_wait(ctx, off, r"HOMETIME done", 120)
    got = parsed(badgecode.parse_hometime, lines)
    reset_via_repl(ctx)
    return got


def h7_down_time(ctx):
    off = script_start(ctx, badgecode.downtime_code(200))
    lines = script_wait(ctx, off, r"DOWNTIME done", 180)
    name = keep_lines(ctx, "h7-down.txt", lines)
    got = parsed(badgecode.parse_downtime, lines)
    reset_via_repl(ctx)
    if not got["ok"]:
        raise StepError("DOWN presses were lost or counted twice: %r" % got)
    return dict(got, log=name)


def h7_held(ctx, minutes=10):
    off = script_start(ctx, badgecode.held_code(minutes))
    lines = script_wait(ctx, off, r"HELD done", minutes * 60 + 120)
    name = keep_lines(ctx, "h7-held.txt", lines)
    got = parsed(badgecode.parse_held, lines)
    reset_via_repl(ctx)
    if not got["resumed"]:
        raise StepError("the foreground did not resume: %r" % got, data=dict(got, log=name))
    if not got["bounded"]:
        raise StepError("the heap grew by %d bytes while the foreground was held (median of the first three "
                        "samples %d, of the last three %d; first sample %d, last %d); see %s"
                        % (got["alloc_growth"], got["alloc_first_median"], got["alloc_last_median"],
                           got["alloc_first"], got["alloc_last"], name), data=dict(got, log=name))
    return dict(got, log=name)


# H7.06: (name, seconds off, the hotspot already off at the soft reset).
# With a boot while off, the hotspot comes back 80 s after the shell started.
REJOIN_RUNS = (("a", 60, False), ("b", 180, False), ("c", 80, True))
# Before an outage the watch waits for the link and one good request.
REJOIN_READY_S = 150
# The badge's loop runs this much past the fetch deadline. Both nmcli calls
# (up to 60 s each) and the host's polling come out of it. Sub-runs last
# about 450 s, 570 s and 320 s: about 22 minutes, plus the resets.
REJOIN_SLACK_S = 90
# The watch's row once the link is up and the worker's last request was good.
REJOIN_READY_RE = r"^REJOIN ms=.* status=0 .*note='up'$"


def hotspot_switch(ctx):
    """Switches the bench hotspot on (True) or off (False)."""

    def switch(on):
        ctx.run(["nmcli", "connection", "up" if on else "down", HOTSPOT_CON], timeout=60)

    return switch


def _rejoin_run(ctx, switch, name, off_s, boot_off, sleep):
    """One sub-run of H7.06: the shell's link and the worker watched on the
    badge while the hotspot goes off and comes back. Returns the judge's
    values with the host times of both switches. Once the hotspot may have
    gone off, any error turns it back on before it propagates."""
    times = {}
    # off: a switch off was attempted; on: a switch on completed.
    state = {"off": False, "on": False}
    ready_s = 0 if boot_off else REJOIN_READY_S
    total_s = ready_s + off_s + badgecode.REJOIN_FETCH_S + REJOIN_SLACK_S

    def note(what, t):
        ctx.badge().mark("hotspot %s" % what)
        ctx.out("H7.06 %s: hotspot %s at %.3f" % (name, what, t))

    def flip(on):
        if not on:
            state["off"] = True
        switch(on)
        t = time.time()
        if on:
            state["on"] = True
        times["on" if on else "off"] = t
        note("up" if on else "down", t)

    try:
        if boot_off:
            flip(False)
        off = script_start(ctx, badgecode.rejoin_code(total_s))
        script_wait(ctx, off, r"^REJOIN start", 60)
        if boot_off:
            sleep(off_s)
        else:
            script_wait(ctx, off, REJOIN_READY_RE, ready_s)
            flip(False)
            sleep(off_s)
        flip(True)
        script_wait(ctx, off, r"^REJOIN done", total_s + 60)
    except BaseException:
        if state["off"] and not state["on"]:
            # Not flip(): its mark may be what failed. Nothing here may hide
            # the error that got us here.
            try:
                switch(True)
            except Exception as e:
                try:
                    ctx.out("H7.06 %s: could not turn the hotspot back on: %r" % (name, e))
                except Exception:
                    pass
            else:
                try:
                    note("up after an error", time.time())
                except Exception:
                    pass
        raise
    lines = ctx.badge().lines_since(off)
    log = keep_lines(ctx, "h7-rejoin-%s.txt" % name, ["%.3f %s" % (ln.t, ln.text) for ln in lines])
    got = parsed(badgecode.judge_rejoin, [(ln.t, ln.text) for ln in lines], times["off"], times["on"])
    return dict(got, hotspot_off_t=round(times["off"], 3), hotspot_on_t=round(times["on"], 3), log=log)


def h7_rejoin(ctx, switch=None, sleep=time.sleep):
    """U04 rejoin: three outages on the candidate, each judged by
    badgecode.judge_rejoin. The step passes when all three pass."""
    switch = switch or hotspot_switch(ctx)
    runs = {}
    for name, off_s, boot_off in REJOIN_RUNS:
        try:
            runs[name] = _rejoin_run(ctx, switch, name, off_s, boot_off, sleep)
        except StepError as e:
            raise StepError("run %s: %s" % (name, e), data=runs)
    reset_via_repl(ctx)
    bad = ["%s: %s" % (k, "; ".join(r["failed"])) for k, r in runs.items() if not r["ok"]]
    if bad:
        raise StepError("the badge did not rejoin in time: %s" % " | ".join(bad), data=runs)
    return runs


# H8 · Power cuts --------------------------------------------------------


# Three pairs, so that an older selection coming back shows: with two, the
# one before the last is always the one being written.
CUT_PAIRS = (("clock", None), ("clock", "minutely"), (None, "minutely"))


def h8_cuts(ctx, cuts=10, wait_s=120):
    """The badge saves the selection in a loop while the operator pulls the
    cable, with no battery fitted. After every cut the selection must be
    the last one saved or the one being saved. The screen tells the operator when to pull."""
    b = badge_ready(ctx, timeout=30.0)
    results, saves = [], []
    for cut in range(1, cuts + 1):
        off = b.mark("cut %d" % cut)
        b.exec_nowait("print()\n" + cutloop.loop_code(cut, CUT_PAIRS))
        if not b.wait_disconnected(wait_s):
            raise StepError("cut %d: the cable was not pulled in %d s" % (cut, wait_s))
        saved = cutloop.parse_saved([ln.text for ln in b.lines_since(off)])
        saves += [x["us"] for x in saved]
        if not b.wait_connected(wait_s):
            raise StepError("cut %d: the cable did not come back in %d s" % (cut, wait_s))
        time.sleep(4.0)  # let the shell boot and start the saved apps
        b = badge_ready(ctx)
        check = parsed(cutloop.parse_check, b.run(cutloop.check_code()).splitlines())
        got = cutloop.judge(saved, check, CUT_PAIRS)
        ctx.out("cut %d: %s, %d saves, in flight %s" % (cut, got["why"], got["saves"], got["in_flight"]))
        results.append(dict(got, private=check["private"]))
    b.run("import zeniba_settings as zs\nzs.save('clock', 'minutely')\n")
    reset_via_repl(ctx)
    total = cutloop.summarize(results)
    saves.sort()
    data = {"summary": total, "cuts": results,
            "save_ms": {"median": round(saves[len(saves) // 2] / 1000, 1), "max": round(saves[-1] / 1000, 1)}
            if saves else {}}
    if total["failed"]:
        raise StepError("the selection was lost or old after cuts %r: %r" % (total["failed"], results))
    return data


# H10 · Restore ----------------------------------------------------------


def h10_flash_stock(ctx):
    return flash(ctx, "stock-fs")


def h10_restore_drive(ctx):
    d = devices()
    vol = public_volume(ctx, timeout=10.0)
    mnt = d.mount(vol["path"])
    src = bench_file(ctx, "tufty-drive")
    d.copy_tree(str(src), mnt)
    got = d.tree_digests(mnt)
    want = listing(ctx, "tufty-drive.sha256")
    bad = sorted(k for k in want if got.get(k) != want[k])
    d.unmount(vol["path"])
    d.eject(vol["path"])
    if bad:
        raise StepError("restored drive differs: %s" % bad[:5])
    return {"files_restored": len(want)}


# The phases -------------------------------------------------------------

_ZEN = "^ZenibaOS: "
# The shell prints "launched" before the app's start() has returned, so only
# this line says whether the clock runs.
_FG_FAILED = _ZEN + r"foreground clock (failed to start|raised)"
# The shell's line for a U02 hook over HOOK_SLOW_MS (zeniba_shell.py, HF13).
_PROCMAN_SLOW = _ZEN + r"\w+ hook of zeniba_procman took \d+ ms"
_BY_AGENT = ("Not scripted yet: the agent driving the bench runs this step by hand from the plan and "
             "records the result with done or skip.")

_P08_PRESSES = ("When the screen shows PRESS A, press A once, at once. Later the clock stops advancing for up to "
                "12 s: press HOME once while it is frozen. Answer after the clock has run again for a moment and the "
                "screen no longer changes.")
_P08_SCREEN = "CLOCK, then PRESS A while the download pauses, then the clock again"
_P08_EXPECT = (("result", r"P08 .* RESULT PASS"), ("end", r"P08 .* END run="))
_P08_FAIL = (r"P08 .* RESULT (FAIL|SKIP)",)

PHASE_TITLES = {
    "H0": "Host preflight",
    "H1": "Identify, back up and set the clocks (stock firmware)",
    "H2": "Board services (board test image, P02)",
    "H3": "P08 lifecycle gate (P08 image)",
    "H4": "Candidate bring-up",
    "H5": "The wearer workflow",
    "H6": "Benches from the candidate's REPL",
    "H7": "Measurements under the combined workload",
    "H8": "Robustness",
    "H9": "Timed power run",
    "H10": "Restore and report",
}

PHASES = {
    "H0": [
        Step("H0.01", "Build the images and check their digests", action=h0_images),
        Step("H0.02", "Build the image audits and keep their reports", action=h0_audits),
        Step("H0.03", "Run the host test checks", action=h0_host_tests),
        Step("H0.04", "Fixture certificates for zeniba-fixture.test and the manifest", action=h0_fixture_certs),
        Step("H0.05", "The trust anchor for https://example.com/", action=h0_example_root,
             gates=("U01 TLS with /system/ca.der",)),
        Step("H0.06", "Wi-Fi file and P08 provisioning in BENCH", action=h0_provisioning),
        Step("H0.07", "2.4 GHz hotspot with the fixture name in its DNS", action=h0_hotspot),
        Step("H0.08", "Fixture serving the good variant on the hotspot", action=h0_fixture_serving),
    ],
    "H1": [
        Step("H1.01", "Badge on stock firmware with a REPL", "manual",
             instruction="Plug the badge into this computer with the USB data cable (through the power meter "
                         "if fitted) and switch it on. Leave it on its stock launcher.",
             screen="The stock Tufty launcher", photo=True),
        Step("H1.02", "Identify the board", action=h1_identify),
        Step("H1.03", "Stock disk mode", "manual",
             instruction="Press RESET twice quickly to enter the stock USB disk mode.",
             screen="The stock disk-mode screen; the host sees the TUFTY drive"),
        Step("H1.04", "Back up the TUFTY drive", action=h1_drive_backup),
        Step("H1.05", "Back to the stock launcher", "manual",
             instruction="If the badge did not restart by itself after the eject, press RESET once.",
             screen="The stock Tufty launcher"),
        Step("H1.06", "Back up the LittleFS root (bench record)", action=h1_record),
        Step("H1.07", "Set both clocks to UTC and check them", action=h1_clocks, gates=("P02 RTC",)),
        Step("H1.08", "Stock Wi-Fi: scan and join the hotspot", action=h1_stock_checks, gates=("P02 Wi-Fi",)),
        Step("H1.09", "Stock button read", "manual",
             instruction="Answer done first; then, within 15 s, press and hold A for about 3 s.",
             screen="Any", after=lambda ctx: _buttons_held(ctx), gates=("P02 buttons",)),
    ],
    "H2": [
        Step("H2.01", "Flash the board test image", action=lambda ctx: flash(ctx, "boardtest")),
        Step("H2.02", "Board test report (diag, psram)", action=lambda ctx: _boardtest_cmds(ctx, "diag", "psram"),
             expect=(("psram", r"\[psram\] available=1 size=8388608"), ("psram test", r"\[psram-test\].*errors=0"),
                     ("clock", r"\[clock\] sys_hz=250000000 .*vreg_mv=1200"), ("claims", r"\[claims\]"),
                     ("display hw", r"\[display-hw\]")),
             timeout=30.0, gates=("P02 PSRAM", "P02 clock", "P02 claims")),
        Step("H2.03", "Set the board test clock", action=lambda ctx: _boardtest_time(ctx),
             expect=(("rtc set", r"\[console\] rtc set status=ok"),), gates=("P02 RTC set",)),
        Step("H2.04", "Screen, doubling and RTC drawn", "manual",
             instruction="Photograph the screen. Check: ZENIBA BOARD TEST, date, large time advancing each "
                         "second in white with RTC OK, six button boxes, square 2x2 pixels, no tearing.",
             screen="ZENIBA BOARD TEST with the time advancing", gates=("P02 display", "P02 RTC drawn"), photo=True),
        Step("H2.05", "Buttons during transfers", "manual",
             instruction="Press each of A, B, C, UP, DOWN and HOME several times, short and long. Then tap "
                         "each as briefly as you can, five times each. Keep going for at least 60 s in total.",
             screen="A box turns green while its button is held",
             expect=(("streaming press", r"context=streaming .*during_transfer=1"),
                     ("10 s report", r"\[input\].*latency_us_max"), ("display report", r"\[display\].*frame_us_min"),
                     ("memory", r"\[sram\].*stack_status=ok")),
             timeout=70.0, gates=("P02 buttons during transfer", "P02 latency", "P02 frame timing", "P02 TE",
                                 "P02 memory")),
        Step("H2.06", "Button-to-pixel on the board test", "measure",
             instruction="Film 10 presses of A at 240 fps or faster, finger and screen in frame. Count frames "
                         "from first contact to the box turning green. Record min/median/max in ms.",
             asks=("b2p_min_ms", "b2p_median_ms", "b2p_max_ms", "fps"), gates=("U05 button-to-pixel",)),
    ],
    "H3": [
        Step("H3.00", "Back to stock firmware for bench install", action=lambda ctx: flash(ctx, "stock")),
        Step("H3.01", "Record the LittleFS root and install the P08 provisioning (bench record, install)",
             action=lambda ctx: _p08_install(ctx)),
        Step("H3.02", "Fixture serving with its own log for P08", action=lambda ctx: fixture_start(ctx)),
        Step("H3.03", "Flash the P08 image", action=lambda ctx: flash(ctx, "p08")),
        Step("H3.10", "HF1: a tap that no poll sees still arrives", "manual", action=lambda ctx: _hf1_start(ctx),
             instruction="The screen shows TAP A ONCE. Give A one short tap, whenever you like. The screen then "
                         "shows DONE.",
             screen="TAP A ONCE, then DONE", after=lambda ctx: _hf1_result(ctx),
             gates=("HF1 button edges", "P08 controls")),
        Step("H3.11", "HF5, HF6: taps made at the pin and the backlight after a soft reset", action=lambda ctx: h3_soft_reset_taps(ctx),
             gates=("HF5 buttons", "HF6 backlight")),
        Step("H3.04", "Soft run 1", "manual", action=lambda ctx: _p08_soft_start(ctx),
             instruction="Watch the badge for about 4 minutes. When the screen shows PRESS A, press A once, "
                         "within 15 s. Later the clock stops advancing for up to 12 s: press HOME once while it is "
                         "frozen. The agent also relays the console's ACTION lines. Answer done after the run ends.",
             screen="CLOCK, then PRESS A while the download pauses, then the clock again",
             expect=(("result", r"P08 .* RESULT PASS"), ("end", r"P08 .* END run=")), timeout=600.0,
             fail_on=(r"P08 .* RESULT (FAIL|SKIP)",),
             after=lambda ctx: _p08_export(ctx, "p08-run1"), gates=("P08 replace", "P08 controls")),
        Step("H3.05", "Soft run 2", "manual", action=lambda ctx: _p08_soft_start(ctx),
             instruction="As run 1: A within 15 s of PRESS A, HOME once while the clock is frozen. Answer done "
                         "after the run ends.",
             expect=(("result", r"P08 .* RESULT PASS"), ("end", r"P08 .* END run=")), timeout=600.0,
             fail_on=(r"P08 .* RESULT (FAIL|SKIP)",),
             after=lambda ctx: _p08_export(ctx, "p08-run2")),
        Step("H3.06", "Soft run 3", "manual", action=lambda ctx: _p08_soft_start(ctx),
             instruction="As run 1: A within 15 s of PRESS A, HOME once while the clock is frozen. Answer done "
                         "after the run ends.",
             expect=(("result", r"P08 .* RESULT PASS"), ("end", r"P08 .* END run=")), timeout=600.0,
             fail_on=(r"P08 .* RESULT (FAIL|SKIP)",),
             after=lambda ctx: _p08_export(ctx, "p08-run3")),
        Step("H3.07", "Cold run", "manual",
             instruction="Unplug the USB cable, switch the badge off and on with the LiPo removed so it is "
                         "fully unpowered, plug the cable back in. When the screen shows COLD BOOT press A. Then "
                         "A and HOME as before. Answer done after END.",
             screen="COLD BOOT, then the run",
             expect=(("cold", r"P08 .* BEGIN run=\S+ power_on_run=1 "), ("result", r"P08 .* RESULT PASS"),
                     ("end", r"P08 .* END run=")), timeout=600.0, fail_on=(r"P08 .* RESULT (FAIL|SKIP)",),
             after=lambda ctx: _p08_export(ctx, "p08-run4"), gates=("P08 memory cold run",)),
        Step("H3.08", "Correlate the four runs", action=lambda ctx: _p08_correlate(ctx, ["p08-run1", "p08-run2",
                                                                                         "p08-run3", "p08-run4"]),
             gates=("P08 one timeline", "P08 radio gaps", "P08 memory")),
        Step("H3.09", "Back to stock and restore the LittleFS (bench restore)",
             action=lambda ctx: _p08_restore(ctx)),
    ],
    "H4": [
        Step("H4.01", "Flash the candidate", action=h4_flash_candidate,
             expect=(("private unmounted", _ZEN + r"boot selection .*private volume not mounted"),
                     ("launcher", _ZEN + r"launcher: \d+ packages")),
             timeout=30.0,
             gates=("U01 frozen shell on rp2", "S02 boot mount on stock LittleFS")),
        Step("H4.02", "Format settings volume from recovery", "manual",
             instruction="On the badge: in the launcher move to Storage and recovery (near the bottom) and press "
                         "A. Choose Format settings volume, press A, then press B three times to confirm. "
                         "Photograph the confirmation screen before the third press.",
             screen="Confirmation asking for three presses of B, then the volume formatted",
             after=lambda ctx: _private_mounted(ctx), gates=("S03 format private", "U01 confirmation"), photo=True),
        Step("H4.03", "Recovery gesture: C held at reset", "manual",
             instruction="Hold C, press and release RESET, keep holding C until the recovery screen shows.",
             screen="Recovery: 'C was held at start'",
             expect=(("gesture", _ZEN + r"recovery gesture \(C held\)"),), timeout=30.0,
             gates=("U01 GPIO 10 at reset", "U01 recovery"), photo=True),
        Step("H4.07", "Put the stock files back on the public volume", action=h4_drive_contents,
             gates=("S05 copy throughput",)),
        Step("H4.04", "Double-tap RESET into USB disk mode", "manual",
             instruction="Press RESET twice within one second.",
             screen="USB DISK MODE with the instructions; the host sees the public drive",
             after=h4_disk_check, timeout=30.0, gates=("S05 double-tap", "S05 eject status", "S05 desktop mount"), photo=True),
        Step("H4.05", "HOME + RESET still reaches the boot ROM", "manual",
             instruction="Hold HOME (BOOT), press and release RESET, release HOME. Answer done when the screen "
                         "is dark, then press RESET once more to boot the candidate.",
             screen="Dark screen; the host sees the RP2350 drive",
             after=lambda ctx: _boot_rom_seen(), gates=("S05 BOOTSEL",)),
        Step("H4.06", "HF4: punctuation in the launcher and in recovery", "manual",
             instruction="In the launcher, press DOWN until one of the stock packages, for example iss_tracker, is "
                         "selected. Then open Storage and recovery.",
             screen="No solid blocks: the ! tag, underscores, parentheses, commas and apostrophes are readable",
             gates=("HF4 glyphs", "U01 legibility"), photo=True),
    ],
    "H5": [
        Step("H5.01", "Install clock and minutely over USB, eject", action=h5_install,
             expect=(("launcher scan", _ZEN + r"launcher: \d+ packages"),), timeout=30.0,
             gates=("U04 real USB copy", "S05 copy and eject", "U01 disk screen")),
        Step("H5.02", "Boot apps: clock and minutely", "manual",
             instruction="In the launcher open Settings (A), then Boot apps (A). Choose clock as the "
                         "foreground and minutely as the worker, and save. Leave Boot apps open for the photo.",
             screen="Boot apps with FG clock and WK minutely",
             expect=(("saved pair", _ZEN + r"boot apps saved foreground='clock' worker='minutely'"),),
             timeout=10.0, gates=("U03 boot selectors",), photo=True),
        Step("H5.03", "Reset: the defaults start", action=h5_reset,
             expect=(("boot log", _ZEN + r"boot selection foreground='clock' worker='minutely'"),
                     ("worker first", _ZEN + r"worker [Mm]inutely spawned as instance \d+"),
                     ("foreground", _ZEN + r"foreground clock launched as instance \d+"),
                     ("join after fg", _ZEN + r"Wi-Fi join started")),
             in_order=True, fail_on=(_FG_FAILED,), settle=2.0, timeout=30.0, gates=("U01 boot order", "U01 join after foreground", "S06 boot reader")),
        Step("H5.04", "The clock draws the time; the worker fetches", "manual",
             instruction="Watch the clock for 70 s. Note the time it shows against your phone's UTC time.",
             screen="HH:MM large, the seconds below it advancing, and the date",
             asks=("clock_offset_s",), timeout=5.0,
             after=lambda ctx: _worker_latest(ctx), gates=("U04 HTTPS with ca.der", "U03 RTC"), photo=True),
        Step("H5.05", "HOME opens the launcher with the clock held", "manual",
             instruction="Press HOME once.", screen="The launcher, worker minutely shown under the title bar",
             expect=(("home hook", _ZEN + r"procman: Home gen=\d+"),), timeout=10.0,
             # The shell logs a slow hook after the hook returns (HF13).
             fail_on=(_PROCMAN_SLOW,), settle=1.0,
             gates=("U02 Home", "U02 Home hook"), photo=True),
        Step("H5.06", "Processes stops the worker", "manual",
             instruction="Open Processes (A). Move to the worker slot (DOWN) and press B. Then go back with HOME.",
             screen="FG clock held, WK minutely running independent; after B the worker slot is free",
             expect=(("stop", _ZEN + r"worker [Mm]inutely stopped"),), timeout=10.0,
             gates=("U02 Processes", "U02 stop times"), photo=True),
        Step("H5.07", "Files deletes the minutely package", "manual",
             instruction="Open Files (A), go to apps, then minutely. Press B and confirm the delete.",
             screen="A question first, then the launcher saying Deleted minutely",
             gates=("U03 delete", "U03 real-size delete"), photo=True),
        Step("H5.08", "Reset: the clock alone", action=h5_reset,
             expect=(("boot log", _ZEN + r"boot selection foreground='clock' worker=None"),
                     ("foreground", _ZEN + r"foreground clock launched")), timeout=30.0,
             fail_on=(_FG_FAILED,), settle=2.0,
             gates=("U03 selection survives reset",)),
        Step("H5.09", "Break the clock with a half copy", action=h5_truncate_clock,
             expect=(("failure", _FG_FAILED),), timeout=30.0),
        Step("H5.10", "The broken clock returns to the launcher", "manual",
             instruction="Read the launcher.",
             screen="Launcher with 'clock failed to start' and a reason; USB disk mode and Storage and "
                    "recovery still listed", gates=("U01 broken foreground",), photo=True),
        Step("H5.11", "C held at start: nothing starts", "manual",
             instruction="Hold C, press and release RESET, keep holding until recovery shows.",
             screen="Recovery; no app; no radio",
             expect=(("gesture", _ZEN + r"recovery gesture \(C held\)"),), timeout=30.0,
             gates=("U01 recovery with broken app",), photo=True),
        Step("H5.12", "Repair the clock over USB", action=h5_repair_clock,
             expect=(("clock back", _ZEN + r"foreground clock launched"),), timeout=30.0,
             fail_on=(_FG_FAILED,), settle=3.0,
             gates=("U05 repair", "S05 repair")),
        Step("H5.13", "The repaired clock is the default", "manual",
             instruction="Read the screen.", screen="The clock, advancing every second",
             gates=("U05 integrated workflow",), photo=True),
        Step("H5.14", "HF2: Set clock sets both clocks", "manual",
             instruction="HOME, then Settings, Date & time, Set manually (A on each). Press A three times to reach the "
                         "hour, press UP once, then press A three more times. The host puts the right time back afterwards.",
             screen="SET CLOCK, then 'Clock set to ...'",
             expect=(("set", _ZEN + r"clock set to \d{4}-"),), after=h5_clock_set,
             gates=("HF2 rtc_set", "U03 rtc_set"), photo=True),
    ],
    "H6": [
        Step("H6.01", "P08 on the candidate: record its private volume and install the provisioning",
             action=lambda ctx: _p08_install(ctx)),
        Step("H6.02", "Recovery boot before the gate", "manual",
             instruction="Hold C, press and release RESET, keep holding C until the recovery screen shows.",
             screen="Recovery: 'C was held at start'",
             expect=(("gesture", _ZEN + r"recovery gesture \(C held\)"),), timeout=30.0),
        Step("H6.03", "P08 on the candidate, run 1", "manual", action=lambda ctx: h6_p08_start(ctx, fresh=False),
             instruction=_P08_PRESSES, screen=_P08_SCREEN,
             expect=_P08_EXPECT, timeout=600.0, fail_on=_P08_FAIL,
             after=lambda ctx: _p08_export(ctx, "p08-cand1"),
             gates=("U05 P08 repeat", "U05 callback duration", "U05 radio gaps")),
        Step("H6.04", "P08 on the candidate, run 2", "manual", action=lambda ctx: h6_p08_start(ctx, fresh=True),
             instruction=_P08_PRESSES, screen=_P08_SCREEN,
             expect=_P08_EXPECT, timeout=600.0, fail_on=_P08_FAIL,
             after=lambda ctx: _p08_export(ctx, "p08-cand2"), gates=("U05 P08 repeat",)),
        Step("H6.05", "P08 on the candidate, run 3", "manual", action=lambda ctx: h6_p08_start(ctx, fresh=True),
             instruction=_P08_PRESSES, screen=_P08_SCREEN,
             expect=_P08_EXPECT, timeout=600.0, fail_on=_P08_FAIL,
             after=lambda ctx: _p08_export(ctx, "p08-cand3"), gates=("U05 P08 repeat",)),
        Step("H6.06", "Cold boot into recovery", "manual",
             instruction="Unplug the USB cable and the LiPo, wait 10 s, then hold C while you plug the USB cable "
                         "back in. Keep holding C until the recovery screen shows. Leave the LiPo out.",
             screen="Recovery: 'C was held at start'",
             expect=(("gesture", _ZEN + r"recovery gesture \(C held\)"),), timeout=30.0),
        Step("H6.07", "P08 on the candidate, cold run", "manual", action=lambda ctx: h6_p08_start(ctx, fresh=False),
             instruction=_P08_PRESSES, screen=_P08_SCREEN,
             expect=_P08_EXPECT, timeout=600.0, fail_on=_P08_FAIL,
             after=lambda ctx: _p08_export(ctx, "p08-cand4"), gates=("U05 P08 repeat", "U05 memory peaks")),
        Step("H6.08", "Correlate the four runs on the candidate",
             action=lambda ctx: _p08_correlate(ctx, P08_CANDIDATE, CANDIDATE_VERSION),
             gates=("U05 P08 repeat", "U05 radio gaps", "U05 memory peaks")),
        Step("H6.09", "S02: saves under load, correlated with the fixture", action=h6_s02,
             gates=("U05 flash stalls", "S02 stalls", "S02 DMA guard")),
        Step("H6.10", "Put the candidate's private volume back (bench restore)",
             action=lambda ctx: _p08_restore(ctx, image=None, captures="p08-cand*.log")),
        Step("H6.11", "Install the IPC bench packages", action=h6_ipc_install),
        Step("H6.12", "S01: IPC across a stop, a restart and Home", "manual", action=h6_ipc_start,
             instruction="The screen shows IPCFG weather with counters. Press HOME once. The launcher opens, and "
                         "after 5 s the app comes back by itself.",
             screen="The launcher for 5 s, then IPCFG weather again",
             after=h6_ipc_result, gates=("S01", "U02 queued IPC", "U05 queued IPC")),
        Step("H6.13", "Reinstall clock and minutely and check that clock starts", action=h5_install,
             expect=(("defaults", _ZEN + r"foreground clock launched"),), timeout=30.0),
        Step("H6.14", "Scan time and heap with 5, 30 and 64 packages", action=h6_scan,
             gates=("S04 scan time", "U01 scan time")),
    ],
    "H7": [
        Step("H7.01", "Button-to-pixel latency on the candidate", "measure",
             instruction="With clock and minutely running, open the launcher. Film 10 DOWN presses and 10 HOME "
                         "presses from the clock at 240 fps or faster. Count frames from contact to the first "
                         "changed pixel.",
             asks=("down_min_ms", "down_median_ms", "down_max_ms", "home_min_ms", "home_median_ms", "home_max_ms",
                   "fps"), gates=("U05 button-to-pixel", "U02 Home to launcher")),
        Step("H7.02", "Per-minute requests for one hour", "measure",
             instruction="Leave clock and minutely running for 60 minutes. The host counts example.com queries "
                         "in the hotspot's DNS log.", asks=("requests", "minutes"),
             gates=("U04 one request per minute", "U04 ticks_ms limiter")),
        Step("H7.03", "Screen off across a fetch", "manual",
             instruction="Launcher, Screen off (A). Wait 2 minutes. Press any button.",
             screen="Panel dark for 2 minutes, then the clock", gates=("U04 backlight off fetch",), photo=True),
        Step("H7.04", "Sleep and wake", "manual",
             instruction="Launcher, Sleep (A). Wait 1 minute, press any button. Film the wake.",
             screen="Dark; after a press the saved apps start with new instance numbers",
             asks=("wake_ms",), gates=("U04 sleep and wake", "U04 wake latency"), photo=True),
        Step("H7.05", "Current draw", "measure",
             instruction="LiPo unplugged, meter inline. Read the 60 s average current with: clock in front "
                         "(backlight 128, the shell's level), "
                         "screen off, asleep, and the peak during a fetch.",
             asks=("awake_ma", "screen_off_ma", "asleep_ma", "fetch_peak_ma", "usb_v"),
             gates=("U04 current", "U05 power inputs")),
        Step("H7.06", "Wi-Fi leave and rejoin: 60 s and 180 s outages, and a boot with the hotspot off",
             action=h7_rejoin,
             instruction="Three sub-runs of about 450 s, 570 s and 320 s: about 22 minutes, plus the resets. The "
                         "hotspot is switched off and on with nmcli and is turned back on if the step stops while "
                         "it is off.",
             gates=("U04 rejoin", "U01 join")),
        Step("H7.07", "Home to the launcher's frame, on the badge's clock", action=h7_home_time,
             gates=("U02 Home to launcher",)),
        Step("H7.08", "A foreground held for ten minutes", action=h7_held,
             gates=("U02 held memory",)),
        Step("H7.09", "200 DOWN presses at the pin to the launcher's frame", action=h7_down_time,
             gates=("U05 button-to-pixel", "P02 buttons")),
    ],
    "H8": [
        Step("H8.01", "Power cut during selection saves, ten times", action=h8_cuts,
             gates=("S03 power loss", "S06 power loss")),
        Step("H8.02", "USB pulled during a host copy", "manual", instruction=_BY_AGENT,
             gates=("S05 interrupted copy",)),
        Step("H8.03", "Host format of the public volume", "manual", instruction=_BY_AGENT,
             gates=("S05 host format",)),
        Step("H8.04", "Non-ASCII and mixed-case names", "manual", instruction=_BY_AGENT,
             gates=("S04 names", "U03 names")),
        Step("H8.05", "RTC across a battery removal", "manual", instruction=_BY_AGENT,
             gates=("P02 RTC battery",)),
        Step("H8.06", "Malformed wifi.json", "manual", instruction=_BY_AGENT, gates=("S06 malformed",)),
    ],
    "H9": [
        Step("H9.01", "Ten-hour run on the LiPo", "measure",
             instruction="Charge fully, unplug USB, boot clock and minutely, backlight at the shell's level 128. The "
                         "host pings the badge and logs DNS queries until it stops answering.",
             asks=("hours", "requests", "late_requests"), gates=("U05 timed run",)),
    ],
    "H10": [
        Step("H10.01", "Flash stock firmware with its filesystem", action=h10_flash_stock),
        Step("H10.02", "Stock disk mode", "manual",
             instruction="Press RESET twice quickly to enter the stock USB disk mode.",
             screen="The stock disk-mode screen"),
        Step("H10.03", "Copy the TUFTY drive backup back", action=h10_restore_drive),
        Step("H10.04", "Stock launcher", "manual", instruction="Press RESET once if the badge did not restart.",
             screen="The stock Tufty launcher", photo=True),
    ],
}


# Small actions used above -----------------------------------------------


def _private_mounted(ctx):
    """After the format: the private volume is mounted and lists, read at
    the REPL; then the badge resets back into the shell."""
    b = badge_ready(ctx)
    out = b.run("import zeniba_storage, os\nprint(repr(zeniba_storage.private_state()))\nprint(repr(os.listdir('/')))")
    lines = out.strip().splitlines()
    if not lines or "'mounted'" not in lines[0] and "'formatted'" not in lines[0]:
        raise StepError("private volume not mounted after the format: %s" % out.strip())
    reset_via_repl(ctx)
    return {"private_state": lines[0], "root": lines[-1]}


def _boot_rom_seen():
    drive = wait_boot_drive(5.0)
    if drive is None:
        raise StepError("no RP2350 drive after HOME + RESET")
    return {"boot_rom_drive": drive.get("path")}


def _buttons_held(ctx):
    """Samples A and HOME for 20 s; passes once A reads pressed (0) while
    HOME reads released (1)."""
    b = badge_ready(ctx)
    code = (
        "from machine import Pin\nimport time\n"
        "a = Pin(Pin.board.BUTTON_A, Pin.IN, Pin.PULL_UP)\n"
        "h = Pin(Pin.board.BUTTON_HOME, Pin.IN, Pin.PULL_UP)\n"
        "seen = None\nn = 0\nt = time.ticks_ms()\n"
        "while time.ticks_diff(time.ticks_ms(), t) < 20000:\n"
        "    v = [a.value(), h.value()]\n"
        "    n += 1\n"
        "    if v == [0, 1]:\n"
        "        seen = time.ticks_diff(time.ticks_ms(), t)\n"
        "        break\n"
        "    time.sleep_ms(20)\n"
        "print('BUTTONS', seen, n)\n"
    )
    out = b.run(code, timeout=40).strip().splitlines()[-1]
    if "None" in out:
        raise StepError("A never read pressed with HOME released in 20 s: %s" % out)
    return {"buttons": out}


def _boardtest_cmds(ctx, *cmds):
    b = ctx.badge()
    if not b.wait_connected(30.0):
        raise StepError("no serial port after flashing the board test")
    time.sleep(1.0)
    for c in cmds:
        b.write((c + "\r").encode())
        time.sleep(1.5)


def _boardtest_time(ctx):
    b = ctx.badge()
    if not b.wait_connected(20.0):
        raise StepError("no serial port after flashing the board test")
    b.write(time.strftime("time %Y-%m-%d %H:%M:%S\r", time.gmtime()).encode())


def _p08_install(ctx):
    """bench install, after bench record when this private directory has no
    record yet. Each P08 bench needs a directory of its own: record refuses
    to run twice, and restore compares with the record."""
    out = []
    if not (ctx.need_bench() / "record-complete").exists():
        out.append(bench_sh(ctx, "record").splitlines()[-1])
    out.append(bench_sh(ctx, "install").splitlines()[-1])
    return {"bench": out}


def _hf1_start(ctx):
    """Starts the HF1 tap test; it waits for the tap and ends itself."""
    b = badge_ready(ctx, timeout=30.0)
    off = b.mark("irqtest")
    b.exec_nowait(badgecode.irqtest_code(900))
    b.expect(r"IRQTEST start ", 10.0, since=off)
    return {"script_offset": off}


def _hf1_result(ctx):
    lines = script_wait(ctx, script_offset(ctx), r"IRQTEST end ", 15)
    got = parsed(badgecode.parse_irqtest, lines)
    ctx.badge().interrupt()
    if not got["ok"]:
        raise StepError("the tap did not come back as one press: %r" % got)
    return got


def h3_soft_reset_taps(ctx):
    b = badge_ready(ctx, timeout=30.0)
    if not b.raw_soft_reset():
        raise StepError("no raw prompt after the soft reset")
    got = parsed(badgecode.parse_padtap, b.run(badgecode.PADTAP).splitlines())
    if not got["ok"] or got["inits"] < 2:
        raise StepError("taps or the backlight were lost after the soft reset: %r" % got)
    return got


def _p08_soft_start(ctx):
    b = badge_ready(ctx)
    b.write(b"\x04")


def _p08_export(ctx, name):
    """Writes the run's P08 lines, from its step mark on, to a capture file
    the correlator and bench restore read."""
    state = ctx.session.get_state()
    off = state.get("pending", {}).get("offset") or 0
    ended = True
    try:
        # The operator may answer before the run is over.
        ctx.badge().expect(r"P08 .* END run=", 600.0 if ctx.operator_passed else 0.0, since=off)
    except Exception:
        ended = False
    lines = [ln.text for ln in ctx.badge().lines_since(off)]
    p = ctx.path / (name + ".log")
    p.write_text("\n".join(lines) + "\n")
    if not ended:
        raise StepError("the P08 run printed no END line; the capture so far is %s" % p.name)
    return {"capture": p.name, "lines": len(lines)}


def _p08_correlate(ctx, runs, version=None):
    """Correlates each capture once the fixture has logged the end of its
    `owned` transfer, about 120 s after the badge's END."""
    out, metrics = {}, {}
    log = ctx.path / "fixture-good.jsonl"
    for r in runs:
        cap = ctx.path / (r + ".log")
        text = cap.read_text()
        run = re.search(r" BEGIN run=(p8[0-9a-f]+) ", text)
        if run is None:
            raise StepError("%s holds no BEGIN line" % cap.name)
        deadline = time.monotonic() + 180
        while not any('"%s-owned"' % run.group(1) in x and '"aborted"' in x for x in log.read_text().splitlines()):
            if time.monotonic() > deadline:
                raise StepError("the fixture never logged the aborted transfer of %s" % run.group(1))
            time.sleep(2)
        merged = ctx.path / (r + "-merged.txt")
        argv = ["python3", "experiment/lifecycle/correlate.py", "--badge", str(cap), "--fixture", str(log),
                "--out", str(merged)]
        res = ctx.run(argv + (["--version", version] if version else []), check=False)
        out[r] = "CORRELATE PASS" in res
        metrics[r] = re.findall(r"P08 +-?\d+ ms ((?:RADIO|MEM|LIMIT|RESULT|BEGIN|BOARD) .*)", text)
        for p in (cap, merged):
            if p.exists():
                ctx.session.attach(str(p))
    if not all(out.values()):
        raise StepError("correlation failed: %r" % out)
    return {"correlate": out, "metrics": metrics}


def _p08_restore(ctx, image="stock", captures="p08-run*.log"):
    r = flash(ctx, image) if image else {}
    caps = sorted(str(p) for p in ctx.path.glob(captures))
    out = bench_sh(ctx, "restore", *caps)
    if "restore verified" not in out:
        raise StepError("bench restore did not verify")
    r["restore"] = "verified"
    return r


def _worker_latest(ctx):
    """The minutely worker's own record of its fetches, read from its
    module cache at the REPL: LATEST (seq, status, digest) and STARTS. The
    shell stops at Ctrl-C, so the badge soft-resets afterwards; a soft
    reset keeps the always-on timer and restarts the saved defaults.
    Status 0 is a complete fetch; 1 is ERR_CLOCK, 10 ERR_PROTOCOL
    (docs/network-service.md, terminal codes)."""
    b = badge_ready(ctx)
    clocks = parsed(badgecode.parse_clocks, b.run(badgecode.CLOCKS).splitlines(), time.time())
    out = b.run(
        "import _zeniba as z\n"
        "m = z.modules(1)\n"
        "w = m.get('worker') if m else None\n"
        "print(repr((w.LATEST, w.STARTS) if w else None))\n"
    ).strip().splitlines()[-1]
    import ast

    got = ast.literal_eval(out)
    off = b.mark("soft reset after worker check")
    b.soft_reset()
    try:
        b.expect(_ZEN + r"foreground \S+ launched", 30.0, since=off)
    except Exception:
        raise StepError("the shell did not restart after the soft reset")
    if got is None:
        raise StepError("no minutely worker in slot 1")
    latest, starts = got
    data = {"worker_latest": latest, "worker_starts_ms": starts, "clocks": clocks}
    # HF2. The boot's own line, "clock copied-from-pcf85063a", is printed
    # before the host can reopen the port, and images before HF15 lost it;
    # clock_sync() returns its value.
    if clocks["sync"] != "copied-from-pcf85063a" or int(clocks["aon"][:4]) < 2025 \
            or abs(clocks["aon_minus_rtc_s"]) > 1:
        raise StepError("the always-on timer was not set from the PCF85063A at boot: %r" % clocks)
    if latest.get("status") != 0 or latest.get("seq", 0) < 1:
        raise StepError("the worker's last fetch ended with status %r after %d requests: %r"
                        % (latest.get("status"), len(starts), latest))
    data.update(_dns_seen(ctx, "example.com", required=False))
    return data


def _dns_seen(ctx, name, required=True):
    """Counts the hotspot dnsmasq's log lines for `name` since the step
    began, from the journal."""
    state = ctx.session.get_state()
    since = state.get("pending", {}).get("started") or (time.time() - 120)
    p = subprocess.run(["journalctl", "--since", "@%d" % int(since), "-o", "cat", "--no-pager", "-g",
                        "query\\[A\\] " + name.replace(".", "\\.")], capture_output=True, text=True)
    n = len([x for x in p.stdout.splitlines() if name in x])
    if n == 0 and required:
        raise StepError("no DNS query for %s from the badge since the step began" % name)
    return {"dns_queries_" + name: n}


# Lookup -----------------------------------------------------------------


def phase_steps(name):
    if name not in PHASES:
        raise SystemExit("no phase %s; phases: %s" % (name, " ".join(PHASES)))
    return PHASES[name]


def find_step(step_id):
    for s in phase_steps(step_id.split(".")[0]):
        if s.id == step_id:
            return s
    raise SystemExit("no step %s" % step_id)
