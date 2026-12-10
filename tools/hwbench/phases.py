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
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import time
from pathlib import Path

# The serial port of any Raspberry Pi RP2350 USB device in CDC mode: stock
# MicroPython, the ZenibaOS images and the board test all use VID 2e8a.
DEFAULT_SERIAL_GLOB = "/dev/serial/by-id/usb-*-if00"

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
                  "608c9f1802d48602e79f89ded791aae4b9502dd3b17959ffbc1af4cc957ab138"),
    "p08": ("tufty2350-p08-lifecycle", "zenibaos-p08-lifecycle.uf2",
            "1a85531d21455f3eaaac845a2d8d22a38a8716f6c060b94013aad91ca59acf66"),
    "boardtest": ("tufty2350-boardtest", "zenibaos-boardtest.uf2",
                  "c9858f2f07999ed731990ce5abb443db5ef5d671de595d7039faa5d9fdd91e91"),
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
    """The step failed; the message says why."""


class NeedOperator(Exception):
    """An auto step needs a person before its action can run again."""

    def __init__(self, instruction, screen=""):
        super().__init__(instruction)
        self.instruction = instruction
        self.screen = screen


class Step:
    def __init__(self, id, title, kind="auto", *, action=None, after=None, instruction="", screen="",
                 expect=(), timeout=10.0, gates=(), asks=(), photo=False):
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
    """The hotspot's SSID and passphrase, generated once and kept in BENCH."""
    p = bench_file(ctx, "hotspot.json")
    if not p.exists():
        cfg = {"ssid": "zeniba-bench-" + secrets.token_hex(2), "key": secrets.token_urlsafe(18)}
        write_private(p, json.dumps(cfg))
        write_private(bench_file(ctx, "redact.txt"), cfg["ssid"] + "\n" + cfg["key"] + "\n")
    return json.loads(p.read_text())


def snapshot(ctx, name):
    """One webcam frame of the badge and the meter, attached to the session.
    Returns the attachment record, or None without a camera."""
    if not os.path.exists(CAMERA) or shutil.which("ffmpeg") is None:
        return None
    tmp = ctx.path / ("%s.jpg" % name)
    p = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "v4l2", "-input_format", "mjpeg", "-video_size",
                        "1920x1080", "-i", CAMERA, "-vf", "select=gte(n\\,20)", "-frames:v", "1", "-y", str(tmp)],
                       capture_output=True, text=True, timeout=30)
    if p.returncode != 0 or not tmp.exists():
        return None
    a = ctx.session.attach(str(tmp), tmp.name)
    tmp.unlink()
    return a


# Badge helpers ----------------------------------------------------------


def devices():
    import devices as d

    return d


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
    drive = d.find_boot_drive(d.lsblk())
    how = "already in the boot ROM"
    if drive is None and ctx.mux_running() and ctx.badge().connected():
        b = ctx.badge()
        if b.interrupt(timeout=3.0):
            b.bootloader()
            how = "machine.bootloader()"
            drive = wait_boot_drive(15.0)
    if drive is None:
        raise NeedOperator("Hold HOME (BOOT), press and release RESET, then release HOME.",
                           "The screen goes dark; the host sees an RP2350 drive")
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
    d = devices()
    d.unmount(vol["path"])
    d.eject(vol["path"])
    b = ctx.badge()
    if not b.wait_connected(30.0):
        raise StepError("the badge did not come back on serial after the eject")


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


def reset_via_repl(ctx):
    b = badge_ready(ctx)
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
    shutil.copyfile(ca, bench_file(ctx, "zeniba-ca.der"))
    os.chmod(bench_file(ctx, "zeniba-ca.der"), 0o600)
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
                 "ipv6.method", "disabled", "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", hs["key"]])
    ctx.run(["nmcli", "connection", "up", HOTSPOT_CON], timeout=60)
    addrs = dns_query(HOTSPOT_ADDR, FIXTURE_HOST)
    if HOTSPOT_ADDR not in addrs:
        raise StepError("the hotspot's DNS answers %r for %s" % (addrs, FIXTURE_HOST))
    ex = dns_query(HOTSPOT_ADDR, "example.com")
    if not ex:
        raise StepError("the hotspot's DNS does not resolve example.com")
    return {"hotspot": HOTSPOT_CON, "addr": HOTSPOT_ADDR, "fixture_dns": addrs, "example_dns": ex}


