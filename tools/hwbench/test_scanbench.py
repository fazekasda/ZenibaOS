# SPDX-License-Identifier: Apache-2.0
"""Tests for the H6.14 package generator and scan timing module."""

import contextlib
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

import scanbench

SERVICE_RE = re.compile(r"^[a-z][a-z0-9_.-]*$")


def _files_under(dst):
    out = {}
    for root, _dirs, names in os.walk(dst):
        for name in names:
            path = os.path.join(root, name)
            rel = os.path.relpath(path, dst).replace(os.sep, "/")
            with open(path, "rb") as f:
                out[rel] = f.read()
    return out


class FakePkg:
    def __init__(self, status):
        self._status = status

    def status(self):
        return self._status


class FakeCatalog:
    state = "full"

    def __init__(self, statuses):
        self.packages = [FakePkg(s) for s in statuses]


class FakeZp:
    def __init__(self, catalog):
        self._catalog = catalog

    def scan(self):
        return self._catalog


class FakeTime:
    def __init__(self, us):
        self._us = list(us)
        self._i = 0

    def ticks_us(self):
        v = self._us[self._i]
        self._i += 1
        return v

    def ticks_diff(self, a, b):
        return a - b


class FakeGc:
    def __init__(self, frees):
        self._frees = list(frees)
        self._i = 0

    def collect(self):
        pass

    def mem_free(self):
        v = self._frees[self._i]
        self._i += 1
        return v


class NamesTest(unittest.TestCase):
    def test_names(self):
        self.assertEqual(scanbench.package_names(1), ["bench00"])
        self.assertEqual(scanbench.package_names(3),
                         ["bench00", "bench01", "bench02"])
        names = scanbench.package_names(64)
        self.assertEqual(len(names), 64)
        self.assertEqual(names[0], "bench00")
        self.assertEqual(names[63], "bench63")

    def test_limits(self):
        for bad in (0, -1, 65, 100):
            with self.assertRaises(ValueError):
                scanbench.package_names(bad)


class GenerateTest(unittest.TestCase):
    def test_layout_64(self):
        with tempfile.TemporaryDirectory() as d:
            scanbench.generate(d, 64)
            folders = sorted(os.listdir(d))
            self.assertEqual(len(folders), 64)
            combined = []
            for folder in folders:
                entries = sorted(os.listdir(os.path.join(d, folder)))
                index = int(folder[len(scanbench.PREFIX):])
                if index % 4 == 3:
                    combined.append(folder)
                    self.assertEqual(entries, ["app.json", "bg.py", "main.py"])
                else:
                    self.assertEqual(entries, ["main.py"])
            self.assertEqual(len(combined), 16)

    def test_python_files_compile(self):
        with tempfile.TemporaryDirectory() as d:
            scanbench.generate(d, 64)
            count = 0
            for rel, data in _files_under(d).items():
                if rel.endswith(".py"):
                    compile(data.decode("utf-8"), rel, "exec")
                    count += 1
            self.assertEqual(count, 64 + 16)

    def test_main_py_size(self):
        with tempfile.TemporaryDirectory() as d:
            scanbench.generate(d, 64)
            for rel, data in _files_under(d).items():
                if rel.endswith("main.py"):
                    self.assertLess(len(data), 1024, rel)

    def test_app_json(self):
        with tempfile.TemporaryDirectory() as d:
            scanbench.generate(d, 64)
            services = []
            for rel, data in _files_under(d).items():
                if rel.endswith("app.json"):
                    self.assertLessEqual(len(data), 1024, rel)
                    m = json.loads(data.decode("utf-8"))
                    self.assertEqual(m["v"], 1)
                    self.assertEqual(m["foreground"], "main.py")
                    self.assertEqual(m["worker"], "bg.py")
                    folder = rel.split("/")[0]
                    self.assertEqual(m["name"], "Bench %s" % folder[5:])
                    services.append(m["service"])
            self.assertEqual(len(services), 16)
            self.assertEqual(len(set(services)), 16)
            for s in services:
                self.assertLessEqual(len(s), 16)
                self.assertRegex(s, SERVICE_RE)

    def test_digests_match_files(self):
        with tempfile.TemporaryDirectory() as d:
            digests = scanbench.generate(d, 5)
            files = _files_under(d)
            self.assertEqual(sorted(digests), sorted(files))
            for rel, digest in digests.items():
                self.assertEqual(digest, hashlib.sha256(files[rel]).hexdigest())

    def test_refuses_existing_folder(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "bench01"))
            with open(os.path.join(d, "bench01", "main.py"), "wb") as f:
                f.write(b"keep me")
            with self.assertRaises(FileExistsError):
                scanbench.generate(d, 3)
            self.assertEqual(sorted(os.listdir(d)), ["bench01"])
            self.assertEqual(
                sorted(os.listdir(os.path.join(d, "bench01"))), ["main.py"])

    def test_start_offsets(self):
        with tempfile.TemporaryDirectory() as d:
            scanbench.generate(d, 5)
            scanbench.generate(d, 25, start=5)
            scanbench.generate(d, 34, start=30)
            folders = sorted(os.listdir(d))
            self.assertEqual(len(folders), 64)
            self.assertEqual(folders[0], "bench00")
            self.assertEqual(folders[63], "bench63")

    def test_index_limits(self):
        with tempfile.TemporaryDirectory() as d:
            for count, start in ((0, 0), (65, 0), (2, 63), (1, 64), (1, -1)):
                with self.assertRaises(ValueError):
                    scanbench.generate(d, count, start=start)
            self.assertEqual(os.listdir(d), [])


