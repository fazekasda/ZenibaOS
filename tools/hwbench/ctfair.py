# SPDX-License-Identifier: Apache-2.0
"""What the CTF hotspot puts on the air, for ctfbench (CTF22).

Parsers for `iw dev IF scan` and for a radiotap capture (pcap), and the
judgement of both against the radio profile of docs/ctf-radio.md. Pure:
no command is run and no file is opened here.

Signal strength is the receiver's figure. It is only good for comparing
runs at the same place and says nothing about the transmit power.
"""

import re
import struct

# The radio profile of docs/ctf-radio.md.
FREQUENCY = {1: 2412, 5: 2432, 9: 2452, 13: 2472}
BASIC_RATES = [12.0, 24.0]
RATES = [12.0, 18.0, 24.0, 36.0, 48.0, 54.0]
BEACON_TU = 100
MIN_RATE = 12.0


# -- iw dev IF scan -------------------------------------------------------


def parse_scan(text):
    """One dict for each BSS of `iw dev IF scan`."""
    found = []
    bss = section = None
    for line in text.splitlines():
        head = re.match(r"BSS ([0-9a-f:]{17})", line)
        if head:
            bss = {"bssid": head.group(1), "ssid": None, "freq": None, "interval": None, "privacy": False,
                   "signal": None, "rates": [], "basic": [], "rsn": None, "wpa": False, "wps": False, "ht": False,
                   "channel": None}
            found.append(bss)
            section = None
            continue
        if bss is None:
            continue
        if re.match(r"\t\S", line):
            name, _, value = line.strip().partition(":")
            value = value.strip()
            section = name
            if name == "SSID":
                bss["ssid"] = value
            elif name == "freq":
                bss["freq"] = int(float(value.split()[0]))
            elif name == "beacon interval":
                bss["interval"] = int(value.split()[0])
            elif name == "capability":
                bss["privacy"] = "Privacy" in value.split()
            elif name == "signal":
                bss["signal"] = float(value.split()[0])
            elif name in ("Supported rates", "Extended supported rates"):
                for word in value.split():
                    rate = float(word.rstrip("*"))
                    bss["rates"].append(rate)
                    if word.endswith("*"):
                        bss["basic"].append(rate)
            elif name == "DS Parameter set":
                bss["channel"] = int(value.split()[-1])
            elif name == "RSN":
                bss["rsn"] = {}
                _field(bss["rsn"], value)
            elif name == "WPA":
                bss["wpa"] = True
            elif name == "WPS":
                bss["wps"] = True
            elif name.startswith(("HT ", "VHT ", "HE ", "EHT ")):
                bss["ht"] = True
        elif section == "RSN":
            _field(bss["rsn"], line.strip())
    return found


def _field(rsn, text):
    m = re.match(r"\*\s*([^:]+):\s*(.*)", text)
    if m:
        rsn[m.group(1).strip().lower()] = m.group(2).split()


def mine(found, ssid):
    """The BSS entries with the game's network name."""
    return [b for b in found if b["ssid"] == ssid]


def _check(case, ok, note="", **data):
    return (case, "pass" if ok else "fail", note, data)


def judge_scan(found, ssid, channel):
    """[(case, verdict, note, data), ...] for the entries with the name."""
    all_ours = mine(found, ssid)
    if not all_ours:
        return [("air.scan", "fail", "the network name is not in the scan", {})]
    b = all_ours[0]
    want = FREQUENCY[channel]
    rsn = b["rsn"] or {}
    signal = "signal %s dBm at the laptop, relative only" % b["signal"]
    return [
        _check("air.scan", len(all_ours) == 1 and b["freq"] == want and b["channel"] in (None, channel), signal,
               networks=len(all_ours), freq_mhz=b["freq"], channel=b["channel"], signal_dbm=b["signal"]),
        _check("air.width", not b["ht"], "no HT or VHT element, so 20 MHz" if not b["ht"] else
               "an HT, VHT or HE element is there", ht=b["ht"]),
        _check("air.security",
               all(x["privacy"] and not x["wpa"] for x in all_ours) and rsn.get("group cipher") == ["CCMP"]
               and rsn.get("pairwise ciphers") == ["CCMP"] and rsn.get("authentication suites") == ["PSK"],
               "WPA2-PSK with AES only", privacy=b["privacy"], wpa=b["wpa"], rsn=rsn),
        _check("air.wps", not any(x["wps"] for x in all_ours), wps=b["wps"]),
        _check("air.rates", sorted(b["rates"]) == RATES and sorted(b["basic"]) == BASIC_RATES,
               rates=sorted(b["rates"]), basic=sorted(b["basic"])),
        _check("air.interval", b["interval"] == BEACON_TU, interval_tu=b["interval"]),
    ]