def fixture_start(ctx, variant="good", log_chunks=False):
    pidf = ctx.path / ("fixture-%s.pid" % variant)
    if pidf.exists():
        try:
            os.kill(int(pidf.read_text()), 0)
            return
        except (OSError, ValueError):
            pass
    log = ctx.path / ("fixture-%s.jsonl" % variant)
    argv = ["python3", str(ctx.repo / "tools/paced-fixture/fixture.py"), "serve", "--variant", variant,
            "--port", str(FIXTURE_PORT), "--log", str(log)]
    if log_chunks:
        argv.append("--log-chunks")
    out = open(ctx.path / ("fixture-%s.out" % variant), "ab")
    p = subprocess.Popen(argv, cwd=str(ctx.repo), stdout=out, stderr=out, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    pidf.write_text("%d\n" % p.pid)
    time.sleep(1.0)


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
    if dst.exists():
        raise StepError("%s exists; the drive backup runs once" % dst)
    digests = d.copy_tree(mnt, str(dst))
    write_private(bench_file(ctx, "tufty-drive.sha256"),
                  "".join("%s  %s\n" % (v, k) for k, v in sorted(digests.items())))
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
        dev = ctx.badge().status().get("path")
        hwbench.mux_stop(ctx.session)
        time.sleep(0.5)
    env = dict(os.environ, BENCH=str(ctx.need_bench()), DEV=dev or os.environ.get("DEV", ""))
    try:
        p = subprocess.run(["bash", str(ctx.repo / "experiment/lifecycle/bench.sh"), *args], cwd=str(ctx.repo),
                           env=env, capture_output=True, text=True, timeout=1800)
    finally:
        if was:
            hwbench.mux_start(ctx.session, ctx.session.info.get("mux_device") or DEFAULT_SERIAL_GLOB)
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
    out = b.run(code, timeout=60)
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
    want = {}
    for line in bench_file(ctx, "tufty-drive.sha256").read_text().splitlines():
        digest, _, name = line.partition("  ")
        want[name] = digest
    got = d.tree_digests(mnt)
    missing = sorted(set(want) - set(got))
    changed = sorted(k for k in set(want) & set(got) if want[k] != got[k])
    eject(ctx, vol)
    if missing or changed:
        raise StepError("drive differs from the H1 backup: missing %s, changed %s" % (missing[:5], changed[:5]))
    return {"files_checked": len(want), "size_bytes": vol.get("size")}


# H5 · Wearer workflow ---------------------------------------------------


def h5_install(ctx):
    vol, mnt = enter_disk_mode(ctx)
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
    return {"copied": sorted(digests), "verified_on_badge": len(digests) - 1}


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
    reset_via_repl(ctx)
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
    want = {}
    for line in bench_file(ctx, "tufty-drive.sha256").read_text().splitlines():
        digest, _, name = line.partition("  ")
        want[name] = digest
    bad = sorted(k for k in want if got.get(k) != want[k])
    d.unmount(vol["path"])
    d.eject(vol["path"])
    if bad:
        raise StepError("restored drive differs: %s" % bad[:5])
    return {"files_restored": len(want)}


# The phases -------------------------------------------------------------

_ZEN = "^ZenibaOS: "
_BY_AGENT = ("Not scripted yet: the agent driving the bench runs this step by hand from the plan and "
             "records the result with done or skip.")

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
             instruction="Hold A and keep holding it until the step is recorded; answer done while holding.",
             screen="Any", after=lambda ctx: _buttons_held(ctx), gates=("P02 buttons",)),
    ],
    "H2": [
        Step("H2.01", "Flash the board test image", action=lambda ctx: flash(ctx, "boardtest"),
             expect=(("boot report", r"\[boot\]"), ("psram", r"\[psram\] available=1 size=8388608"),
                     ("clock", r"\[clock\] sys_hz=250000000"), ("claims", r"\[claims\]")),
             timeout=20.0, gates=("P02 PSRAM", "P02 clock", "P02 claims")),
        Step("H2.02", "Set the board test clock", action=lambda ctx: _boardtest_time(ctx),
             expect=(("rtc set", r"\[console\] rtc set status=ok"),), gates=("P02 RTC set",)),
        Step("H2.03", "Screen, doubling and RTC drawn", "manual",
             instruction="Photograph the screen. Check: ZENIBA BOARD TEST, date, large time advancing each "
                         "second in white with RTC OK, six button boxes, square 2x2 pixels, no tearing.",
             screen="ZENIBA BOARD TEST with the time advancing", gates=("P02 display", "P02 RTC drawn"), photo=True),
        Step("H2.04", "Buttons during transfers", "manual",
             instruction="Press each of A, B, C, UP, DOWN and HOME several times, short and long. Then tap "
                         "each as briefly as you can, five times each. Keep going for at least 60 s in total.",
             screen="A box turns green while its button is held",
             expect=(("streaming press", r"context=streaming during_transfer=1"),
                     ("10 s report", r"\[input\].*latency_us_max"), ("display report", r"\[display\].*frame_us_min"),
                     ("memory", r"\[sram\].*stack_status=ok")),
             timeout=70.0, gates=("P02 buttons during transfer", "P02 latency", "P02 frame timing", "P02 TE",
                                 "P02 memory")),
        Step("H2.05", "Button-to-pixel on the board test", "measure",
             instruction="Film 10 presses of A at 240 fps or faster, finger and screen in frame. Count frames "
                         "from first contact to the box turning green. Record min/median/max in ms.",
             asks=("b2p_min_ms", "b2p_median_ms", "b2p_max_ms", "fps"), gates=("U05 button-to-pixel",)),
    ],
    "H3": [
        Step("H3.01", "Install the P08 provisioning on stock firmware (bench install)",
             action=lambda ctx: {"bench": bench_sh(ctx, "install").splitlines()[-1]}),
        Step("H3.02", "Fixture serving with its own log for P08", action=lambda ctx: fixture_start(ctx)),
        Step("H3.03", "Flash the P08 image", action=lambda ctx: flash(ctx, "p08")),
        Step("H3.04", "Soft run 1", "manual", action=lambda ctx: _p08_soft_start(ctx),
             instruction="Watch the badge. When the screen shows PRESS A, press A once. When the log asks for "
                         "HOME (about 12 s of a frozen screen during `long`), press HOME once. Film the replace "
                         "part. Answer done after the badge prints END.",
             screen="CLOCK, then PRESS A while the download pauses, then the clock again",
             expect=(("result", r"P08 .* RESULT PASS"), ("end", r"P08 .* END run=")), timeout=600.0,
             after=lambda ctx: _p08_export(ctx, "p08-run1"), gates=("P08 replace", "P08 controls")),
        Step("H3.05", "Soft run 2", "manual", action=lambda ctx: _p08_soft_start(ctx),
             instruction="As run 1: A at PRESS A, HOME when asked. Answer done after END.",
             expect=(("result", r"P08 .* RESULT PASS"), ("end", r"P08 .* END run=")), timeout=600.0,
             after=lambda ctx: _p08_export(ctx, "p08-run2")),
        Step("H3.06", "Soft run 3", "manual", action=lambda ctx: _p08_soft_start(ctx),
             instruction="As run 1: A at PRESS A, HOME when asked. Answer done after END.",
             expect=(("result", r"P08 .* RESULT PASS"), ("end", r"P08 .* END run=")), timeout=600.0,
             after=lambda ctx: _p08_export(ctx, "p08-run3")),
        Step("H3.07", "Cold run", "manual",
             instruction="Unplug the USB cable, switch the badge off and on with the LiPo removed so it is "
                         "fully unpowered, plug the cable back in. When the screen shows COLD BOOT press A. Then "
                         "A and HOME as before. Answer done after END.",
             screen="COLD BOOT, then the run",
             expect=(("cold", r"P08 .* BEGIN run=\S+ power_on_run=1 "), ("result", r"P08 .* RESULT PASS"),
                     ("end", r"P08 .* END run=")), timeout=600.0,
             after=lambda ctx: _p08_export(ctx, "p08-run4"), gates=("P08 memory cold run",)),
        Step("H3.08", "Correlate the four runs", action=lambda ctx: _p08_correlate(ctx, ["p08-run1", "p08-run2",
                                                                                         "p08-run3", "p08-run4"]),
             gates=("P08 one timeline", "P08 radio gaps", "P08 memory")),
        Step("H3.09", "Back to stock and restore the LittleFS (bench restore)",
             action=lambda ctx: _p08_restore(ctx)),
    ],
    "H4": [
        Step("H4.01", "Flash the candidate", action=h4_flash_candidate,
             expect=(("private unmounted", r"unmounted|stock"),), timeout=30.0,
             gates=("U01 frozen shell on rp2", "S02 boot mount on stock LittleFS")),
        Step("H4.02", "Format settings volume from recovery", "manual",
             instruction="On the badge: in the launcher move to Storage and recovery (near the bottom) and press "
                         "A. Choose Format settings volume, press A, then press B three times to confirm. "
                         "Photograph the confirmation screen before the third press.",
             screen="Confirmation asking for three presses of B, then the volume formatted",
             expect=(("private formatted", r"format|mounted"),), timeout=20.0,
             gates=("S03 format private", "U01 confirmation"), photo=True),
        Step("H4.03", "Recovery gesture: C held at reset", "manual",
             instruction="Hold C, press and release RESET, keep holding C until the recovery screen shows.",
             screen="Recovery: 'C was held at start'",
             expect=(("gesture", _ZEN + r"recovery gesture \(C held\)"),), timeout=30.0,
             gates=("U01 GPIO 10 at reset", "U01 recovery"), photo=True),
        Step("H4.04", "Double-tap RESET into USB disk mode", "manual",
             instruction="Press RESET twice within one second.",
             screen="USB DISK MODE with the instructions; the host sees the public drive",
             after=h4_disk_check, timeout=30.0, gates=("S05 double-tap", "S05 eject status", "S05 desktop mount"), photo=True),
        Step("H4.05", "HOME + RESET still reaches the boot ROM", "manual",
             instruction="Hold HOME (BOOT), press and release RESET, release HOME. Answer done when the screen "
                         "is dark, then press RESET once more to boot the candidate.",
             screen="Dark screen; the host sees the RP2350 drive",
             after=lambda ctx: _boot_rom_seen(), gates=("S05 BOOTSEL",)),
    ],
    "H5": [
        Step("H5.01", "Install clock and minutely over USB, eject", action=h5_install,
             expect=(("two packages", _ZEN + r"launcher: \d+ packages"),), timeout=30.0,
             gates=("U04 real USB copy", "S05 copy and eject", "U01 disk screen")),
        Step("H5.02", "Boot apps: clock and minutely", "manual",
             instruction="In the launcher open Boot apps (A). Choose clock as the foreground and minutely as the "
                         "worker, and save. Go back to the launcher.",
             screen="Boot apps with FG clock and WK minutely",
             expect=(("saved pair", _ZEN + r"defaults foreground='clock' worker='minutely'|boot selection"),),
             timeout=10.0, gates=("U03 boot selectors",), photo=True),
        Step("H5.03", "Reset: the defaults start", action=h5_reset,
             expect=(("boot log", _ZEN + r"boot selection foreground='clock' worker='minutely'"),
                     ("worker first", _ZEN + r"worker minutely spawned as instance \d+"),
                     ("foreground", _ZEN + r"foreground clock launched as instance \d+"),
                     ("join after fg", _ZEN + r"Wi-Fi join started")),
             timeout=30.0, gates=("U01 boot order", "U01 join after foreground", "S06 boot reader")),
        Step("H5.04", "The clock draws the time; the worker fetches", "manual",
             instruction="Watch the clock for 70 s. Note the time it shows against your phone's UTC time.",
             screen="HH:MM:SS advancing every second and the date",
             asks=("clock_offset_s",), timeout=5.0,
             after=lambda ctx: _dns_seen(ctx, "example.com"), gates=("U04 HTTPS with ca.der", "U03 RTC"), photo=True),
        Step("H5.05", "HOME opens the launcher with the clock held", "manual",
             instruction="Press HOME once.", screen="The launcher, worker minutely shown in its first line",
             expect=(("home hook", _ZEN + r"procman: Home gen=\d+"),), timeout=10.0,
             gates=("U02 Home", "U02 Home hook"), photo=True),
        Step("H5.06", "Processes stops the worker", "manual",
             instruction="Open Processes (A). Move to the worker slot (DOWN) and press B. Then go back with HOME.",
             screen="FG clock held, WK minutely running independent; after B the worker slot is free",
             expect=(("stop", _ZEN + r"stopping .*minutely"),), timeout=10.0,
             gates=("U02 Processes", "U02 stop times"), photo=True),
        Step("H5.07", "Files deletes the minutely package", "manual",
             instruction="Open Files (A), go to apps, then minutely. Press B and confirm the delete.",
             screen="A question first, then the launcher saying Deleted minutely",
             gates=("U03 delete", "U03 real-size delete"), photo=True),
        Step("H5.08", "Reset: the clock alone", action=h5_reset,
             expect=(("boot log", _ZEN + r"boot selection foreground='clock' worker=None"),
                     ("foreground", _ZEN + r"foreground clock launched")), timeout=30.0,
             gates=("U03 selection survives reset",)),
        Step("H5.09", "Break the clock with a half copy", action=h5_truncate_clock,
             expect=(("failure", _ZEN + r"foreground .*clock|clock.*(raised|failed)"),), timeout=30.0),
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
             gates=("U05 repair", "S05 repair")),
        Step("H5.13", "The repaired clock is the default", "manual",
             instruction="Read the screen.", screen="The clock, advancing every second",
             gates=("U05 integrated workflow",), photo=True),
    ],
    "H6": [
        Step("H6.01", "P08 repeat on the candidate", "manual",
             instruction="Follow docs/v1-bench.md 'Repeat P08 on the candidate'. The agent runs bench record and "
                         "install against the candidate's private volume and starts zeniba_p08.main() from the "
                         "REPL; press A and HOME when asked.",
             gates=("U05 P08 repeat", "U05 callback duration", "U05 radio gaps", "U05 memory peaks")),
        Step("H6.02", "S02 flash stalls from the candidate", "manual",
             instruction="The agent starts the fixture with --log-chunks and zeniba_s02.main() from the REPL.",
             gates=("U05 flash stalls", "S02 stalls")),
        Step("H6.03", "S01 IPC on the badge", "manual", instruction="docs/ipc.md on-device steps.",
             gates=("S01", "U02 queued IPC")),
        Step("H6.04", "Scan time with 5, 30 and 64 packages", "manual", instruction="docs/packages.md step 5.",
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
             instruction="LiPo unplugged, meter inline. Read the 60 s average current with: clock in front, "
                         "screen off, asleep, and the peak during a fetch.",
             asks=("awake_ma", "screen_off_ma", "asleep_ma", "fetch_peak_ma", "usb_v"),
             gates=("U04 current", "U05 power inputs")),
        Step("H7.06", "Wi-Fi leave and rejoin", "manual",
             instruction="The agent stops the hotspot for 60 s and starts it again. Watch the launcher's link "
                         "state.", asks=("rejoin_s",), gates=("U04 rejoin", "U01 join")),
    ],
    "H8": [
        Step("H8.01", "Power cut during selection saves", "manual",
             instruction="LiPo unplugged. The agent loops selection saves from the REPL; pull the cable 10 times "
                         "at random moments.", gates=("S03 power loss", "S06 power loss")),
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
             instruction="Charge fully, unplug USB, boot clock and minutely. The host pings the badge and logs DNS "
                         "queries until it stops answering.",
             asks=("hours", "requests", "late_requests"), gates=("U05 timed run",)),
    ],
    "H10": [
        Step("H10.01", "Flash stock firmware with its filesystem", action=h10_flash_stock),
        Step("H10.02", "Stock disk mode", "manual",
             instruction="Press RESET twice quickly to enter the stock USB disk mode.",
             screen="The stock disk-mode screen"),
        Step("H10.03", "Copy the TUFTY drive backup back", action=h10_restore_drive),
        Step("H10.04", "Stock launcher", "manual", instruction="Press RESET once if the badge did not restart.",
             screen="The stock Tufty launcher"),
    ],
}


