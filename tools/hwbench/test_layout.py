# SPDX-License-Identifier: Apache-2.0
"""Every Python module of the bench is listed in README.md."""

import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class LayoutTest(unittest.TestCase):
    def test_every_module_is_documented(self):
        with open(os.path.join(HERE, "README.md"), encoding="utf-8") as f:
            listed = set(re.findall(r"^\| `([a-z_]+\.py)` \|", f.read(), re.M))
        modules = {
            name
            for name in os.listdir(HERE)
            if name.endswith(".py") and not name.startswith("test_")
        }
        self.assertEqual(sorted(modules - listed), [], "modules missing from README.md")


if __name__ == "__main__":
    unittest.main()
