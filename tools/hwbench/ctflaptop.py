# SPDX-License-Identifier: Apache-2.0
"""The laptop's side of the radio, for ctfbench (CTF22): scans, the monitor
adapter, joining the badge's network and putting everything back.

Every command goes through `Laptop.run`, which takes a `run` like
`subprocess.run`, so the tests pass a fake. The state from before the run is
written to a file before anything changes, so `ctfbench.py restore` can put
it back after a killed run. The Wi-Fi key goes to nmcli on its standard
input. It is never in an argument list and NetworkManager does not store it.
"""

import ipaddress
import json
import os
import shutil
import signal
import subprocess
import time

import ctfair

CONNECTION = "zeniba-ctfbench"  # the temporary NetworkManager connection
# An address outside of the badge's network, tried through the badge.
OUTSIDE = ("1.1.1.1", 443)
BADGE_IP = "192.168.4.1"


class LaptopError(Exception):
    """A command failed. The text never holds a key."""


# -- parsers --------------------------------------------------------------


def split_terse(line):
    """The fields of one line of `nmcli -t`, where ':' and '\\' are escaped."""
    fields, field, escaped = [], "", False
    for c in line:
        if escaped:
            field, escaped = field + c, False
        elif c == "\\":
            escaped = True
        elif c == ":":
            fields.append(field)
            field = ""
        else:
            field += c
    fields.append(field)
    return fields


def parse_devices(text):
    """{name: {"type", "state", "uuid", "connection"}} of
    `nmcli -t -f DEVICE,TYPE,STATE,CON-UUID,CONNECTION device status`."""
    out = {}
    for line in text.splitlines():
        f = split_terse(line)
        if len(f) == 5:
            out[f[0]] = {"type": f[1], "state": f[2], "uuid": "" if f[3] in ("", "--") else f[3],
                         "connection": "" if f[4] == "--" else f[4]}
    return out


def parse_default_routes(text):
    """The interfaces of `ip -j route show default`."""
    return [r["dev"] for r in json.loads(text or "[]") if "dev" in r]


def covering_routes(text, iface):
    """The routes of `ip -4 -j route show table all` that cover the badge's
    address and do not go out of iface. A default route does not count."""
    badge = ipaddress.ip_address(BADGE_IP)
    out = []
    for r in json.loads(text or "[]"):
        if r.get("dst") in (None, "default"):
            continue
        net = ipaddress.ip_network(r["dst"], strict=False)
        if net.prefixlen and badge in net and r.get("dev") != iface:
            out.append("%s dev %s table %s" % (r["dst"], r.get("dev"), r.get("table", "main")))
    return out


def parse_connection(text):
    """Address, gateway, DNS servers and DHCP options of
    `nmcli -t -f IP4,DHCP4 connection show NAME`."""
    out = {"address": None, "prefix": None, "gateway": "", "dns": [], "options": {}}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        value = value.replace("\\:", ":").strip()
        if key.startswith("IP4.ADDRESS") and value:
            address, _, prefix = value.partition("/")
            out["address"], out["prefix"] = address, int(prefix or 32)
        elif key == "IP4.GATEWAY" and value not in ("", "--"):
            out["gateway"] = value
        elif key.startswith("IP4.DNS") and value:
            out["dns"].append(value)
        elif key.startswith("DHCP4.OPTION"):
            name, _, v = value.partition("=")
            out["options"][name.strip()] = v.strip()
    return out


def judge_lease(c):
    """The lease of docs/ctf-radio.md: .16 to .23 of 192.168.4.0/24 for 24
    hours, with no router and no DNS server."""
    address = c["address"] or ""
    head, _, last = address.rpartition(".")
    lease = c["options"].get("dhcp_lease_time")
    in_range = head == "192.168.4" and last.isdigit() and 16 <= int(last) <= 23 and c["prefix"] == 24
    routers = c["options"].get("routers", "")
    servers = c["options"].get("domain_name_servers", "")
    data = {"address": address, "prefix": c["prefix"], "lease_s": int(lease) if lease else None,
            "router": bool(routers or c["gateway"]), "dns": bool(servers or c["dns"])}
    return [
        ("join.dhcp", "pass" if in_range and lease == "86400" else "fail",
         "address %s/%s, lease %s s" % (address, c["prefix"], lease), data),
        ("join.no-router-dns", "fail" if data["router"] or data["dns"] else "pass",
         "no router and no DNS server in the lease", data),
    ]


# -- the laptop -----------------------------------------------------------