# Small actions used above -----------------------------------------------


def _boot_rom_seen():
    drive = wait_boot_drive(5.0)
    if drive is None:
        raise StepError("no RP2350 drive after HOME + RESET")
    return {"boot_rom_drive": drive.get("path")}


def _buttons_held(ctx):
    b = badge_ready(ctx)
    out = b.run("from machine import Pin\nprint([Pin.board.BUTTON_A.value(), Pin.board.BUTTON_HOME.value()])")
    if "[0, 1]" not in out:
        raise StepError("expected [0, 1] with A held, got %s" % out.strip())
    return {"buttons": out.strip()}


def _boardtest_time(ctx):
    b = ctx.badge()
    if not b.wait_connected(20.0):
        raise StepError("no serial port after flashing the board test")
    b.write(time.strftime("time %Y-%m-%d %H:%M:%S\r", time.gmtime()).encode())


def _p08_soft_start(ctx):
    b = ctx.badge()
    if not b.wait_connected(20.0):
        raise StepError("no serial port")
    b.write(b"\x03")
    time.sleep(0.3)
    b.write(b"\x04")


def _p08_export(ctx, name):
    """Writes the run's P08 lines, from its step mark on, to a capture file
    the correlator and bench restore read."""
    state = ctx.session.get_state()
    off = state.get("pending", {}).get("offset") or 0
    lines = [ln.text for ln in ctx.badge().lines_since(off)]
    p = ctx.path / (name + ".log")
    p.write_text("\n".join(lines) + "\n")
    return {"capture": p.name, "lines": len(lines)}


