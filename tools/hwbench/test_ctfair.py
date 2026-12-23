# SPDX-License-Identifier: Apache-2.0
"""ctfair on samples in the form of `iw` and of a radiotap capture. The
addresses are made up."""

import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ctfair  # noqa: E402

BADGE = "02:00:00:00:00:01"
SSID = "ParcelDesk-7"

SCAN = """BSS 02:00:00:00:00:01(on wlan9)
\tTSF: 1234 usec (0d, 00:00:00)
\tfreq: 2452.0
\tbeacon interval: 100 TUs
\tcapability: ESS Privacy ShortSlotTime (0x0411)
\tsignal: -41.00 dBm
\tlast seen: 10 ms ago
\tSSID: ParcelDesk-7
\tSupported rates: 12.0* 18.0 24.0* 36.0 48.0 54.0
\tDS Parameter set: channel 9
\tRSN:\t * Version: 1
\t\t * Group cipher: CCMP
\t\t * Pairwise ciphers: CCMP
\t\t * Authentication suites: PSK
\t\t * Capabilities: 1-PTKSA-RC 1-GTKSA-RC (0x0000)
\tWMM:\t * Parameter version 1
BSS 02:00:00:00:00:02(on wlan9)
\tfreq: 2452
\tbeacon interval: 100 TUs
\tcapability: ESS (0x0401)
\tsignal: -70.00 dBm
\tSSID: somebody else
"""


def verdicts(rows):
    return {r[0]: r[1] for r in rows}


class ScanTest(unittest.TestCase):
    def judge(self, text):
        return verdicts(ctfair.judge_scan(ctfair.parse_scan(text), SSID, 9))

    def test_profile_passes(self):
        found = ctfair.parse_scan(SCAN)
        self.assertEqual(len(found), 2)
        self.assertEqual(len(ctfair.mine(found, SSID)), 1)
        self.assertEqual(set(self.judge(SCAN).values()), {"pass"})

    def test_each_difference_fails_its_case(self):
        for old, new, case in (
                ("\tWMM:", "\tHT capabilities:\n\tWMM:", "air.width"),
                ("Group cipher: CCMP", "Group cipher: TKIP", "air.security"),
                ("\tWMM:", "\tWPA:\t * Version: 1\n\tWMM:", "air.security"),
                ("Authentication suites: PSK", "Authentication suites: PSK SAE", "air.security"),
                ("\tWMM:", "\tWPS:\t * Version: 1.0\n\tWMM:", "air.wps"),
                ("Supported rates: 12.0*", "Supported rates: 1.0* 12.0*", "air.rates"),
                ("interval: 100 TUs\n\tcapability: ESS Privacy", "interval: 200 TUs\n\tcapability: ESS Privacy",
                 "air.interval"),
                ("freq: 2452.0", "freq: 2412.0", "air.scan")):
            self.assertEqual(self.judge(SCAN.replace(old, new))[case], "fail", new)

    def test_no_network(self):
        self.assertEqual(self.judge(""), {"air.scan": "fail"})


def radiotap(frame, rate=12.0, signal=-40, flags=0):
    head = struct.pack("<BBHIBBHHb", 0, 0, 15, 0b101110, flags, int(rate * 2), 2452, 0, signal)
    return head + frame


def beacon(ta=BADGE, rates=b"\x98\x24\xb0\x48\x60\x6c", extra=b""):
    addr = bytes.fromhex(ta.replace(":", ""))
    frame = bytes([0x80, 0, 0, 0]) + b"\xff" * 6 + addr + addr + b"\x00\x00" + bytes(8)
    frame += struct.pack("<HH", 100, 0x0411)
    for eid, body in ((0, SSID.encode()), (1, rates), (3, b"\x09"), (48, b"\x01\x00")):
        frame += bytes([eid, len(body)]) + body
    return frame + extra


def pcap(packets, step=0.1024):
    out = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 127)
    for i, p in enumerate(packets):
        t = 1000 + i * step
        out += struct.pack("<IIII", int(t), int(t % 1 * 1e6), len(p), len(p)) + p
    return out


class CaptureTest(unittest.TestCase):
    def judge(self, packets):
        rows = ctfair.judge_capture(ctfair.parse_pcap(pcap(packets)), BADGE, 9)
        return verdicts(rows), rows

    def test_beacons_of_the_profile(self):
        got, rows = self.judge([radiotap(beacon())] * 4 + [radiotap(beacon("02:00:00:00:00:02"), rate=1.0)])
        self.assertEqual(set(got.values()), {"pass"})
        self.assertEqual(rows[1][3]["spacing_ms"], 102.4)
        self.assertEqual(rows[1][3]["frames"], 4)

    def test_slow_beacon_and_ht(self):
        got, _ = self.judge([radiotap(beacon(), rate=1.0)])
        self.assertEqual(got["air.beacon-rate"], "fail")
        got, _ = self.judge([radiotap(beacon(extra=b"\x2d\x02ab"))])
        self.assertEqual(got["air.capture"], "fail")

    def test_no_beacon_is_not_checked(self):
        got, _ = self.judge([radiotap(beacon(), flags=0x40)])  # bad checksum
        self.assertEqual(set(got.values()), {"skip"})

    def test_bad_files(self):
        with self.assertRaises(ValueError):
            ctfair.parse_pcap(b"short")
        with self.assertRaises(ValueError):
            ctfair.parse_pcap(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        self.assertEqual(ctfair.parse_pcap(pcap([b"abcd"])[:-1]), [])


class GoneTest(unittest.TestCase):
    def test_gone_in_time(self):
        v, _, data = ctfair.judge_gone([(1, True), (2, False), (3, None), (4, False), (5, False)], 0, 5)
        self.assertEqual((v, data["gone_s"]), ("pass", 2))

    def test_too_late_still_there_or_unknown(self):
        self.assertEqual(ctfair.judge_gone([(9, False), (10, False), (11, False)], 0, 5)[0], "fail")
        self.assertEqual(ctfair.judge_gone([(1, False), (2, False), (3, True)], 0, 5)[0], "fail")
        self.assertEqual(ctfair.judge_gone([(1, None), (2, False), (3, None)], 0, 5)[0], "skip")


if __name__ == "__main__":
    unittest.main()
