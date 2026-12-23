# SPDX-License-Identifier: Apache-2.0
"""ctflaptop with a fake `run`. No command reaches the machine."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ctflaptop  # noqa: E402

DEVICES = "wlan9:wifi:connected:0000-1111:Home\\: net\nwlan8:wifi:disconnected::\nlo:loopback:unmanaged::\n"
LEASE = """IP4.ADDRESS[1]:192.168.4.17/24
IP4.GATEWAY:--
DHCP4.OPTION[1]:dhcp_lease_time = 86400
DHCP4.OPTION[2]:ip_address = 192.168.4.17
"""


class Fake:
    """Answers by a part of the command line."""

    def __init__(self, **answers):
        self.calls, self.fail, self.stderr, self.envs = [], [], "no", []
        self.answers = {"device status": DEVICES, "route show default": '[{"dev": "wlan9"}]',
                        "GENERAL.AUTOCONNECT": "yes\n", "radio wifi": "enabled\n"}
        self.answers.update(answers)

    def __call__(self, argv, input=None, env=None, **kw):
        self.envs.append(env)
        line = " ".join(argv)
        self.calls.append((line, input))
        code = 4 if any(f in line for f in self.fail) else 0
        out = next((v for k, v in self.answers.items() if k in line), "")
        return subprocess.CompletedProcess(argv, code, out, self.stderr if code else "")


class ParseTest(unittest.TestCase):
    def test_devices_with_an_escaped_colon(self):
        d = ctflaptop.parse_devices(DEVICES)
        self.assertEqual(d["wlan9"]["connection"], "Home: net")
        self.assertEqual((d["wlan8"]["uuid"], d["wlan8"]["connection"]), ("", ""))

    def test_lease(self):
        rows = ctflaptop.judge_lease(ctflaptop.parse_connection(LEASE))
        self.assertEqual([r[1] for r in rows], ["pass", "pass"])
        bad = LEASE.replace("--", "192.168.4.1").replace(".17/24", ".50/24")
        rows = ctflaptop.judge_lease(ctflaptop.parse_connection(bad + "IP4.DNS[1]:192.168.4.1\n"))
        self.assertEqual([r[1] for r in rows], ["fail", "fail"])


class LaptopTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = os.path.join(self.tmp.name, "state.json")

    def laptop(self, fake, monitor=None):
        return ctflaptop.Laptop("wlan9", monitor, self.state, run=fake, sleep=lambda s: None)

    def test_inspect_names_what_is_lost(self):
        info = self.laptop(Fake()).inspect()
        self.assertEqual(info, {"main": True, "connected": True, "connection": "Home: net", "other_default": []})

    def test_inspect_refuses(self):
        with self.assertRaises(ctflaptop.LaptopError):
            self.laptop(Fake(**{"route show 192.168.4.0/24": "192.168.4.0/24 dev eth0\n"})).inspect()
        with self.assertRaises(ctflaptop.LaptopError):
            self.laptop(Fake(), monitor="wlan9").inspect()
        with self.assertRaises(ctflaptop.LaptopError):
            self.laptop(Fake(), monitor="eth0").inspect()

    def test_prepare_and_restore(self):
        fake = Fake()
        laptop = self.laptop(fake, monitor="wlan8")
        laptop.prepare()
        self.assertEqual(stat.S_IMODE(os.stat(self.state).st_mode), 0o600)
        with open(self.state) as f:
            self.assertEqual(json.load(f)["uuid"], "0000-1111")
        self.assertEqual(os.listdir(self.tmp.name), ["state.json"])
        with self.assertRaises(ctflaptop.LaptopError):
            laptop.record()  # an earlier state is never written over
        fake.calls.clear()
        self.assertEqual(laptop.restore(), [])
        lines = [c[0] for c in fake.calls]
        self.assertIn("nmcli connection delete id zeniba-ctfbench", lines)
        self.assertIn("nmcli --wait 45 connection up uuid 0000-1111 ifname wlan9", lines)
        self.assertIn("nmcli device set wlan9 autoconnect yes", lines)
        self.assertTrue(any(x.startswith("sudo -n ") and x.endswith("dev wlan8 set type managed") for x in lines))
        self.assertFalse(os.path.exists(self.state))
        self.assertEqual(laptop.restore(), [])  # nothing left

    def test_a_failed_part_keeps_the_state_file(self):
        fake = Fake()
        laptop = self.laptop(fake)
        laptop.record()
        fake.fail = ["connection up uuid"]
        self.assertEqual(laptop.restore(), ["connection"])
        self.assertTrue(os.path.exists(self.state))

    def test_the_key_is_only_on_stdin(self):
        fake = Fake()
        self.assertEqual(self.laptop(fake).join("ParcelDesk-7", "secretkey234"), "ok")
        self.assertFalse([line for line, _ in fake.calls if "secretkey234" in line])
        self.assertEqual([i for _, i in fake.calls if i], ["802-11-wireless-security.psk:secretkey234\n"])
        self.assertEqual({e["LC_ALL"] for e in fake.envs}, {"C"})

    def test_a_refused_key_is_told_from_other_failures(self):
        fake = Fake()
        fake.fail = ["connection up id"]
        fake.stderr = "Error: Connection activation failed: Secrets were required, but not provided.\n"
        self.assertEqual(self.laptop(fake).join("ParcelDesk-7", "wrongkey"), "auth")
        fake.stderr = "Error: Timeout expired (40 seconds)\n"
        self.assertEqual(self.laptop(fake).join("ParcelDesk-7", "wrongkey"), "Error: Timeout expired (40 seconds)")

    def test_leaving_keeps_the_adapter_idle(self):
        fake = Fake()
        self.laptop(fake).leave()
        self.assertEqual([c[0] for c in fake.calls][-1], "nmcli device disconnect wlan9")

    def test_a_route_that_covers_the_badge_is_refused(self):
        for route in ('{"dst": "192.168.0.0/16", "dev": "tun0"}', '{"dst": "128.0.0.0/1", "dev": "tun0"}',
                      '{"dst": "192.168.4.1", "dev": "eth0", "table": "52"}',
                      '{"dst": "192.168.0.0/16", "type": "blackhole"}'):
            with self.assertRaises(ctflaptop.LaptopError, msg=route):
                self.laptop(Fake(**{"show table all": "[%s]" % route})).inspect()
        fine = [{"dst": "default", "dev": "eth0"}, {"dst": "192.168.4.0/24", "dev": "wlan9"},
                {"dst": "10.0.0.0/8", "dev": "tun0"}, {"dst": "192.168.4.255", "dev": "wlan9"}]
        self.assertEqual(ctflaptop.covering_routes(json.dumps(fine), "wlan9"), [])

    def test_policy_routing_is_seen(self):
        here = '[{"dst": "192.168.4.1", "dev": "wlan9"}]'
        self.assertIsNone(self.laptop(Fake(**{"route get": here})).badge_route_problem("192.168.4.16"))
        for got in ('[{"dst": "192.168.4.1", "dev": "tun0"}]',
                    '[{"dst": "192.168.4.1", "dev": "wlan9", "gateway": "192.168.4.9"}]', "[]"):
            why = self.laptop(Fake(**{"route get": got})).badge_route_problem("192.168.4.16")
            self.assertIn("another way", why, got)
        fake = Fake(**{"route get 192.168.4.1 from": '[{"dev": "tun0"}]', "route get": here})
        self.assertIn("another way", self.laptop(fake).badge_route_problem("192.168.4.16"))

    def test_a_live_monitor_adapter_is_refused(self):
        live = DEVICES.replace("wlan8:wifi:disconnected::", "wlan8:wifi:connected:2222:other")
        with self.assertRaises(ctflaptop.LaptopError):
            self.laptop(Fake(**{"device status": live}), monitor="wlan8").inspect()

    def test_scan(self):
        fake = Fake()
        self.assertIs(self.laptop(fake).seen("ParcelDesk-7", 9), False)
        self.assertIn("scan flush freq 2452 ssid ParcelDesk-7", fake.calls[-1][0])
        fake.fail = ["scan flush"]
        self.assertIsNone(self.laptop(fake).seen("ParcelDesk-7", 9))


if __name__ == "__main__":
    unittest.main()