def _p08_correlate(ctx, runs):
    out = {}
    log = ctx.path / "fixture-good.jsonl"
    for r in runs:
        cap = ctx.path / (r + ".log")
        merged = ctx.path / (r + "-merged.txt")
        res = ctx.run(["python3", "experiment/lifecycle/correlate.py", "--badge", str(cap), "--fixture", str(log),
                       "--out", str(merged)], check=False)
        out[r] = "CORRELATE PASS" in res
    if not all(out.values()):
        raise StepError("correlation failed: %r" % out)
    return {"correlate": out}


def _p08_restore(ctx):
    r = flash(ctx, "stock")
    caps = sorted(str(p) for p in ctx.path.glob("p08-run*.log"))
    out = bench_sh(ctx, "restore", *caps)
    if "restore verified" not in out:
        raise StepError("bench restore did not verify")
    r["restore"] = "verified"
    return r


def _dns_seen(ctx, name):
    """Counts the hotspot dnsmasq's log lines for `name` since the step
    began, from the journal."""
    state = ctx.session.get_state()
    since = state.get("pending", {}).get("started") or (time.time() - 120)
    p = subprocess.run(["journalctl", "--since", "@%d" % int(since, photo=True), "-o", "cat", "--no-pager", "-g",
                        "query\\[A\\] " + name.replace(".", "\\.")], capture_output=True, text=True)
    n = len([x for x in p.stdout.splitlines() if name in x])
    if n == 0:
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
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import time
from pathlib import Path

