# SPDX-License-Identifier: Apache-2.0
"""Tests for tools/hwbench/simcompare.py."""

import copy
import unittest

import simcompare
import simsteps

IMAGE = {"uf2_sha256": "a" * 64, "flash_sha256": "b" * 64, "version": "v1", "machine": "Tufty"}


def step(lines=("ZenibaOS: time settings 12:00",), state=None, facts=None, **more):
    return dict({"console": {"boot": list(lines)}, "state": state or {}, "facts": facts or {}, "screens": [],
                 "notes": {}, "seconds": 1.0}, **more)


def sides(**steps):
    a = {"side": "emulator", "image": dict(IMAGE), "steps": {k.replace("_", "."): v for k, v in steps.items()}}
    b = copy.deepcopy(a)
    b["side"] = "badge"
    return a, b


class CompareTest(unittest.TestCase):
    def one(self, a, b, id="H5.08"):
        return next(x for x in simcompare.compare(a, b) if x["id"] == id)

    def test_agreed(self):
        a, b = sides(H5_08=step(state={"selection": ["clock", None]}, facts={"cuts": 3}))
        got = self.one(a, b)
        self.assertEqual((got["verdict"], got["differences"]), ("agreed", []))

    def test_different_value_shows_both(self):
        a, b = sides(H5_08=step(state={"volumes": {"private": "mounted"}, "selection": ["clock", None]}))
        b["steps"]["H5.08"]["state"]["selection"] = [None, "minutely"]
        got = self.one(a, b)
        self.assertEqual(got["verdict"], "different")
        self.assertEqual(got["differences"], [("read back: selection", ["clock", None], [None, "minutely"])])
        text = simcompare.report(a, b, simcompare.compare(a, b))
        self.assertIn("['clock', None]", text)
        self.assertIn("[None, 'minutely']", text)

    def test_missing_package(self):
        files = {"/system/apps/": "folder", "/system/apps/clock/main.py": "1", "/system/apps/minutely/main.py": "2"}
        a, b = sides(H5_08=step(state={"public files": files}))
        del b["steps"]["H5.08"]["state"]["public files"]["/system/apps/minutely/main.py"]
        self.assertEqual(self.one(a, b)["differences"],
                         [("read back: public files / /system/apps/minutely/main.py", "2", "(absent)")])

    def test_changed_line(self):
        a, b = sides(H5_08=step(["one", "two"]))
        b["steps"]["H5.08"]["console"]["boot"][1] = "2"
        self.assertEqual(self.one(a, b)["differences"], [("console, boot", ["two"], ["2"])])

    def test_line_of_one_side(self):
        for side in (0, 1):
            records = sides(H5_08=step(["one", "two"]))
            records[side]["steps"]["H5.08"]["console"]["boot"].insert(1, "Traceback")
            got = self.one(*records)
            self.assertEqual(got["verdict"], "different")
            self.assertEqual(got["differences"][0][1 + side], ["Traceback"])
            self.assertEqual(got["differences"][0][2 - side], "(absent)")

    def test_part_and_fact_of_one_side(self):
        a, b = sides(H5_08=step())
        a["steps"]["H5.08"]["console"]["buttons"] = []
        b["steps"]["H5.08"]["facts"]["x"] = None
        self.assertEqual([d[0] for d in self.one(a, b)["differences"]], ["console, buttons", "found: x"])

    def test_order_of_lines(self):
        a, b = sides(H5_08=step(["one", "two"]))
        b["steps"]["H5.08"]["console"]["boot"].reverse()
        self.assertEqual(self.one(a, b)["verdict"], "different")

    def test_other_image(self):
        for key in IMAGE:
            a, b = sides(H5_08=step())
            b["image"][key] = "other"
            with self.assertRaises(simcompare.OtherImage) as caught:
                simcompare.compare(a, b)
            self.assertIn(key, str(caught.exception))
        a, b = sides()
        del a["image"]["version"], b["image"]["version"]
        with self.assertRaises(simcompare.OtherImage):
            simcompare.compare(a, b)

    def test_missing_step(self):
        a, b = sides(H5_08=step())
        del b["steps"]["H5.08"]
        self.assertEqual(self.one(a, b)["verdict"], "different")
        self.assertEqual(self.one(a, b)["differences"], [("the step", "recorded", "(absent)")])

    def test_every_step_is_in_the_report(self):
        a, b = sides(H5_08=step(), H99=step())
        results = simcompare.compare(a, b)
        self.assertEqual([r["id"] for r in results], [s.id for s in simsteps.STEPS] + ["H99"])
        self.assertEqual(self.one(a, b, "H5.02")["reasons"], ["recorded on neither side"])
        text = simcompare.report(a, b, results)
        for r in results:
            self.assertIn("| %s | " % r["id"], text)

    def test_an_empty_step_does_not_agree(self):
        a, b = sides(H5_05=step([]))
        self.assertEqual(self.one(a, b, "H5.05")["verdict"], "not comparable")

    def test_stopped_side(self):
        a, b = sides(H5_08=step())
        a["steps"]["H5.08"]["stopped"] = "Stopped: no line"
        self.assertEqual(self.one(a, b)["differences"], [("the recording stopped", "Stopped: no line", "no")])

    def test_normalised_values_are_named(self):
        a, b = sides(H5_08=step(["ZenibaOS: time settings 12:00", "id 0011223344556677"], {"free memory": 1}))
        other = b["steps"]["H5.08"]
        other["console"]["boot"] = ["ZenibaOS: time settings 12:01", "id 8899aabbccddeeff"]
        other["state"]["free memory"] = 2
        a["steps"]["H5.08"]["console"]["boot"].append("ZenibaOS: procman: Home gen=1 queued=0 free=7 alloc=8")
        other["console"]["boot"].append("ZenibaOS: procman: Home gen=1 queued=0 free=5 alloc=9")
        got = self.one(a, b)
        self.assertEqual(got["verdict"], "agreed")
        self.assertEqual(got["rules"], {"time of day": 2, "serial number": 2, "free memory in the Home line": 2,
                                        "free memory": 1})
        text = simcompare.report(a, b, [got])
        for name in got["rules"]:
            self.assertIn("- %s: " % name, text)
        # A side without the value is still a difference.
        other["state"] = {}
        self.assertEqual(self.one(a, b)["verdict"], "different")

    def test_the_time_of_other_lines_is_compared(self):
        a, b = sides(H5_08=step(["alarm at 12:00"]))
        b["steps"]["H5.08"]["console"]["boot"] = ["alarm at 12:01"]
        self.assertEqual(self.one(a, b)["verdict"], "different")

    def test_a_persons_no_is_shown(self):
        a, b = sides(H5_08=step())
        b["steps"]["H5.08"]["judged"] = ["same", "not the same: no seconds"]
        text = simcompare.report(a, b, simcompare.compare(a, b))
        self.assertIn("same; not the same: no seconds", text)


if __name__ == "__main__":
    unittest.main()
