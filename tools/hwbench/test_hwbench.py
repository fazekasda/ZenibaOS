# SPDX-License-Identifier: Apache-2.0
"""The runner end to end: a session, the mux in its own process, the fake
badge, and a small phase with an auto step, a manual step, a step that
needs the operator and a failing step."""

import contextlib
import io
import os
import tempfile
import time
import unittest
from pathlib import Path

import evidence
import fakebadge
import hwbench
import phases


def _quiet(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = hwbench.main(argv)
    return rc, out.getvalue()


def _hello(ctx):
    b = phases.badge_ready(ctx, timeout=5.0)
    return {"answer": b.run("print('hello', 6 * 7)").strip()}


def _needs_flag(ctx):
    flag = ctx.path / "flag"
    if not flag.exists():
        raise phases.NeedOperator("Create the flag.", "Nothing")
    return {"flag": True}


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.link = d / "ttyFAKE"
        self.fake = fakebadge.FakeBadge(str(self.link)).start()
        self.addCleanup(self.fake.stop)
        self.session = d / "session"
        old = os.environ.get("HWBENCH_SESSION")
        os.environ["HWBENCH_SESSION"] = str(self.session)
        self.addCleanup(self._restore_env, old)
        phases.PHASES["T9"] = [
            phases.Step("T9.01", "Hello through the raw REPL", action=_hello,
                        expect=(("answer", r"hello 42"),), timeout=3.0, gates=("test gate",)),
            phases.Step("T9.02", "Press A", "manual", instruction="Press A.", screen="A pressed",
                        expect=(("press", r"^ZenibaOS: pressed A$"),), timeout=3.0),
            phases.Step("T9.03", "Needs the operator first", action=_needs_flag),
            phases.Step("T9.04", "Never printed", expect=(("absent", r"never printed"),), timeout=0.5),
        ]
        self.addCleanup(phases.PHASES.pop, "T9", None)
        self.assertEqual(_quiet(["init", "--note", "test"])[0], 0)
        self.assertEqual(_quiet(["mux", "start", "--device", str(self.link)])[0], 0)
        self.addCleanup(_quiet, ["mux", "stop"])

    @staticmethod
    def _restore_env(old):
        if old is None:
            os.environ.pop("HWBENCH_SESSION", None)
        else:
            os.environ["HWBENCH_SESSION"] = old

    def _verdicts(self):
        return {k: v["verdict"] for k, v in evidence.Session.open(self.session).latest().items()}

    def test_phase(self):
        rc, out = _quiet(["run", "T9"])
        self.assertEqual(rc, hwbench.EXIT_MANUAL, out)
        self.assertIn("MANUAL T9.02", out)
        self.assertEqual(self._verdicts(), {"T9.01": "pass"})

        # The operator presses A; the badge prints the line the step expects.
        time.sleep(0.2)
        self.fake.emit("ZenibaOS: pressed A\r\n")
        rc, out = _quiet(["done", "T9.02", "--pass", "--note", "saw A"])
        # T9.02 passes, then T9.03 asks for the operator.
        self.assertEqual(rc, hwbench.EXIT_MANUAL, out)
        self.assertIn("Create the flag.", out)
        self.assertEqual(self._verdicts()["T9.02"], "pass")

        (self.session / "flag").write_text("x")
        rc, out = _quiet(["done", "T9.03", "--pass"])
        # T9.03 passes on its second run, then T9.04 fails its check.
        self.assertEqual(rc, hwbench.EXIT_FAIL, out)
        v = self._verdicts()
        self.assertEqual((v["T9.03"], v["T9.04"]), ("pass", "fail"))

        rc, out = _quiet(["skip", "T9.04", "--note", "not on this board"])
        self.assertEqual(rc, 0, out)
        self.assertIn("phase T9 complete", out)
        self.assertEqual(self._verdicts()["T9.04"], "skip")

        rc, report = _quiet(["report"])
        self.assertEqual(rc, 0)
        self.assertIn("T9.01", report)
        self.assertIn("test gate", report)

    def test_manual_failure_keeps_the_step(self):
        _quiet(["run", "T9"])
        rc, out = _quiet(["done", "T9.02", "--fail", "--note", "screen stayed dark"])
        self.assertEqual(rc, hwbench.EXIT_FAIL, out)
        self.assertEqual(self._verdicts()["T9.02"], "fail")
        state = evidence.Session.open(self.session).get_state()
        self.assertEqual(state["next"], "T9.02")

    def test_done_refuses_a_step_that_is_not_pending(self):
        with self.assertRaises(SystemExit):
            _quiet(["done", "T9.02", "--pass"])


class PhaseTableTest(unittest.TestCase):
    def test_step_ids_are_unique_and_in_their_phase(self):
        seen = set()
        for name, steps in phases.PHASES.items():
            for s in steps:
                self.assertEqual(s.phase, name, s.id)
                self.assertNotIn(s.id, seen)
                seen.add(s.id)
                self.assertIn(s.kind, ("auto", "manual", "measure"), s.id)
                if s.kind == "auto":
                    self.assertIsNotNone(s.action, s.id)
                if s.kind == "manual":
                    self.assertTrue(s.instruction, s.id)

    def test_no_top_level_name_is_defined_twice(self):
        import ast

        for mod in ("phases.py", "hwbench.py"):
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), mod), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            names = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))]
            self.assertEqual(sorted(n for n in set(names) if names.count(n) > 1), [], mod)

    def test_expectations_compile(self):
        import re

        for steps in phases.PHASES.values():
            for s in steps:
                for _, pattern in s.expect:
                    re.compile(pattern)


if __name__ == "__main__":
    unittest.main()
