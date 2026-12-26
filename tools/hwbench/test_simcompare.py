# SPDX-License-Identifier: Apache-2.0
"""Tests for tools/hwbench/simcompare.py."""

import copy
import unittest
from unittest import mock

import simcompare
import simsteps

IMAGE = {"uf2_sha256": "a" * 64, "flash_sha256": "b" * 64, "version": "v1", "machine": "Tufty"}


BOOT = ("ZenibaOS: time settings 12:00, UTC+00:00",
        "ZenibaOS: boot selection foreground='clock' worker=None (saved)",
        "ZenibaOS: foreground clock launched as instance 1")


def files(*apps):
    return dict({"/system/apps/": "folder"}, **{"/system/apps/%s/main.py" % a: "1" for a in apps})


def state(selection, apps, slots, counts, wifi="absent"):
    return {"selection": selection, "slots": slots, "starts and stops": counts, "public files": files(*apps),
            "private files": {"/zeniba/": "folder"}, "free memory": 1,
            "volumes": {"public": "mounted", "private": "mounted", "wifi_file": wifi}}


def step(lines=BOOT, part="boot", facts=None, screens=0, **more):
    """A good H5.08 without arguments."""
    return dict({"console": {part: list(lines)}, "console not compared": {}, "notes": {}, "seconds": 1.0,
                 "state": state(["clock", None, "saved", ""], ["clock"], [1, 0, 2, 0], [[1, 0], [0, 0]]),
                 "facts": facts if facts is not None else {"port closed: boot": 1},
                 "screens": [{"button": None, "shows": "x"} for _ in range(screens)]}, **more)


# How often the port closes in a good step that changes the drive.
DRIVE = {"port closed: disk mode": 1, "port closed: boot after the drive": 1, "port closed: boot": 1}
CTRL_C = [">>> Traceback (most recent call last):", '  File "main.py", line 1, in <module>', "KeyboardInterrupt: "]
DISK = ["ZenibaOS: USB disk mode. The computer now owns the public volume"]


def usb1(**facts):
    return step([], facts=dict({
        "bytes that arrived": 262128, "the badge computed the same SHA-256": True,
        "a file sent to the badge has the right SHA-256": True, "Ctrl-C stops endless output": True,
        "SHA-256 of them": "1"}, **facts), console={}, state={})


def h81(**facts):
    return step(console={"disk mode": DISK, "boot": ["ZenibaOS: launcher: 2 packages (scanned)"]}, state={}, screens=1,
                facts=dict(DRIVE, **{"port closed: saves, cut and boot %d" % n: 1 for n in (1, 2, 3)}, **{
                            "cuts": 3, "saves were made before each cut": True,
                            "the last selection saved or the one being saved, after each cut": True,
                            "private volume after each cut": ["('mounted', '')"]}) | facts)


def h86(**aside):
    return step(console={"disk mode": DISK, "boot": [
        "ZenibaOS: Wi-Fi settings malformed: wifi.json: network 1: unknown field (allowed: ssid, key)",
        "ZenibaOS: foreground CLOCK launched as instance 1", "ZenibaOS: Wi-Fi stays off (malformed)"]},
        state=state(["clock", None, "saved", ""], ["CLOCK", "Caf\\x82", "disktest"], [1, 0, 2, 0], [[1, 0], [0, 0]],
                    "present"), facts=dict(DRIVE), screens=2, **{"console not compared": aside})


def soft(result, error="none", there=True):
    return step([], "soft reset", state={}, facts={
        "after the soft reset": result, "soft reset: the port is there at the end": there, "soft reset: error": error})


def sides(**steps):
    a = {"side": "emulator", "serial": "eeeeeeeeeeee2350", "image": dict(IMAGE),
         "steps": {k.replace("_", "."): v for k, v in steps.items()}}
    b = copy.deepcopy(a)
    b.update(side="badge", serial="0011223344556677")
    return a, b