# The serial port of any Raspberry Pi RP2350 USB device in CDC mode: stock
# MicroPython, the ZenibaOS images and the board test all use VID 2e8a.
DEFAULT_SERIAL_GLOB = "/dev/serial/by-id/usb-*-if00"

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
                  "608c9f1802d48602e79f89ded791aae4b9502dd3b17959ffbc1af4cc957ab138"),
    "p08": ("tufty2350-p08-lifecycle", "zenibaos-p08-lifecycle.uf2",
            "1a85531d21455f3eaaac845a2d8d22a38a8716f6c060b94013aad91ca59acf66"),
    "boardtest": ("tufty2350-boardtest", "zenibaos-boardtest.uf2",
                  "c9858f2f07999ed731990ce5abb443db5ef5d671de595d7039faa5d9fdd91e91"),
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
    """The step failed; the message says why."""


class NeedOperator(Exception):
    """An auto step needs a person before its action can run again."""

    def __init__(self, instruction, screen=""):
        super().__init__(instruction)
        self.instruction = instruction
        self.screen = screen


class Step:
    def __init__(self, id, title, kind="auto", *, action=None, after=None, instruction="", screen="",
                 expect=(), timeout=10.0, gates=(), asks=(), photo=False):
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
    """The hotspot's SSID and passphrase, generated once and kept in BENCH."""
    p = bench_file(ctx, "hotspot.json")
    if not p.exists():
        cfg = {"ssid": "zeniba-bench-" + secrets.token_hex(2), "key": secrets.token_urlsafe(18)}
        write_private(p, json.dumps(cfg))
        write_private(bench_file(ctx, "redact.txt"), cfg["ssid"] + "\n" + cfg["key"] + "\n")
    return json.loads(p.read_text())


def snapshot(ctx, name):
    """One webcam frame of the badge and the meter, attached to the session.
    Returns the attachment record, or None without a camera."""
    if not os.path.exists(CAMERA) or shutil.which("ffmpeg") is None:
        return None
    tmp = ctx.path / ("%s.jpg" % name)
    p = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "v4l2", "-input_format", "mjpeg", "-video_size",
                        "1920x1080", "-i", CAMERA, "-vf", "select=gte(n\\,20)", "-frames:v", "1", "-y", str(tmp)],
                       capture_output=True, text=True, timeout=30)
    if p.returncode != 0 or not tmp.exists():
        return None
    a = ctx.session.attach(str(tmp), tmp.name)
    tmp.unlink()
    return a


# Badge helpers ----------------------------------------------------------


def devices():
    import devices as d

    return d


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
    drive = d.find_boot_drive(d.lsblk())
    how = "already in the boot ROM"
    if drive is None and ctx.mux_running() and ctx.badge().connected():
        b = ctx.badge()
        if b.interrupt(timeout=3.0):
            b.bootloader()
            how = "machine.bootloader()"
            drive = wait_boot_drive(15.0)
    if drive is None:
        raise NeedOperator("Hold HOME (BOOT), press and release RESET, then release HOME.",
                           "The screen goes dark; the host sees an RP2350 drive")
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
    d = devices()
    d.unmount(vol["path"])
    d.eject(vol["path"])
    b = ctx.badge()
    if not b.wait_connected(30.0):
        raise StepError("the badge did not come back on serial after the eject")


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


def reset_via_repl(ctx):
    b = badge_ready(ctx)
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
    shutil.copyfile(ca, bench_file(ctx, "zeniba-ca.der"))
    os.chmod(bench_file(ctx, "zeniba-ca.der"), 0o600)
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
                 "ipv6.method", "disabled", "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", hs["key"]])
    ctx.run(["nmcli", "connection", "up", HOTSPOT_CON], timeout=60)
    addrs = dns_query(HOTSPOT_ADDR, FIXTURE_HOST)
    if HOTSPOT_ADDR not in addrs:
        raise StepError("the hotspot's DNS answers %r for %s" % (addrs, FIXTURE_HOST))
    ex = dns_query(HOTSPOT_ADDR, "example.com")
    if not ex:
        raise StepError("the hotspot's DNS does not resolve example.com")
    return {"hotspot": HOTSPOT_CON, "addr": HOTSPOT_ADDR, "fixture_dns": addrs, "example_dns": ex}