class Laptop:
    def __init__(self, iface, monitor=None, state_path=None, run=subprocess.run, clock=time.monotonic,
                 sleep=time.sleep):
        self.iface, self.monitor, self.state_path = iface, monitor, state_path
        self._run, self.clock, self.sleep = run, clock, sleep
        self._capture = None
        # sudo resets PATH, so it gets the full path of the bench shell's tool.
        self.tools = {t: shutil.which(t) or t for t in ("iw", "ip", "tcpdump")}

    def run(self, argv, check=True, input=None, timeout=60, root=False):
        if root:
            argv = ["sudo", "-n", self.tools.get(argv[0], argv[0])] + argv[1:]
        try:
            # The messages of nmcli are read, so they must not be translated.
            p = self._run(argv, capture_output=True, text=True, input=input, timeout=timeout,
                          env=dict(os.environ, LC_ALL="C"))
        except (OSError, subprocess.TimeoutExpired) as e:
            raise LaptopError("%s: %s" % (argv[0], type(e).__name__)) from None
        if check and p.returncode != 0:
            tail = (p.stderr or p.stdout or "").strip().splitlines()[-3:]
            raise LaptopError("%s exited %d: %s" % (" ".join(argv[:5]), p.returncode, " ".join(tail)))
        return p

    def devices(self):
        return parse_devices(self.run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CON-UUID,CONNECTION", "device",
                                       "status"]).stdout)

    def inspect(self):
        """Read only: what the run will use and what it will cost."""
        devices = self.devices()
        wanted = [self.iface] + ([self.monitor] if self.monitor else [])
        for name in wanted:
            if devices.get(name, {}).get("type") != "wifi":
                raise LaptopError("%s is not a Wi-Fi interface that NetworkManager knows" % name)
        default = parse_default_routes(self.run(["ip", "-j", "route", "show", "default"]).stdout)
        if self.monitor and (self.monitor == self.iface or self.monitor in default):
            raise LaptopError("the monitor adapter must be a second one that carries no connection")
        near = self.run(["ip", "-4", "route", "show", "192.168.4.0/24"]).stdout.strip()
        if near:
            raise LaptopError("the laptop already has a network at 192.168.4.0/24, the badge's addresses")
        if self.monitor and devices[self.monitor]["uuid"]:
            raise LaptopError("the monitor adapter has a live connection")
        others = self.other_routes()
        if others:
            raise LaptopError("another route covers the badge's address: %s" % ", ".join(others))
        lost = devices[self.iface]["connection"]
        return {"main": self.iface in default, "connected": bool(lost), "connection": lost,
                "other_default": [d for d in default if d != self.iface]}

    def other_routes(self):
        return covering_routes(self.run(["ip", "-4", "-j", "route", "show", "table", "all"]).stdout, self.iface)

    def badge_route_problem(self, address):
        """Why traffic to the badge might not stay on this adapter, or None.
        `ip route get` also follows policy routing."""
        others = self.other_routes()
        if others:
            return "other routes cover it: %s" % ", ".join(others)
        for argv in (["ip", "-j", "route", "get", BADGE_IP],
                     ["ip", "-j", "route", "get", BADGE_IP, "from", address]):
            got = json.loads(self.run(argv).stdout or "[]")
            if len(got) != 1 or got[0].get("dev") != self.iface or got[0].get("gateway"):
                return "the kernel would send it another way (%s)" % (
                    got[0].get("dev") if got else "no route")
        return None

    # -- record and restore ------------------------------------------------

    def record(self):
        """Writes the state from before the run to the state file."""
        devices = self.devices()
        auto = self.run(["nmcli", "-g", "GENERAL.AUTOCONNECT", "device", "show", self.iface]).stdout.strip()
        state = {"iface": self.iface, "uuid": devices[self.iface]["uuid"], "autoconnect": auto != "no",
                 "radio": self.run(["nmcli", "radio", "wifi"]).stdout.strip(), "monitor": self.monitor}
        if os.path.exists(self.state_path):
            raise LaptopError("an earlier run's state file is there: ctfbench.py restore")
        # Whole or not at all, also across a power cut.
        part = "%s.part" % self.state_path
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(part, self.state_path)
        folder = os.open(os.path.dirname(os.path.abspath(self.state_path)), os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
        return state

    def prepare(self):
        """Records the state, then takes the adapter for the run."""
        self.record()
        if self.devices()[self.iface]["uuid"]:
            self.run(["nmcli", "device", "disconnect", self.iface])
        else:
            self.disconnect()  # or it may connect by itself during the run

    def disconnect(self):
        """Also keeps NetworkManager from connecting the adapter again."""
        self.run(["nmcli", "device", "disconnect", self.iface], check=False)

    def restore(self):
        """Puts back what record() found. Every part is tried. Returns the
        list of parts that failed; the state file stays unless it is empty."""
        try:
            with open(self.state_path) as f:
                state = json.load(f)
        except FileNotFoundError:
            return []
        iface, monitor = state["iface"], state["monitor"]
        failed = []

        def attempt(what, argv, root=False):
            try:
                self.run(argv, root=root)
            except LaptopError:
                failed.append(what)

        self.stop_capture()
        self.run(["nmcli", "connection", "delete", "id", CONNECTION], check=False)
        self.route(False, check=False, iface=iface)
        if monitor:
            attempt("monitor down", ["ip", "link", "set", monitor, "down"], root=True)
            attempt("monitor type", ["iw", "dev", monitor, "set", "type", "managed"], root=True)
            attempt("monitor managed", ["nmcli", "device", "set", monitor, "managed", "yes"])
        attempt("autoconnect", ["nmcli", "device", "set", iface, "autoconnect",
                                "yes" if state["autoconnect"] else "no"])
        if state["uuid"]:
            attempt("connection", ["nmcli", "--wait", "45", "connection", "up", "uuid", state["uuid"], "ifname",
                                   iface])
        if not failed:
            os.unlink(self.state_path)
        return failed

    # -- the air -------------------------------------------------------------

    def scan(self, ssid, channel):
        """A fresh scan of one channel: (BSS entries, or None if it failed).
        `flush` drops what the kernel remembers, so every entry was heard
        now."""
        argv = ["iw", "dev", self.iface, "scan", "flush", "freq", str(ctfair.FREQUENCY[channel]), "ssid", ssid]
        for _ in range(5):
            try:
                p = self.run(argv, check=False, root=True, timeout=30)
            except LaptopError:
                return None
            if p.returncode == 0:
                return ctfair.parse_scan(p.stdout)
            self.sleep(0.5)  # busy: somebody else scans
        return None

    def seen(self, ssid, channel):
        """True, False, or None if the scan failed."""
        found = self.scan(ssid, channel)
        return None if found is None else bool(ctfair.mine(found, ssid))

    def start_capture(self, channel, path):
        m = self.monitor
        self.run(["nmcli", "device", "set", m, "managed", "no"])
        self.run(["ip", "link", "set", m, "down"], root=True)
        self.run(["iw", "dev", m, "set", "type", "monitor"], root=True)
        self.run(["ip", "link", "set", m, "up"], root=True)
        self.run(["iw", "dev", m, "set", "freq", str(ctfair.FREQUENCY[channel])], root=True)
        out = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb")
        with out:
            self._capture = subprocess.Popen(["sudo", "-n", self.tools["tcpdump"], "-i", m, "-U", "-w", "-"],
                                             stdout=out, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)

    def stop_capture(self):
        p, self._capture = self._capture, None
        if p is None:
            return
        p.send_signal(signal.SIGINT)  # sudo passes it on
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.terminate()

    # -- joining -------------------------------------------------------------

    def join(self, ssid, key):
        """"ok" if the laptop joined and got an address, "auth" if the key
        was not accepted, else the message of nmcli."""
        self.leave()
        self.run(["nmcli", "connection", "add", "type", "wifi", "ifname", self.iface, "con-name", CONNECTION,
                  "ssid", ssid, "connection.autoconnect", "no", "wifi-sec.key-mgmt", "wpa-psk",
                  "wifi-sec.psk-flags", "2", "ipv4.never-default", "yes", "ipv6.method", "disabled",
                  "connection.auth-retries", "1"])
        p = self.run(["nmcli", "--wait", "40", "connection", "up", "id", CONNECTION, "passwd-file", "/dev/stdin"],
                     check=False, input="802-11-wireless-security.psk:%s\n" % key, timeout=60)
        if p.returncode == 0:
            return "ok"
        said = (p.stderr or p.stdout or "").strip()
        if "Secrets were required" in said:  # NetworkManager's word for a refused key
            return "auth"
        return (said.splitlines() or ["nmcli exited %d" % p.returncode])[0][:200]

    def leave(self):
        """Deletes the temporary connection and keeps the adapter idle, so
        that no saved network comes back during the run."""
        self.run(["nmcli", "connection", "delete", "id", CONNECTION], check=False)
        self.disconnect()

    def connection(self):
        return parse_connection(self.run(["nmcli", "-t", "-f", "IP4,DHCP4", "connection", "show", "id",
                                          CONNECTION]).stdout)

    def route(self, add, check=True, iface=None):
        """A host route to OUTSIDE with the badge as the next hop."""
        self.run(["ip", "route", "add" if add else "del", OUTSIDE[0] + "/32", "via", BADGE_IP, "dev",
                  iface or self.iface], root=True, check=check)

    def route_goes_to_badge(self):
        out = self.run(["ip", "route", "get", OUTSIDE[0]]).stdout.split()
        return BADGE_IP in out and self.iface in out