class CompareTest(unittest.TestCase):
    def one(self, a, b, id="H5.08"):
        return next(x for x in simcompare.compare(a, b) if x["id"] == id)

    def verdict(self, id, record):
        """Of two equal records, with the headline and the exit."""
        a, b = sides(**{id.replace(".", "_"): record})
        results = simcompare.compare(a, b)
        got = next(x for x in results if x["id"] == id)
        return got, simcompare.report(a, b, results), simcompare.clean([got])

    def test_agreed(self):
        for id, record in (("H5.08", step()), ("USB.1", usb1()), ("H8.1", h81()), ("H8.6", h86()),
                           ("SOFT", soft("started the shell again"))):
            got, _, clean = self.verdict(id, record)
            self.assertEqual((id, got["verdict"], got["differences"], got["failures"]), (id, "agreed", [], []))
            self.assertTrue(clean)

    def test_the_same_failure_on_both_sides(self):
        selection = "the last selection saved or the one being saved, after each cut"
        probe = step()
        probe["state"].update({"slots": "RuntimeError('x',)", "starts and stops": "RuntimeError('x',)"})
        unread = step()
        unread["state"]["public files"] = "OSError(19,)"
        twice = step(facts={"port closed: boot": 2})
        leaked = h86()
        leaked["console"]["boot"].append("key " + simsteps.WIFI_KEY)
        leaked["facts"]["the console shows the Wi-Fi key"] = False
        for id, record, what in (
                ("H8.1", h81(**{selection: False}), selection),
                ("H8.1", h81(cuts=0), "cuts"),
                ("USB.1", usb1(**{"the badge computed the same SHA-256": False}), "computed the same"),
                ("USB.1", usb1(**{"Ctrl-C stops endless output": False}), "Ctrl-C"),
                ("H8.6", h86(x=["the file has " + simsteps.WIFI_KEY]), "Wi-Fi key"),
                # Also when an old record says that it is not there.
                ("H8.6", leaked, "Wi-Fi key"),
                ("SOFT", soft("no answer in 60 s", "ReplTimeout"), "no answer in 60 s"),
                ("H5.08", probe, "slots"), ("H5.08", unread, "public files"), ("H5.08", twice, "port closed: boot"),
                ("H5.08", step(stopped="Stopped: no line"), "no line"),
                ("H5.08", step(BOOT[:2]), "clock launched")):
            got, text, clean = self.verdict(id, record)
            self.assertEqual((id, what, got["verdict"]), (id, what, "same failure"))
            self.assertFalse(clean)
            self.assertIn("0 agreed, 1 same failure, 0 different", text)
            self.assertIn("## %s: what the step must show and did not" % id, text)
            self.assertIn(what, text)

    def test_the_same_missing_evidence_on_both_sides(self):
        no_state = step(state={})
        no_part = step(console={})
        boot_only = step(["ZenibaOS: launcher: 2 packages (scanned)"], screens=12, state=state(
            ["clock", "minutely", "saved", ""], ["clock", "minutely"], "no app was started", "no app was started"))
        no_fact = usb1()
        del no_fact["facts"]["Ctrl-C stops endless output"]
        for id, record in (("H5.08", no_state), ("H5.08", no_part), ("H5.02", boot_only), ("USB.1", no_fact),
                           ("H8.6", dict(h86(), screens=[]))):
            self.assertEqual((id, self.verdict(id, record)[0]["verdict"]), (id, "same failure"))

    def test_a_restart_that_nobody_planned(self):
        """One close is right only in a part with a planned restart."""
        buttons = step()
        buttons["console"]["buttons"] = []
        for part in ("buttons", "between the steps", "until the prompt", "at the prompt", "boot 2"):
            buttons["facts"] = {"port closed: boot": 1, "port closed: " + part: 1}
            got, text, clean = self.verdict("H5.08", buttons)
            self.assertEqual((part, got["verdict"], clean), (part, "same failure", False))
            self.assertIn("found: port closed: %s: must be 0, is `1`" % part, text)

    def test_a_planned_restart_that_is_missing(self):
        self.assertEqual(self.verdict("H5.08", step(facts={}))[0]["verdict"], "same failure")
        for id, record in (("H8.1", h81()), ("H8.6", h86())):
            for name in [x for x in record["facts"] if x.startswith("port closed: ")]:
                for n in (None, 0, 2):
                    bad = copy.deepcopy(record)
                    bad["facts"][name] = n
                    if n is None:
                        del bad["facts"][name]
                    self.assertEqual((id, name, n, self.verdict(id, bad)[0]["verdict"]), (id, name, n, "same failure"))

    def test_a_soft_reset_may_restart_the_badge_once(self):
        record = soft("restarted the whole badge")
        for n, verdict in ((1, "agreed"), (2, "same failure")):
            record["facts"]["port closed: soft reset"] = n
            self.assertEqual(self.verdict("SOFT", record)[0]["verdict"], verdict)

    def test_a_crash_on_both_sides(self):
        trace = ["Traceback (most recent call last):", '  File "main.py", line 1, in <module>', "ValueError: x"]
        for lines in (trace, [">OK" + trace[0]] + trace[1:], ["*** PANIC ***"], ["Rust panic on core 0 (file 81234567, line 4321)"],
                      ["Guru meditation"], ["core0 halted"], ["FATAL: uncaught NLR 0x2000"], CTRL_C,
                      ["ZenibaOS: core 1 did not return to a safepoint; rebooting"],
                      ["ZenibaOS: network shutdown (x) hung at step y; the watchdog rebooted"]):
            got, text, clean = self.verdict("H5.08", step(BOOT + tuple(lines)))
            self.assertEqual((lines, got["verdict"], clean), (lines, "same failure", False))
            self.assertIn("console, boot: must be no crash", text)

    def test_only_the_recorders_own_ctrl_c_is_no_crash(self):
        def verdict(lines, answers):
            return self.verdict("H5.08", step(**{"console not compared": {"at the prompt": lines},
                                                 "answers to Ctrl-C": answers}))[0]["verdict"]
        for lines, answers, wanted in (
                (CTRL_C, {"at the prompt": [0]}, "agreed"), (CTRL_C, {}, "same failure"),
                (CTRL_C, {"at the prompt 2": [0]}, "same failure"),
                (CTRL_C + CTRL_C, {"at the prompt": [0]}, "same failure"),
                (CTRL_C[:2] + ["OSError: 5"], {"at the prompt": [0]}, "same failure")):
            self.assertEqual((lines, answers, verdict(lines, answers)), (lines, answers, wanted))

    def test_a_step_can_name_an_exception_that_it_expects(self):
        lines = BOOT + ("Traceback (most recent call last):", "  File", "AttributeError: x")
        want = dict(simsteps.EXPECT["H5.08"], crashes=["AttributeError"])
        with mock.patch.dict(simsteps.EXPECT, {"H5.08": want}):
            self.assertEqual(self.verdict("H5.08", step(lines))[0]["verdict"], "agreed")
            self.assertEqual(self.verdict("H5.08", step(lines + ("PANIC",)))[0]["verdict"], "same failure")

    def test_a_crash_in_the_lines_of_one_side_that_are_not_compared(self):
        for side in (0, 1):
            records = sides(H5_08=step())
            records[side]["steps"]["H5.08"]["console not compared"]["at the prompt"] = ["PANIC"]
            got = self.one(*records)
            self.assertEqual(got["verdict"], "different")
            self.assertEqual([f[0] for f in got["failures"]], [records[side]["side"]])
            self.assertIn("## H5.08: different", simcompare.report(*records, simcompare.compare(*records)))

    def test_a_failure_of_one_side_is_a_difference(self):
        a, b = sides(H8_1=h81())
        b["steps"]["H8.1"]["facts"]["cuts"] = 2
        got = self.one(a, b, "H8.1")
        self.assertEqual(got["verdict"], "different")
        self.assertEqual([f[:2] for f in got["failures"]], [("badge", "found: cuts")])

    def test_different_value_shows_both(self):
        a, b = sides(H5_08=step())
        b["steps"]["H5.08"]["state"]["selection"] = [None, "minutely"]
        got = self.one(a, b)
        self.assertEqual(got["verdict"], "different")
        self.assertEqual(got["differences"], [("read back: selection", ["clock", None, "saved", ""], [None, "minutely"])])
        text = simcompare.report(a, b, simcompare.compare(a, b))
        self.assertIn("['clock', None, 'saved', '']", text)
        self.assertIn("[None, 'minutely']", text)

    def test_missing_package(self):
        a, b = sides(H5_08=step())
        del b["steps"]["H5.08"]["state"]["public files"]["/system/apps/clock/main.py"]
        self.assertEqual(self.one(a, b)["differences"],
                         [("read back: public files / /system/apps/clock/main.py", "1", "(absent)")])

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

    def test_stopped_side(self):
        a, b = sides(H5_08=step())
        a["steps"]["H5.08"]["stopped"] = "Stopped: no line"
        self.assertEqual(self.one(a, b)["differences"], [("the recording: stopped", "Stopped: no line", "no")])

    def test_normalised_values_are_named(self):
        home = "ZenibaOS: procman: Home gen=1 queued=0 free=%d alloc=%d"
        a, b = sides(H5_08=step(BOOT + ("id eeeeeeeeeeee2350", home % (7, 8))))
        other = b["steps"]["H5.08"]
        other["console"]["boot"][0] = "ZenibaOS: time settings 12:01, UTC+00:00"
        other["console"]["boot"][3:] = ["id 0011223344556677", home % (5, 9)]
        other["state"]["free memory"] = 2
        got = self.one(a, b)
        self.assertEqual(got["verdict"], "agreed")
        self.assertEqual(got["rules"], {"time of day": 2, "serial number": 2, "free memory in the Home line": 2,
                                        "free memory": 1})
        text = simcompare.report(a, b, [got])
        for name in got["rules"]:
            self.assertIn("- %s: " % name, text)
        # A side without the value is still a difference.
        del other["state"]["free memory"]
        self.assertEqual(self.one(a, b)["verdict"], "different")

    def test_rules_are_no_wider_than_needed(self):
        for one, two in (("key 0123456789abcdef", "key fedcba9876543210"),
                         ("ZenibaOS: heap free=5 alloc=6", "ZenibaOS: heap free=6 alloc=6"),
                         ("ZenibaOS: procman: Home gen=1 queued=0 free=5 alloc=6",
                          "ZenibaOS: procman: Home gen=2 queued=0 free=5 alloc=6")):
            a, b = sides(H5_08=step(BOOT + (one,)))
            b["steps"]["H5.08"]["console"]["boot"][3] = two
            self.assertEqual((one, self.one(a, b)["verdict"]), (one, "different"))

    def test_the_time_of_other_lines_is_compared(self):
        a, b = sides(H5_08=step(["alarm at 12:00"]))
        b["steps"]["H5.08"]["console"]["boot"] = ["alarm at 12:01"]
        self.assertEqual(self.one(a, b)["verdict"], "different")

    def test_a_persons_no_is_counted_and_placed(self):
        a, b = sides(H5_03=step(screens=1), H5_08=step())
        b["steps"]["H5.03"]["screens"][0]["judged"] = "not the same: no seconds"
        results = simcompare.compare(a, b)
        text = simcompare.report(a, b, results)
        self.assertIn("Screens to which the person said no: 1.", text)
        self.assertIn('- H5.03, badge, screen 1, "x": not the same: no seconds', text)
        agreed = [dict(r, verdict="agreed") for r in results]
        self.assertFalse(simcompare.clean(agreed))
        b["steps"]["H5.03"]["screens"][0]["judged"] = "same"
        self.assertTrue(simcompare.clean([dict(r, verdict="agreed") for r in simcompare.compare(a, b)]))

    def test_replaced_attempts_and_stops_are_shown(self):
        a, b = sides(H5_08=step())
        b["replaced"] = {"H5.08": [step(BOOT[:2], stopped="Stopped: no line")]}
        b["stops"] = ["in the step H5.08: Stopped: no line"]
        text = simcompare.report(a, b, simcompare.compare(a, b))
        self.assertIn("Attempts that a later one replaced: 1. Stops: 1.", text)
        self.assertIn("- H5.08, badge: stopped: Stopped: no line.", text)
        self.assertIn("- badge, in the step H5.08: Stopped: no line", text)

    def test_the_checked_flash_is_named(self):
        a, b = sides(H5_08=step())
        a["image"]["flash_ranges"] = [[0x10000000, 0x10180000]]
        text = simcompare.report(a, b, simcompare.compare(a, b))
        self.assertIn("0x10000000 to 0x10180000", text)
        self.assertIn("RP2350-E10", text)

    def test_every_step_says_what_it_must_show(self):
        self.assertEqual(set(simsteps.EXPECT), set(simsteps.BY_ID))
        for id, want in simsteps.EXPECT.items():
            self.assertTrue(want.get("facts") or want.get("state") or any(want["console"].values()), id)


if __name__ == "__main__":
    unittest.main()