def fixture_start(ctx, variant="good", log_chunks=False):
    pidf = ctx.path / ("fixture-%s.pid" % variant)
    if pidf.exists():
        try:
            os.kill(int(pidf.read_text()), 0)
            return
        except (OSError, ValueError):
            pass
    log = ctx.path / ("fixture-%s.jsonl" % variant)
    argv = ["python3", str(ctx.repo / "tools/paced-fixture/fixture.py"), "serve", "--variant", variant,
            "--port", str(FIXTURE_PORT), "--log", str(log)]
    if log_chunks:
        argv.append("--log-chunks")
    out = open(ctx.path / ("fixture-%s.out" % variant), "ab")
    p = subprocess.Popen(argv, cwd=str(ctx.repo), stdout=out, stderr=out, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    pidf.write_text("%d\n" % p.pid)
    time.sleep(1.0)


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
    if dst.exists():
        raise StepError("%s exists; the drive backup runs once" % dst)
    digests = d.copy_tree(mnt, str(dst))
    write_private(bench_file(ctx, "tufty-drive.sha256"),
                  "".join("%s  %s\n" % (v, k) for k, v in sorted(digests.items())))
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
        dev = ctx.badge().status().get("path")
        hwbench.mux_stop(ctx.session)
        time.sleep(0.5)
    env = dict(os.environ, BENCH=str(ctx.need_bench()), DEV=dev or os.environ.get("DEV", ""))
    try:
        p = subprocess.run(["bash", str(ctx.repo / "experiment/lifecycle/bench.sh"), *args], cwd=str(ctx.repo),
                           env=env, capture_output=True, text=True, timeout=1800)
    finally:
        if was:
            hwbench.mux_start(ctx.session, ctx.session.info.get("mux_device") or DEFAULT_SERIAL_GLOB)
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
    out = b.run(code, timeout=60)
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
    want = {}
    for line in bench_file(ctx, "tufty-drive.sha256").read_text().splitlines():
        digest, _, name = line.partition("  ")
        want[name] = digest
    got = d.tree_digests(mnt)
    missing = sorted(set(want) - set(got))
    changed = sorted(k for k in set(want) & set(got) if want[k] != got[k])
    eject(ctx, vol)
    if missing or changed:
        raise StepError("drive differs from the H1 backup: missing %s, changed %s" % (missing[:5], changed[:5]))
    return {"files_checked": len(want), "size_bytes": vol.get("size")}


# H5 · Wearer workflow ---------------------------------------------------


def h5_install(ctx):
    vol, mnt = enter_disk_mode(ctx)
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
    return {"copied": sorted(digests), "verified_on_badge": len(digests) - 1}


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
    reset_via_repl(ctx)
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
    want = {}
    for line in bench_file(ctx, "tufty-drive.sha256").read_text().splitlines():
        digest, _, name = line.partition("  ")
        want[name] = digest
    bad = sorted(k for k in want if got.get(k) != want[k])
    d.unmount(vol["path"])
    d.eject(vol["path"])
    if bad:
        raise StepError("restored drive differs: %s" % bad[:5])
    return {"files_restored": len(want)}


# The phases -------------------------------------------------------------

_ZEN = "^ZenibaOS: "
_BY_AGENT = ("Not scripted yet: the agent driving the bench runs this step by hand from the plan and "
             "records the result with done or skip.")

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
             instruction="Hold A and keep holding it until the step is recorded; answer done while holding.",
             screen="Any", after=lambda ctx: _buttons_held(ctx), gates=("P02 buttons",)),
    ],
    "H2": [
        Step("H2.01", "Flash the board test image", action=lambda ctx: flash(ctx, "boardtest"),
             expect=(("boot report", r"\[boot\]"), ("psram", r"\[psram\] available=1 size=8388608"),
                     ("clock", r"\[clock\] sys_hz=250000000"), ("claims", r"\[claims\]")),
             timeout=20.0, gates=("P02 PSRAM", "P02 clock", "P02 claims")),
        Step("H2.02", "Set the board test clock", action=lambda ctx: _boardtest_time(ctx),
             expect=(("rtc set", r"\[console\] rtc set status=ok"),), gates=("P02 RTC set",)),
        Step("H2.03", "Screen, doubling and RTC drawn", "manual",
             instruction="Photograph the screen. Check: ZENIBA BOARD TEST, date, large time advancing each "
                         "second in white with RTC OK, six button boxes, square 2x2 pixels, no tearing.",
             screen="ZENIBA BOARD TEST with the time advancing", gates=("P02 display", "P02 RTC drawn"), photo=True),
        Step("H2.04", "Buttons during transfers", "manual",
             instruction="Press each of A, B, C, UP, DOWN and HOME several times, short and long. Then tap "
                         "each as briefly as you can, five times each. Keep going for at least 60 s in total.",
             screen="A box turns green while its button is held",
             expect=(("streaming press", r"context=streaming during_transfer=1"),
                     ("10 s report", r"\[input\].*latency_us_max"), ("display report", r"\[display\].*frame_us_min"),
                     ("memory", r"\[sram\].*stack_status=ok")),
             timeout=70.0, gates=("P02 buttons during transfer", "P02 latency", "P02 frame timing", "P02 TE",
                                 "P02 memory")),
        Step("H2.05", "Button-to-pixel on the board test", "measure",
             instruction="Film 10 presses of A at 240 fps or faster, finger and screen in frame. Count frames "
                         "from first contact to the box turning green. Record min/median/max in ms.",
             asks=("b2p_min_ms", "b2p_median_ms", "b2p_max_ms", "fps"), gates=("U05 button-to-pixel",)),
    ],
    "H3": [
        Step("H3.01", "Install the P08 provisioning on stock firmware (bench install)",
             action=lambda ctx: {"bench": bench_sh(ctx, "install").splitlines()[-1]}),
        Step("H3.02", "Fixture serving with its own log for P08", action=lambda ctx: fixture_start(ctx)),
        Step("H3.03", "Flash the P08 image", action=lambda ctx: flash(ctx, "p08")),
        Step("H3.04", "Soft run 1", "manual", action=lambda ctx: _p08_soft_start(ctx),
             instruction="Watch the badge. When the screen shows PRESS A, press A once. When the log asks for "
                         "HOME (about 12 s of a frozen screen during `long`), press HOME once. Film the replace "
                         "part. Answer done after the badge prints END.",
             screen="CLOCK, then PRESS A while the download pauses, then the clock again",
             expect=(("result", r"P08 .* RESULT PASS"), ("end", r"P08 .* END run=")), timeout=600.0,
             after=lambda ctx: _p08_export(ctx, "p08-run1"), gates=("P08 replace", "P08 controls")),
        Step("H3.05", "Soft run 2", "manual", action=lambda ctx: _p08_soft_start(ctx),
             instruction="As run 1: A at PRESS A, HOME when asked. Answer done after END.",
             expect=(("result", r"P08 .* RESULT PASS"), ("end", r"P08 .* END run=")), timeout=600.0,
             after=lambda ctx: _p08_export(ctx, "p08-run2")),
        Step("H3.06", "Soft run 3", "manual", action=lambda ctx: _p08_soft_start(ctx),
             instruction="As run 1: A at PRESS A, HOME when asked. Answer done after END.",
             expect=(("result", r"P08 .* RESULT PASS"), ("end", r"P08 .* END run=")), timeout=600.0,
             after=lambda ctx: _p08_export(ctx, "p08-run3")),
        Step("H3.07", "Cold run", "manual",
             instruction="Unplug the USB cable, switch the badge off and on with the LiPo removed so it is "
                         "fully unpowered, plug the cable back in. When the screen shows COLD BOOT press A. Then "
                         "A and HOME as before. Answer done after END.",
             screen="COLD BOOT, then the run",
             expect=(("cold", r"P08 .* BEGIN run=\S+ power_on_run=1 "), ("result", r"P08 .* RESULT PASS"),
                     ("end", r"P08 .* END run=")), timeout=600.0,
             after=lambda ctx: _p08_export(ctx, "p08-run4"), gates=("P08 memory cold run",)),
        Step("H3.08", "Correlate the four runs", action=lambda ctx: _p08_correlate(ctx, ["p08-run1", "p08-run2",
                                                                                         "p08-run3", "p08-run4"]),
             gates=("P08 one timeline", "P08 radio gaps", "P08 memory")),
        Step("H3.09", "Back to stock and restore the LittleFS (bench restore)",
             action=lambda ctx: _p08_restore(ctx)),
    ],
    "H4": [
        Step("H4.01", "Flash the candidate", action=h4_flash_candidate,
             expect=(("private unmounted", r"unmounted|stock"),), timeout=30.0,
             gates=("U01 frozen shell on rp2", "S02 boot mount on stock LittleFS")),
        Step("H4.02", "Format settings volume from recovery", "manual",
             instruction="On the badge: in the launcher move to Storage and recovery (near the bottom) and press "
                         "A. Choose Format settings volume, press A, then press B three times to confirm. "
                         "Photograph the confirmation screen before the third press.",
             screen="Confirmation asking for three presses of B, then the volume formatted",
             expect=(("private formatted", r"format|mounted"),), timeout=20.0,
             gates=("S03 format private", "U01 confirmation"), photo=True),
        Step("H4.03", "Recovery gesture: C held at reset", "manual",
             instruction="Hold C, press and release RESET, keep holding C until the recovery screen shows.",
             screen="Recovery: 'C was held at start'",
             expect=(("gesture", _ZEN + r"recovery gesture \(C held\)"),), timeout=30.0,
             gates=("U01 GPIO 10 at reset", "U01 recovery"), photo=True),
        Step("H4.04", "Double-tap RESET into USB disk mode", "manual",
             instruction="Press RESET twice within one second.",
             screen="USB DISK MODE with the instructions; the host sees the public drive",
             after=h4_disk_check, timeout=30.0, gates=("S05 double-tap", "S05 eject status", "S05 desktop mount"), photo=True),
        Step("H4.05", "HOME + RESET still reaches the boot ROM", "manual",
             instruction="Hold HOME (BOOT), press and release RESET, release HOME. Answer done when the screen "
                         "is dark, then press RESET once more to boot the candidate.",
             screen="Dark screen; the host sees the RP2350 drive",
             after=lambda ctx: _boot_rom_seen(), gates=("S05 BOOTSEL",)),
    ],
    "H5": [
        Step("H5.01", "Install clock and minutely over USB, eject", action=h5_install,
             expect=(("two packages", _ZEN + r"launcher: \d+ packages"),), timeout=30.0,
             gates=("U04 real USB copy", "S05 copy and eject", "U01 disk screen")),
        Step("H5.02", "Boot apps: clock and minutely", "manual",
             instruction="In the launcher open Boot apps (A). Choose clock as the foreground and minutely as the "
                         "worker, and save. Go back to the launcher.",
             screen="Boot apps with FG clock and WK minutely",
             expect=(("saved pair", _ZEN + r"defaults foreground='clock' worker='minutely'|boot selection"),),
             timeout=10.0, gates=("U03 boot selectors",), photo=True),
        Step("H5.03", "Reset: the defaults start", action=h5_reset,
             expect=(("boot log", _ZEN + r"boot selection foreground='clock' worker='minutely'"),
                     ("worker first", _ZEN + r"worker minutely spawned as instance \d+"),
                     ("foreground", _ZEN + r"foreground clock launched as instance \d+"),
                     ("join after fg", _ZEN + r"Wi-Fi join started")),
             timeout=30.0, gates=("U01 boot order", "U01 join after foreground", "S06 boot reader")),
        Step("H5.04", "The clock draws the time; the worker fetches", "manual",
             instruction="Watch the clock for 70 s. Note the time it shows against your phone's UTC time.",
             screen="HH:MM:SS advancing every second and the date",
             asks=("clock_offset_s",), timeout=5.0,
             after=lambda ctx: _dns_seen(ctx, "example.com"), gates=("U04 HTTPS with ca.der", "U03 RTC"), photo=True),
        Step("H5.05", "HOME opens the launcher with the clock held", "manual",
             instruction="Press HOME once.", screen="The launcher, worker minutely shown in its first line",
             expect=(("home hook", _ZEN + r"procman: Home gen=\d+"),), timeout=10.0,
             gates=("U02 Home", "U02 Home hook"), photo=True),
        Step("H5.06", "Processes stops the worker", "manual",
             instruction="Open Processes (A). Move to the worker slot (DOWN) and press B. Then go back with HOME.",
             screen="FG clock held, WK minutely running independent; after B the worker slot is free",
             expect=(("stop", _ZEN + r"stopping .*minutely"),), timeout=10.0,
             gates=("U02 Processes", "U02 stop times"), photo=True),
        Step("H5.07", "Files deletes the minutely package", "manual",
             instruction="Open Files (A), go to apps, then minutely. Press B and confirm the delete.",
             screen="A question first, then the launcher saying Deleted minutely",
             gates=("U03 delete", "U03 real-size delete"), photo=True),
        Step("H5.08", "Reset: the clock alone", action=h5_reset,
             expect=(("boot log", _ZEN + r"boot selection foreground='clock' worker=None"),
                     ("foreground", _ZEN + r"foreground clock launched")), timeout=30.0,
             gates=("U03 selection survives reset",)),
        Step("H5.09", "Break the clock with a half copy", action=h5_truncate_clock,
             expect=(("failure", _ZEN + r"foreground .*clock|clock.*(raised|failed)"),), timeout=30.0),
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
             gates=("U05 repair", "S05 repair")),
        Step("H5.13", "The repaired clock is the default", "manual",
             instruction="Read the screen.", screen="The clock, advancing every second",
             gates=("U05 integrated workflow",), photo=True),
    ],
    "H6": [
        Step("H6.01", "P08 repeat on the candidate", "manual",
             instruction="Follow docs/v1-bench.md 'Repeat P08 on the candidate'. The agent runs bench record and "
                         "install against the candidate's private volume and starts zeniba_p08.main() from the "
                         "REPL; press A and HOME when asked.",
             gates=("U05 P08 repeat", "U05 callback duration", "U05 radio gaps", "U05 memory peaks")),
        Step("H6.02", "S02 flash stalls from the candidate", "manual",
             instruction="The agent starts the fixture with --log-chunks and zeniba_s02.main() from the REPL.",
             gates=("U05 flash stalls", "S02 stalls")),
        Step("H6.03", "S01 IPC on the badge", "manual", instruction="docs/ipc.md on-device steps.",
             gates=("S01", "U02 queued IPC")),
        Step("H6.04", "Scan time with 5, 30 and 64 packages", "manual", instruction="docs/packages.md step 5.",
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
             instruction="LiPo unplugged, meter inline. Read the 60 s average current with: clock in front, "
                         "screen off, asleep, and the peak during a fetch.",
             asks=("awake_ma", "screen_off_ma", "asleep_ma", "fetch_peak_ma", "usb_v"),
             gates=("U04 current", "U05 power inputs")),
        Step("H7.06", "Wi-Fi leave and rejoin", "manual",
             instruction="The agent stops the hotspot for 60 s and starts it again. Watch the launcher's link "
                         "state.", asks=("rejoin_s",), gates=("U04 rejoin", "U01 join")),
    ],
    "H8": [
        Step("H8.01", "Power cut during selection saves", "manual",
             instruction="LiPo unplugged. The agent loops selection saves from the REPL; pull the cable 10 times "
                         "at random moments.", gates=("S03 power loss", "S06 power loss")),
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
             instruction="Charge fully, unplug USB, boot clock and minutely. The host pings the badge and logs DNS "
                         "queries until it stops answering.",
             asks=("hours", "requests", "late_requests"), gates=("U05 timed run",)),
    ],
    "H10": [
        Step("H10.01", "Flash stock firmware with its filesystem", action=h10_flash_stock),
        Step("H10.02", "Stock disk mode", "manual",
             instruction="Press RESET twice quickly to enter the stock USB disk mode.",
             screen="The stock disk-mode screen"),
        Step("H10.03", "Copy the TUFTY drive backup back", action=h10_restore_drive),
        Step("H10.04", "Stock launcher", "manual", instruction="Press RESET once if the badge did not restart.",
             screen="The stock Tufty launcher"),
    ],
}


