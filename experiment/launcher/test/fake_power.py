#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Checks the power and rear-light part of the _zeniba_board stand-in
against the badge code (task SET04).

  fake_power.py <fake/_zeniba_board.py> <board-services/src/power_calc.c>

The percentage table must be the C table entry for entry, and the stand-in
must follow the binding's contract: battery() gives (millivolts, percent),
light() and battery() raise the configured OSError, lights() takes 0, 1 or 4
levels in 0..255 and returns four, and init() turns the lights off. Prints
one line per check and exits 1 on any failure.
"""
import importlib.util
import re
import sys
import types


def c_curve(path):
    text = open(path).read()
    m = re.search(r"static const uint8_t curve\[\]\s*=\s*\{(.*?)\};", text, re.S)
    if m is None:
        raise SystemExit("FAIL %s: no curve table" % path)
    return tuple(int(v) for v in re.findall(r"\d+", m.group(1)))


def load(path):
    stub = types.ModuleType("_zeniba")
    stub._ticks_ms = lambda: 0
    stub.current = lambda: None
    sys.modules["_zeniba"] = stub
    spec = importlib.util.spec_from_file_location("_zeniba_board", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def raises(fn, exc, *args):
    try:
        fn(*args)
    except exc as e:
        return e
    return None


def main(fake_path, calc_path):
    b = load(fake_path)
    results = []

    def check(ok, what):
        results.append(ok)
        print("%s %s" % ("ok  " if ok else "FAIL", what))

    check(b._CURVE == c_curve(calc_path), "percentage table equals src/power_calc.c")
    check(b._percent(3050) == 0 and b._percent(3500) == 85 and b._percent(3640) == 100
          and b._percent(4200) == 100 and b._percent(3199) == 13, "percentage endpoints and samples")
    check(all(b._percent(mv) <= b._percent(mv + 1) for mv in range(2500, 4500)), "percentage never decreases")

    b._reset()
    check(b.usb() is False and b.lights() == (0, 0, 0, 0), "boot: no USB, lights off")
    check(b.battery() == (3900, 100) and b.light() == 1000, "default battery and light readings")
    b._state["usb"] = True
    b._state["battery_mv"] = 3199
    check(b.usb() is True and b.battery() == (3199, 13), "configured readings")
    for err in (16, 5):
        b._state["sense_error"] = err
        e1, e2 = raises(b.light, OSError), raises(b.battery, OSError)
        check(e1 is not None and e2 is not None and e1.args[0] == err and e2.args[0] == err,
              "light() and battery() raise OSError(%d)" % err)
    b._state["sense_error"] = 0

    check(b.lights(10) == (10, 10, 10, 10), "lights(level) sets all four")
    check(b.lights(1, 2, 3, 255) == (1, 2, 3, 255) and b.lights() == (1, 2, 3, 255), "lights(a, b, c, d)")
    check(raises(b.lights, TypeError, 1, 2) is not None, "two levels are a TypeError")
    check(raises(b.lights, ValueError, 256) is not None and raises(b.lights, ValueError, -1) is not None,
          "levels outside 0..255 are a ValueError")
    check(raises(b.lights, TypeError, 1.5) is not None, "a float level is a TypeError")
    check(b.lights() == (1, 2, 3, 255), "a refused call changes nothing")
    b.init()
    check(b.lights() == (0, 0, 0, 0), "init() turns the lights off")
    print("fake power: %d checks, %d failed" % (len(results), results.count(False)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2]))
