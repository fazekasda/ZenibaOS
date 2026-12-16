# SPDX-License-Identifier: Apache-2.0
"""The isolated port starts, imports a module beside the fixture and cannot
reach the host's network, its module directories or the V1 stack."""
import sys

from harness import check, finish


def importable(name):
    try:
        __import__(name)
    except ImportError:
        return False
    return True


check(sys.implementation.name == "micropython", "runs on MicroPython")
check(getattr(sys.implementation, "_build", None) == "zeniba-netnative", "runs on the netnative port")
check(sys.modules["harness"].__file__ == sys.path[0] + "/harness.py", "harness comes from the run directory")
check(not any(p.startswith(".frozen") or "micropython" in p for p in sys.path), "no default module directory")
check(importable("struct"), "built-in modules import")
for name in ("socket", "ssl", "tls", "_thread"):
    check(not importable(name), "no host module " + name)
for name in ("zeniba_net", "zeniba_net_device", "zeniba_netapi", "zeniba_wifi"):
    check(not importable(name), "no V1 module " + name)
finish("smoke")