# Small actions used above -----------------------------------------------


def _boot_rom_seen():
    drive = wait_boot_drive(5.0)
    if drive is None:
        raise StepError("no RP2350 drive after HOME + RESET")
    return {"boot_rom_drive": drive.get("path")}


def _buttons_held(ctx):
    b = badge_ready(ctx)
    out = b.run("from machine import Pin\nprint([Pin.board.BUTTON_A.value(), Pin.board.BUTTON_HOME.value()])")
    if "[0, 1]" not in out:
        raise StepError("expected [0, 1] with A held, got %s" % out.strip())
    return {"buttons": out.strip()}


def _boardtest_time(ctx):
    b = ctx.badge()
    if not b.wait_connected(20.0):
        raise StepError("no serial port after flashing the board test")
    b.write(time.strftime("time %Y-%m-%d %H:%M:%S\r", time.gmtime()).encode())


def _p08_soft_start(ctx):
    b = ctx.badge()
    if not b.wait_connected(20.0):
        raise StepError("no serial port")
    b.write(b"\x03")
    time.sleep(0.3)
    b.write(b"\x04")


def _p08_export(ctx, name):
    """Writes the run's P08 lines, from its step mark on, to a capture file
    the correlator and bench restore read."""
    state = ctx.session.get_state()
    off = state.get("pending", {}).get("offset") or 0
    lines = [ln.text for ln in ctx.badge().lines_since(off)]
    p = ctx.path / (name + ".log")
    p.write_text("\n".join(lines) + "\n")
    return {"capture": p.name, "lines": len(lines)}


