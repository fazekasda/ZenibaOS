# SPDX-License-Identifier: Apache-2.0
"""Unit tests of what the power-cut check calls a failure (powercut.judge)."""

import unittest

import powercut

LAYOUT = {"ZF_PRIVATE_OFFSET": 0, "ZF_PRIVATE_BYTES": 4}
EXTRA = {"files": {}, "free": ["100", "90"], "new": ["100", "95"]}


def problems(wifi, public, screen):
    """What judge() finds in the boot of one cut of the wifi.json save."""
    result = {"private": ["mounted"], "public": [public], "screen": screen, "button": True, "problems": [],
              "wifi": wifi, "files": {}, "flash": b"same", "free": ["100", "90"], "format": ["mounted"],
              "public2": ["mounted"], "usable": ["usable"], "free2": EXTRA["new"]}
    powercut.judge("wifi", result, EXTRA, b"same", LAYOUT)
    return result["problems"]


OLD = ["ok", "file", powercut.NET_OLD]
NEITHER = ["corrupt"]


class Judge(unittest.TestCase):
    def test_the_old_file_on_a_mounted_volume_passes(self):
        self.assertEqual(problems(OLD, "mounted", "launcher"), [])

    def test_neither_file_on_an_unmounted_volume_passes(self):
        self.assertEqual(problems(NEITHER, "corrupt", "recovery"), [])

    def test_neither_file_on_a_mounted_volume_fails(self):
        self.assertEqual(problems(NEITHER, "mounted", "launcher"), ["neither wifi.json on a mounted volume"])

    def test_an_unmounted_volume_without_recovery_fails(self):
        self.assertEqual(problems(NEITHER, "corrupt", "launcher"),
                         ["the public volume does not mount and the badge does not show recovery"])


if __name__ == "__main__":
    unittest.main()