# -- a radiotap capture ---------------------------------------------------

_RADIOTAP = 127
# Radiotap fields up to the signal: bit, size, alignment.
_FIELDS = ((0, 8, 8), (1, 1, 1), (2, 1, 1), (3, 4, 2), (4, 2, 2), (5, 1, 1))


def parse_pcap(data):
    """[(time_s, frame bytes), ...] of a radiotap capture. A last record that
    is cut short is left out."""
    if len(data) < 24:
        raise ValueError("no capture")
    magic = data[:4]
    order = {b"\xd4\xc3\xb2\xa1": "<", b"\x4d\x3c\xb2\xa1": "<", b"\xa1\xb2\xc3\xd4": ">", b"\xa1\xb2\x3c\x4d": ">"}
    if magic not in order:
        raise ValueError("not a pcap file")
    e = order[magic]
    scale = 1e-9 if magic in (b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d") else 1e-6
    link = struct.unpack_from(e + "I", data, 20)[0]
    if link != _RADIOTAP:
        raise ValueError("link type %d, not radiotap: is the adapter in monitor mode?" % link)
    out, at = [], 24
    while at + 16 <= len(data):
        sec, frac, size = struct.unpack_from(e + "III", data, at)
        at += 16
        if at + size > len(data):
            break
        out.append((sec + frac * scale, data[at:at + size]))
        at += size
    return out


def parse_frame(packet):
    """The radiotap and 802.11 figures of one packet, or None for one that
    is cut or has a bad checksum."""
    if len(packet) < 8 or packet[0] != 0:
        return None
    length = struct.unpack_from("<H", packet, 2)[0]
    at = 4
    words = []
    while at + 4 <= length:
        words.append(struct.unpack_from("<I", packet, at)[0])
        at += 4
        if not words[-1] & 0x80000000:
            break
    if not words:
        return None
    present = words[0]
    flags, rate, signal = 0, None, None
    for bit, size, align in _FIELDS:
        if not present & (1 << bit):
            continue
        at = (at + align - 1) // align * align
        if at + size > length:
            return None
        if bit == 1:
            flags = packet[at]
        elif bit == 2:
            rate = packet[at] / 2.0
        elif bit == 5:
            signal = struct.unpack_from("<b", packet, at)[0]
        at += size
    frame = packet[length:]
    if flags & 0x40 or len(frame) < 10:
        return None
    kind, subtype = (frame[0] >> 2) & 3, frame[0] >> 4
    # ACK and CTS carry the receiver's address only.
    ta = frame[10:16] if len(frame) >= 16 and not (kind == 1 and subtype in (12, 13)) else None
    out = {"rate": rate, "signal": signal, "ht": bool(present & (1 << 19 | 1 << 21 | 1 << 23)),
           "kind": kind, "subtype": subtype, "ta": ta.hex(":") if ta else None}
    if kind == 0 and subtype in (5, 8) and len(frame) >= 36:  # probe response, beacon
        out["interval"] = struct.unpack_from("<H", frame, 32)[0]
        out.update(_elements(frame[36:]))
    return out


def _elements(data):
    out = {"ssid": None, "channel": None, "rates": [], "basic": [], "rsn": False, "wpa": False, "wps": False,
           "htie": False}
    at = 0
    while at + 2 <= len(data):
        eid, size = data[at], data[at + 1]
        body = data[at + 2:at + 2 + size]
        if len(body) < size:
            break
        at += 2 + size
        if eid == 0:
            out["ssid"] = body.decode("utf-8", "replace")
        elif eid == 3 and body:
            out["channel"] = body[0]
        elif eid in (1, 50):
            for b in body:
                rate = (b & 0x7F) / 2.0
                out["rates"].append(rate)
                if b & 0x80:
                    out["basic"].append(rate)
        elif eid == 48:
            out["rsn"] = True
        elif eid == 221 and body[:4] == b"\x00\x50\xf2\x01":
            out["wpa"] = True
        elif eid == 221 and body[:4] == b"\x00\x50\xf2\x04":
            out["wps"] = True
        elif eid in (45, 61, 191, 192):
            out["htie"] = True
    return out


def judge_capture(packets, bssid, channel):
    """What a capture on the channel shows of the badge's own frames."""
    beacons, rates, ht, frames = [], set(), 0, 0
    for when, packet in packets:
        f = parse_frame(packet)
        if f is None or f["ta"] != bssid:
            continue
        frames += 1
        ht += f["ht"]
        if f["rate"] is not None:
            rates.add(f["rate"])
        if f["kind"] == 0 and f["subtype"] == 8 and "interval" in f:
            beacons.append((when, f))
    if not beacons:
        return [("air.beacon-rate", "skip", "the capture holds no beacon of the badge", {}),
                ("air.capture", "skip", "the capture holds no beacon of the badge", {})]
    beacon_rates = sorted({f["rate"] for _, f in beacons if f["rate"] is not None})
    gaps = sorted(b[0] - a[0] for a, b in zip(beacons, beacons[1:]) if b[0] - a[0] < 0.15)
    gap = round(gaps[len(gaps) // 2] * 1000, 1) if gaps else None
    signals = sorted(f["signal"] for _, f in beacons if f["signal"] is not None)
    bad = [r for r in rates if r < MIN_RATE]
    first = beacons[0][1]
    good = (first["channel"] in (None, channel) and first["interval"] == BEACON_TU and first["rsn"]
            and not first["wpa"] and not first["wps"] and not first["htie"]
            and sorted(first["rates"]) == RATES and sorted(first["basic"]) == BASIC_RATES)
    return [
        _check("air.beacon-rate", bool(beacon_rates) and min(beacon_rates) >= MIN_RATE,
               "beacons sent at %s Mbit/s" % beacon_rates, beacon_rates=beacon_rates, beacons=len(beacons)),
        _check("air.capture", good and not bad and not ht,
               "%d frames of the badge, rates %s" % (frames, sorted(rates)), frames=frames, rates=sorted(rates),
               ht_frames=ht, spacing_ms=gap, signal_dbm=signals[len(signals) // 2] if signals else None),
    ]


# -- the end of the access point ------------------------------------------

GONE_SCANS = 3  # scans in a row without the network


def judge_gone(samples, start, limit_s):
    """samples is [(time the scan began, seen), ...] after the action at
    start, where seen is True, False or None for a scan that failed. Returns
    (verdict, note, data). Only GONE_SCANS good scans in a row without the
    network end it."""
    run, since = 0, None
    for when, seen in samples:
        if seen is None:
            continue
        if seen:
            run, since = 0, None
            continue
        if not run:
            since = when
        run += 1
        if run == GONE_SCANS:
            took = round(since - start, 1)
            if took <= limit_s:
                return "pass", "gone after %.1f s" % took, {"gone_s": took, "limit_s": limit_s}
            return "fail", "gone after %.1f s, limit %d s" % (took, limit_s), {"gone_s": took, "limit_s": limit_s}
    if any(seen for _, seen in samples[-GONE_SCANS:]):
        return "fail", "still on the air", {"limit_s": limit_s}
    return "skip", "too few good scans to say that it was gone", {"limit_s": limit_s}