def _p08_correlate(ctx, runs):
    out = {}
    log = ctx.path / "fixture-good.jsonl"
    for r in runs:
        cap = ctx.path / (r + ".log")
        merged = ctx.path / (r + "-merged.txt")
        res = ctx.run(["python3", "experiment/lifecycle/correlate.py", "--badge", str(cap), "--fixture", str(log),
                       "--out", str(merged)], check=False)
        out[r] = "CORRELATE PASS" in res
    if not all(out.values()):
        raise StepError("correlation failed: %r" % out)
    return {"correlate": out}


def _p08_restore(ctx):
    r = flash(ctx, "stock")
    caps = sorted(str(p) for p in ctx.path.glob("p08-run*.log"))
    out = bench_sh(ctx, "restore", *caps)
    if "restore verified" not in out:
        raise StepError("bench restore did not verify")
    r["restore"] = "verified"
    return r


def _dns_seen(ctx, name):
    """Counts the hotspot dnsmasq's log lines for `name` since the step
    began, from the journal."""
    state = ctx.session.get_state()
    since = state.get("pending", {}).get("started") or (time.time() - 120)
    p = subprocess.run(["journalctl", "--since", "@%d" % int(since), "-o", "cat", "--no-pager", "-g",
                        "query\\[A\\] " + name.replace(".", "\\.")], capture_output=True, text=True)
    n = len([x for x in p.stdout.splitlines() if name in x])
    if n == 0:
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
