# SPDX-License-Identifier: Apache-2.0
# Runs settings_cases.py on MicroPython: test_vm.py starts it with
# apps/citizen and this directory on MICROPYPATH.
import settings
import settings_cases

COUNT = [0, 0]


def check(ok, what):
    COUNT[0] += 1
    if not ok:
        COUNT[1] += 1
        print("FAIL " + what)


settings_cases.run(settings, check)
print("vm_settings: %d checks, %d failed" % tuple(COUNT))