class ScanCodeTest(unittest.TestCase):
    def _run(self, repeats, statuses, us, frees):
        code = scanbench.scan_code(repeats)
        compiled = compile(code, "scanbench", "exec")
        fake_zp = FakeZp(FakeCatalog(statuses))
        fake_time = FakeTime(us)
        fake_gc = FakeGc(frees)
        out = io.StringIO()
        with mock.patch.dict(sys.modules, {
                "zeniba_packages": fake_zp,
                "time": fake_time,
                "gc": fake_gc}):
            with contextlib.redirect_stdout(out):
                exec(compiled, {})
        return out.getvalue()

    def test_output_parses(self):
        text = self._run(
            repeats=2,
            statuses=["ok", "ok", "missing"],
            us=[0, 5000, 10000, 17000],
            frees=[100, 90, 80, 500, 490, 480],
        )
        result = scanbench.parse_scan(text)
        self.assertEqual(result, {
            "runs": 2,
            "packages": 3,
            "ok": 2,
            "state": "full",
            "ms_min": 5.0,
            "ms_median": 6.0,
            "ms_max": 7.0,
            "garbage_max": 10,
            "held_max": 20,
        })

    def test_default_repeats(self):
        code = scanbench.scan_code()
        self.assertEqual(scanbench.SCAN_REPEATS, 5)
        compile(code, "scanbench", "exec")
        self.assertIn("range(5)", code)
        self.assertNotIn("f\"", code)


class ParseScanTest(unittest.TestCase):
    LINE = ("SCANBENCH i=%d us=%d free0=%d free1=%d held=%d "
            "state=%s packages=%d ok=%d")

    def test_no_lines(self):
        for text in ("", "hello\nworld\n", "SCANBENCH broken\n"):
            with self.assertRaises(ValueError):
                scanbench.parse_scan(text)

    def test_disagree(self):
        def line(**over):
            fields = {"i": 0, "us": 1000, "free0": 100, "free1": 90,
                      "held": 10, "state": "full", "packages": 3, "ok": 3}
            fields.update(over)
            return self.LINE % tuple(fields[k] for k in (
                "i", "us", "free0", "free1", "held", "state",
                "packages", "ok"))

        for key, value in (("state", "other"), ("packages", 4), ("ok", 1)):
            text = "\n".join([line(), line(**{key: value})]) + "\n"
            with self.assertRaises(ValueError):
                scanbench.parse_scan(text)

    def test_median_of_even_run(self):
        lines = [self.LINE % (i, us, 100, 90, 10, "full", 3, 3)
                 for i, us in enumerate([1000, 2000, 3500, 5000])]
        result = scanbench.parse_scan("\n".join(lines) + "\r\n")
        self.assertEqual(result["runs"], 4)
        self.assertEqual(result["ms_min"], 1.0)
        self.assertEqual(result["ms_median"], 2.8)
        self.assertEqual(result["ms_max"], 5.0)


class MainTest(unittest.TestCase):
    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "apps")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = scanbench.main(["--out", out, "--count", "5"])
            self.assertEqual(rc, 0)
            self.assertIn("5 packages", stdout.getvalue())
            self.assertIn("7 files", stdout.getvalue())
            self.assertEqual(len(os.listdir(out)), 5)

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = scanbench.main(["--out", out, "--count", "5"])
            self.assertEqual(rc, 1)
            self.assertIn("scanbench:", stderr.getvalue())

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = scanbench.main(["--out", d, "--count", "0"])
            self.assertEqual(rc, 1)
            self.assertIn("scanbench:", stderr.getvalue())

    def test_cli_start(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "apps")
            with contextlib.redirect_stdout(io.StringIO()):
                rc = scanbench.main(["--out", out, "--count", "2",
                                     "--start", "62"])
            self.assertEqual(rc, 0)
            self.assertEqual(sorted(os.listdir(out)),
                             ["bench62", "bench63"])


if __name__ == "__main__":
    unittest.main()
